"""Per-user Discord UI for plugin connections, enablement, and permission policy."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path

import discord

from clouzer_github_app import (create_github_install_url, disconnect_github, github_installation_info, github_pat_info, save_github_pat,
                                github_is_connected, verify_github_connection)
from clouzer_box_oauth import (
    box_is_connected,
    create_box_login_url,
    disconnect_box,
    verify_box_connection,
)
from clouzer_plugin_permissions import (
    get_plugin_policy,
    set_plugin_mode,
    set_plugin_access_level,
)

STATE_PATH = Path(os.getenv("PLUGIN_SETTINGS_FILE") or (Path(os.getenv("HOME", str(Path.home()))) / "clouzer_plugin_settings.json"))
MAX_STATE_BYTES = 2 * 1024 * 1024
CATALOG = {
    "github": {"name": "GitHub", "description": "Repositori, commit, issue, dan pull request."},
    "google_drive": {"name": "Google Drive", "description": "Cari, baca, dan kelola file Drive."},
    "gmail": {"name": "Gmail", "description": "Cari email dan siapkan balasan."},
    "google_calendar": {"name": "Google Calendar", "description": "Periksa jadwal dan kelola event."},
    "box": {"name": "Box", "description": "Akses file dan folder Box."},
}
MODE_LABELS = {
    "ask_first": "Ask First",
    "allow_all": "Allow All",
    "manual": "Manual",
}
ACCESS_LEVEL_LABELS = {
    "read_only": "Hanya membaca",
    "read_write": "Membaca dan mengubah",
}
_lock = asyncio.Lock()
_state = None


def _load():
    if not STATE_PATH.exists():
        return {"schema_version": 1, "users": {}}
    if STATE_PATH.stat().st_size > MAX_STATE_BYTES:
        raise RuntimeError("File pengaturan plugin melewati batas ukuran.")
    with STATE_PATH.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("users"), dict):
        raise RuntimeError("Format file pengaturan plugin tidak valid.")
    return data


def _save():
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=STATE_PATH.name + ".", suffix=".tmp", dir=str(STATE_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_state, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, STATE_PATH)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


async def _user_settings(user_id: int):
    global _state
    async with _lock:
        if _state is None:
            _state = await asyncio.to_thread(_load)
        key = str(int(user_id))
        record = _state["users"].setdefault(key, {"plugins": {}})
        plugins = record.setdefault("plugins", {})
        for plugin_id in CATALOG:
            plugins.setdefault(plugin_id, {"enabled": True, "connected": False})
        await asyncio.to_thread(_save)
        snapshot = json.loads(json.dumps(plugins))
    for plugin_id in CATALOG:
        snapshot[plugin_id]["policy"] = await get_plugin_policy(user_id, plugin_id)
    # GitHub status is derived from the encrypted credential store, never a UI flag.
    snapshot["github"]["connected"] = await github_is_connected(user_id)
    snapshot["box"]["connected"] = box_is_connected(user_id)
    for plugin_id in CATALOG:
        if plugin_id not in {"github", "box"}:
            snapshot[plugin_id]["connected"] = None
    return snapshot


async def _set_enabled(user_id: int, plugin_id: str, enabled: bool):
    global _state
    async with _lock:
        if _state is None:
            _state = await asyncio.to_thread(_load)
        key = str(int(user_id))
        record = _state["users"].setdefault(key, {"plugins": {}})
        settings = record.setdefault("plugins", {}).setdefault(plugin_id, {"enabled": True, "connected": False})
        settings["enabled"] = bool(enabled)
        await asyncio.to_thread(_save)
        return dict(settings)


def _status_line(plugin_id: str, settings: dict) -> str:
    connection = "🟢 Connected" if settings.get("connected") is True else ("🔴 Disconnected" if settings.get("connected") is False else "⚪ Not configured")
    enabled = "Enabled" if settings.get("enabled", True) else "Disabled"
    mode = MODE_LABELS.get(settings.get("policy", {}).get("mode"), "Ask First")
    return (
        f"**{CATALOG[plugin_id]['name']}**\n{CATALOG[plugin_id]['description']}\n"
        f"Koneksi: {connection} · Penggunaan: **{enabled}** · Izin: **{mode}**"
    )


class PluginSettingsView(discord.ui.View):
    def __init__(self, owner_id: int, selected: str = "github"):
        super().__init__(timeout=900)
        self.owner_id = int(owner_id)
        self.selected = selected
        self.access_level = "read_only"
        self.github_verification = None
        self.box_verification = None
        self.plugin_picker = PluginPicker(self)
        self.mode_select = PluginModeSelect(self)
        self.access_level_select = AccessLevelSelect(self)
        self.enable_button = PluginEnableButton(self)
        self.connect_button = PluginConnectButton(self)
        self.disconnect_button = PluginDisconnectButton(self)
        self.refresh_button = PluginRefreshButton(self)
        self.pat_connect_button = PluginConnectPatButton(self)
        for item in (
            self.plugin_picker,
            self.mode_select,
            self.access_level_select,
            self.enable_button,
            self.connect_button,
            self.disconnect_button,
            self.refresh_button,
        ):
            self.add_item(item)
        # Fine-grained PAT is a GitHub-only authentication method. Do not
        # render its control for Drive, Gmail, Calendar, or Box.
        if self.selected == "github":
            self.add_item(self.pat_connect_button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if int(interaction.user.id) != self.owner_id:
            await interaction.response.send_message("Panel ini milik pengguna lain.", ephemeral=True)
            return False
        return True

    async def render(self):
        settings = await _user_settings(self.owner_id)
        selected = settings[self.selected]
        policy = selected["policy"]
        connection_state = selected.get("connected")
        connected = connection_state is True
        verification = (
            self.github_verification if self.selected == "github"
            else self.box_verification if self.selected == "box"
            else None
        )
        enabled = bool(selected.get("enabled", True))
        mode = MODE_LABELS.get(policy.get("mode"), "Ask First")
        access_level = policy.get("access_level", "read_only")
        if self.selected == "github" and connected:
            if verification and verification.get("status") == "verification_failed":
                connection_label = "GAGAL VERIFIKASI"
            elif verification and verification.get("connected"):
                connection_label = "TERHUBUNG"
            else:
                connection_label = "TERCATAT · PERLU VERIFIKASI"
        elif self.selected == "github":
            connection_label = "BELUM TERHUBUNG"
        elif self.selected == "box" and connected:
            connection_label = (
                "GAGAL VERIFIKASI" if verification and not verification.get("connected")
                else "TERHUBUNG" if verification and verification.get("connected")
                else "TOKEN TERSIMPAN · PERLU VERIFIKASI"
            )
        elif self.selected == "box":
            connection_label = "BELUM TERHUBUNG"
        else:
            connection_label = "BELUM DIINTEGRASIKAN"
        verified = bool(verification and verification.get("connected"))
        verification_failed = bool(verification and verification.get("status") == "verification_failed")
        color = discord.Color.green() if verified and enabled else (
            discord.Color.orange() if connected or verification_failed else (
                discord.Color.red() if not enabled else discord.Color.blurple()
            )
        )
        embed = discord.Embed(
            title=f"⚙️  INTEGRASI  /  {CATALOG[self.selected]['name']}",
            description=(
                f"{CATALOG[self.selected]['description']}\n\n"
                f"{'🟢' if verification and verification.get('connected') else '🟠' if connected else '⚪'} **KONEKSI**  {connection_label}"
                f"     {'🟢' if enabled else '🔴'} **PLUGIN**  {'AKTIF' if enabled else 'NONAKTIF'}"
            ),
            color=color,
        )
        if self.selected == "github":
            info = await github_installation_info(self.owner_id) if connected else None
            pat_info = await github_pat_info(self.owner_id) if connected and not info else None
            account = (info or pat_info or {}).get("account_login") or "Belum terhubung"
            if connected:
                if verification and verification.get("status") == "verification_failed":
                    verification_note = "Akses GitHub gagal diverifikasi. Perbarui status atau hubungkan ulang."
                elif verification and verification.get("connected"):
                    verification_note = "Akun dan akses API berhasil diverifikasi langsung ke GitHub."
                elif info:
                    verification_note = "GitHub App terpasang. Tekan Perbarui status untuk memverifikasi akses."
                else:
                    verification_note = "Fine-grained PAT tersimpan terenkripsi khusus Discord ini. Tekan Perbarui status untuk memverifikasi."
                auth_label = "GitHub App" if info else "Personal Access Token"
                embed.add_field(name="🔗 AKUN GITHUB",
                                value=f"**@{account}** · {auth_label}\n{verification_note}",
                                inline=False)
                embed.add_field(name="🛡️ AKSES REPOSITORY",
                                value=("Mengikuti repository yang dipilih saat instalasi GitHub App."
                                       if info else "Mengikuti repository dan permission yang diberikan pada Fine-grained PAT."),
                                inline=False)
            else:
                embed.add_field(name="🔗 AKUN GITHUB",
                                value="Belum ada akun GitHub yang terhubung. Pilih GitHub App atau Fine-grained PAT.",
                                inline=False)
            embed.add_field(name="PENGATURAN AKSES",
                            value=(f"**Mode:** {mode}\n"
                                   f"**Tingkat akses:** {ACCESS_LEVEL_LABELS[access_level]}\n"
                                   "**Keamanan:** setiap penulisan tetap memerlukan persetujuan eksplisit."),
                            inline=False)
            embed.add_field(name="CARA KERJA",
                            value="Clouzer membaca repository yang diizinkan. Perubahan disiapkan pada branch kerja dan tidak di-commit sebelum kamu menyetujuinya.",
                            inline=False)
        elif self.selected == "box":
            account = (verification or {}).get("account_name") or (verification or {}).get("account_login")
            if verified:
                embed.add_field(
                    name="🔗 AKUN BOX",
                    value=f"**{account or 'Akun Box terverifikasi'}**\nAkses API Box berhasil diverifikasi untuk Discord ini.",
                    inline=False,
                )
            elif connected:
                embed.add_field(
                    name="🔗 AKUN BOX",
                    value="Token OAuth tersimpan untuk Discord ini, tetapi verifikasi akun belum berhasil. Tekan Perbarui status.",
                    inline=False,
                )
            else:
                embed.add_field(
                    name="🔗 AKUN BOX",
                    value="Belum ada akun Box yang terhubung ke Discord ini. Tekan **Hubungkan Box**.",
                    inline=False,
                )
            embed.add_field(
                name="PENGATURAN AKSES",
                value=(f"**Mode:** {mode}\n"
                       f"**Tingkat akses:** {ACCESS_LEVEL_LABELS[access_level]}\n"
                       "Koneksi Box terisolasi per akun Discord."),
                inline=False,
            )
        else:
            embed.add_field(name="PENGATURAN AKSES",
                            value=(f"**Mode:** {mode}\n"
                                   f"**Tingkat akses:** {ACCESS_LEVEL_LABELS[access_level]}\n"
                                   "Perubahan data selalu meminta konfirmasi."),
                            inline=False)
        self.mode_select.options = [
            discord.SelectOption(label="Ask First", value="ask_first", description="Minta izin sebelum setiap pemanggilan", default=policy["mode"] == "ask_first"),
            discord.SelectOption(label="Allow All", value="allow_all", description="Otomatis untuk operasi baca yang aman", default=policy["mode"] == "allow_all"),
            discord.SelectOption(label="Manual", value="manual", description="Minta persetujuan untuk setiap pemanggilan", default=policy["mode"] == "manual"),
        ]
        self.access_level_select.options = [
            discord.SelectOption(label=label, value=key, default=key == access_level)
            for key, label in ACCESS_LEVEL_LABELS.items()
        ]
        self.enable_button.label = "Disable" if enabled else "Enable"
        self.enable_button.style = discord.ButtonStyle.danger if enabled else discord.ButtonStyle.success
        self.connect_button.label = "Hubungkan Box" if self.selected == "box" else "GitHub App"
        self.connect_button.disabled = self.selected not in {"github", "box"} or (
            connected and not verification_failed
        )
        if self.selected == "github":
            if self.pat_connect_button not in self.children:
                self.add_item(self.pat_connect_button)
            self.pat_connect_button.disabled = connected
        elif self.pat_connect_button in self.children:
            self.remove_item(self.pat_connect_button)
        self.disconnect_button.disabled = self.selected not in {"github", "box"} or not connected
        self.enable_button.disabled = False
        self.refresh_button.disabled = False
        embed.set_footer(text="PANEL PRIVAT • Semua penulisan wajib disetujui • Status koneksi bisa diperbarui")
        return embed

    async def refresh(self, interaction: discord.Interaction):
        await interaction.response.edit_message(embed=await self.render(), view=self)


class PluginPicker(discord.ui.Select):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        options = [discord.SelectOption(label=v["name"], value=k, description=v["description"][:100]) for k, v in CATALOG.items()]
        super().__init__(placeholder="Pilih plugin", min_values=1, max_values=1, options=options, row=0)

    async def callback(self, interaction: discord.Interaction):
        self.parent_view.selected = self.values[0]
        await self.parent_view.refresh(interaction)


class PluginModeSelect(discord.ui.Select):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        options = [
            discord.SelectOption(label="Ask First", value="ask_first"),
            discord.SelectOption(label="Allow All", value="allow_all"),
            discord.SelectOption(label="Manual", value="manual"),
        ]
        super().__init__(placeholder="Pilih mode izin", min_values=1, max_values=1, options=options, row=1)

    async def callback(self, interaction: discord.Interaction):
        await set_plugin_mode(self.parent_view.owner_id, self.parent_view.selected, self.values[0])
        await self.parent_view.refresh(interaction)


class AccessLevelSelect(discord.ui.Select):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        options = [discord.SelectOption(label=label, value=key) for key, label in ACCESS_LEVEL_LABELS.items()]
        super().__init__(placeholder="Pilih tingkat akses", min_values=1, max_values=1, options=options, row=2)

    async def callback(self, interaction: discord.Interaction):
        await set_plugin_access_level(
            self.parent_view.owner_id,
            self.parent_view.selected,
            self.values[0],
        )
        await self.parent_view.refresh(interaction)


class PluginEnableButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="Disable plugin", style=discord.ButtonStyle.primary, row=4)

    async def callback(self, interaction: discord.Interaction):
        current = await _user_settings(self.parent_view.owner_id)
        plugin_id = self.parent_view.selected
        await _set_enabled(self.parent_view.owner_id, plugin_id, not current[plugin_id].get("enabled", True))
        await self.parent_view.refresh(interaction)


class PluginConnectButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="Hubungkan GitHub", style=discord.ButtonStyle.success, row=4, disabled=True)

    async def callback(self, interaction: discord.Interaction):
        if self.parent_view.selected == "box":
            current = await verify_box_connection(self.parent_view.owner_id)
            if current.get("connected"):
                self.parent_view.box_verification = current
                await interaction.response.edit_message(
                    content="", embed=await self.parent_view.render(), view=self.parent_view
                )
                await interaction.followup.send(
                    "✅ Box sudah terhubung dan akun berhasil diverifikasi.", ephemeral=True
                )
                return
            try:
                url = create_box_login_url(self.parent_view.owner_id)
            except (RuntimeError, ValueError) as exc:
                await interaction.response.send_message(f"Box belum siap: {exc}", ephemeral=True)
                return
            link_view = discord.ui.View(timeout=300)
            link_view.add_item(discord.ui.Button(
                label="Buka Box untuk menghubungkan",
                style=discord.ButtonStyle.link,
                url=url,
            ))
            await interaction.response.send_message(
                "🔗 **Hubungkan akun Box**\nLogin ke Box dan izinkan akses. Setelah halaman callback menyatakan selesai, kembali ke Discord lalu tekan **Perbarui status**. Token disimpan khusus untuk akun Discord ini.",
                view=link_view,
                ephemeral=True,
            )
            return
        if self.parent_view.selected != "github":
            await interaction.response.send_message(
                "Connect untuk provider ini belum tersedia. Status tidak akan dibuat Connected sebelum integrasinya aktif.",
                ephemeral=True,
            )
            return
        # Cegah panel lama memulai instalasi ulang setelah callback sukses.
        current = await verify_github_connection(self.parent_view.owner_id)
        if current.get("connected"):
            self.parent_view.github_verification = current
            await interaction.response.edit_message(
                content="", embed=await self.parent_view.render(), view=self.parent_view
            )
            await interaction.followup.send(
                "✅ GitHub sudah terhubung dan akses repository berhasil diverifikasi.", ephemeral=True
            )
            return
        try:
            url = await create_github_install_url(self.parent_view.owner_id)
        except RuntimeError as exc:
            await interaction.response.send_message(f"GitHub belum siap: {exc}", ephemeral=True)
            return
        link_view = discord.ui.View(timeout=300)
        link_view.add_item(discord.ui.Button(label="Buka GitHub untuk menghubungkan", style=discord.ButtonStyle.link, url=url))
        await interaction.response.send_message(
            "🔗 **Hubungkan akun GitHub**\nSelesaikan halaman GitHub sampai tombol **Save/Update** ditekan. Karena App mungkin sudah terpasang, pemilik Clouzer Ai perlu mengaktifkan **Redirect on update** di GitHub App Settings → Post installation agar GitHub mengirim callback ke Clouzer. Tanpa redirect itu, Discord tidak menerima konfirmasi dan status tetap Disconnected. Setelah halaman sukses, kembali ke Discord lalu tekan **Perbarui status**.",
            view=link_view,
            ephemeral=True,
        )


class GitHubPatModal(discord.ui.Modal, title="Hubungkan GitHub dengan PAT"):
    token = discord.ui.TextInput(
        label="Fine-grained Personal Access Token",
        placeholder="github_pat_…",
        required=True,
        min_length=20,
        max_length=500,
        style=discord.TextStyle.short,
    )

    def __init__(self, parent: PluginSettingsView):
        super().__init__(timeout=300)
        self.parent_view = parent

    async def on_submit(self, interaction: discord.Interaction):
        if int(interaction.user.id) != self.parent_view.owner_id:
            await interaction.response.send_message("Modal ini bukan milik akun Discord kamu.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await save_github_pat(self.parent_view.owner_id, str(self.token.value))
        except (RuntimeError, ValueError) as exc:
            await interaction.followup.send(f"PAT belum tersimpan: {exc}", ephemeral=True)
            return
        self.parent_view.github_verification = {
            "status": "connected",
            "connected": True,
            "account_login": result.get("account_login"),
            "auth_method": "pat",
        }
        await interaction.followup.send(
            f"✅ GitHub PAT terverifikasi sebagai **@{result.get('account_login')}** dan disimpan terenkripsi khusus akun Discord ini. Buka kembali panel /plugin lalu tekan Perbarui status.",
            ephemeral=True,
        )


class PluginConnectPatButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="Fine-grained PAT", style=discord.ButtonStyle.secondary, row=3)

    async def callback(self, interaction: discord.Interaction):
        if self.parent_view.selected != "github":
            await interaction.response.send_message("PAT hanya tersedia untuk GitHub.", ephemeral=True)
            return
        if await github_is_connected(self.parent_view.owner_id):
            await interaction.response.send_message(
                "Putuskan koneksi GitHub yang aktif terlebih dahulu sebelum mengganti metode autentikasi.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(GitHubPatModal(self.parent_view))


class PluginRefreshButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="↻ Perbarui status", style=discord.ButtonStyle.secondary, row=3)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        if self.parent_view.selected == "box":
            result = await verify_box_connection(self.parent_view.owner_id)
            self.parent_view.box_verification = result
        else:
            result = await verify_github_connection(self.parent_view.owner_id)
            self.parent_view.github_verification = result
        await interaction.edit_original_response(
            embed=await self.parent_view.render(), view=self.parent_view
        )
        if result.get("connected"):
            if self.parent_view.selected == "box":
                account = result.get("account_name") or result.get("account_login") or "akun Box"
                await interaction.followup.send(
                    f"✅ Box terverifikasi sebagai **{account}**.", ephemeral=True
                )
            else:
                account = result.get("account_login") or "akun GitHub"
                count = result.get("repository_count")
                suffix = f" · {count} repository terdeteksi" if isinstance(count, int) else ""
                await interaction.followup.send(
                    f"✅ GitHub terverifikasi sebagai **@{account}**{suffix}.", ephemeral=True
                )
        elif result.get("status") == "not_connected":
            message = (
                "Belum ada akun Box yang terhubung ke Discord ini."
                if self.parent_view.selected == "box"
                else "Belum ada instalasi GitHub yang terhubung ke akun Discord ini."
            )
            await interaction.followup.send(message, ephemeral=True)
        else:
            reason = result.get("reason") or "GitHub tidak dapat memverifikasi instalasi."
            request_id = result.get("request_id")
            suffix = f" (request ID: `{request_id}`)" if request_id else ""
            await interaction.followup.send(
                f"⚠️ Verifikasi GitHub gagal: {reason}{suffix}", ephemeral=True
            )



class PluginDisconnectButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="Putuskan", style=discord.ButtonStyle.danger, row=4, disabled=True)

    async def callback(self, interaction: discord.Interaction):
        if self.parent_view.selected == "box":
            try:
                disconnect_box(self.parent_view.owner_id)
                self.parent_view.box_verification = None
            except (RuntimeError, OSError, ValueError) as exc:
                await interaction.response.send_message(f"Box belum berhasil diputus: {exc}", ephemeral=True)
                return
            await self.parent_view.refresh(interaction)
            await interaction.followup.send(
                "Akun Box sudah diputus dari Discord ini. Koneksi pengguna lain tidak terpengaruh.",
                ephemeral=True,
            )
            return
        if self.parent_view.selected == "github":
            try:
                await disconnect_github(self.parent_view.owner_id)
            except (RuntimeError, OSError) as exc:
                await interaction.response.send_message(f"GitHub belum berhasil diputus: {exc}", ephemeral=True)
                return
            await self.parent_view.refresh(interaction)
            await interaction.followup.send(
                "Akun Discord ini sudah diputus dari instalasi GitHub. Untuk mencabut izin GitHub sepenuhnya, buka GitHub Settings → Applications → Installed GitHub Apps lalu uninstall Clouzer.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Disconnect untuk provider ini belum tersedia karena integrasinya belum aktif.",
            ephemeral=True,
        )
