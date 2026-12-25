"""Per-user Discord UI for plugin connections, enablement, and permission policy."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path

import discord

from clouzer_github_app import create_github_install_url, disconnect_github, github_installation_info, github_is_connected
from clouzer_plugin_permissions import (
    get_plugin_policy,
    set_plugin_mode,
    set_plugin_permission,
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
PERMISSION_LABELS = {
    "read": "Membaca data",
    "write": "Mengubah data",
    "external_request": "Permintaan eksternal",
}
DECISION_LABELS = {"allow": "Izinkan", "ask": "Tanya dulu", "deny": "Tolak"}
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
    connection = "🟢 Connected" if settings.get("connected") else "🔴 Disconnected"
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
        self.permission_category = "read"
        self.plugin_picker = PluginPicker(self)
        self.mode_select = PluginModeSelect(self)
        self.permission_category_select = PermissionCategorySelect(self)
        self.permission_decision_select = PermissionDecisionSelect(self)
        self.enable_button = PluginEnableButton(self)
        self.connect_button = PluginConnectButton(self)
        self.disconnect_button = PluginDisconnectButton(self)
        for item in (
            self.plugin_picker,
            self.mode_select,
            self.permission_category_select,
            self.permission_decision_select,
            self.enable_button,
            self.connect_button,
            self.disconnect_button,
        ):
            self.add_item(item)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if int(interaction.user.id) != self.owner_id:
            await interaction.response.send_message("Panel ini milik pengguna lain.", ephemeral=True)
            return False
        return True

    async def render(self):
        settings = await _user_settings(self.owner_id)
        selected = settings[self.selected]
        policy = selected["policy"]
        connected = bool(selected.get("connected"))
        enabled = bool(selected.get("enabled", True))
        mode = MODE_LABELS.get(policy.get("mode"), "Ask First")
        permission = self.permission_category
        decision = policy["permissions"].get(permission, "ask")
        color = discord.Color.green() if connected and enabled else (
            discord.Color.red() if not enabled else discord.Color.blurple()
        )
        embed = discord.Embed(
            title=f"PLUGINS  /  {CATALOG[self.selected]['name']}",
            description=(
                f"{CATALOG[self.selected]['description']}\n\n"
                f"**Connection**  {'🟢 Connected' if connected else '🔴 Disconnected'}"
                f"     **Usage**  {'🟢 Enabled' if enabled else '🔴 Disabled'}"
            ),
            color=color,
        )
        if self.selected == "github":
            info = await github_installation_info(self.owner_id) if connected else None
            account = (info or {}).get("account_login") or "Belum terhubung"
            embed.add_field(name="GITHUB ACCOUNT",
                            value=f"`{account}`\nRepository mengikuti pilihan saat instalasi GitHub App.",
                            inline=False)
            embed.add_field(name="ACCESS POLICY",
                            value=(f"**Mode:** {mode}\n"
                                   f"**Read:** {DECISION_LABELS[policy['permissions'].get('read', 'ask')]}\n"
                                   f"**Write:** {DECISION_LABELS[policy['permissions'].get('write', 'ask')]}\n"
                                   "**Safety:** setiap perubahan file/branch tetap meminta konfirmasi."),
                            inline=False)
            embed.add_field(name="CARA KERJA",
                            value=("Baca repository sesuai mode izin. Untuk mengedit, Clouzer membuat branch kerja, "
                                   "lalu meminta persetujuan sebelum membuat commit. Update file memakai SHA terbaru."),
                            inline=False)
        else:
            embed.add_field(name="ACCESS POLICY",
                            value=(f"**Mode:** {mode}\n**{PERMISSION_LABELS[permission]}:** {DECISION_LABELS[decision]}\n"
                                   "Operasi yang mengubah data atau mengirim permintaan eksternal tetap perlu konfirmasi."),
                            inline=False)
        self.mode_select.options = [
            discord.SelectOption(label="Ask First", value="ask_first", description="Minta izin sebelum setiap pemanggilan", default=policy["mode"] == "ask_first"),
            discord.SelectOption(label="Allow All", value="allow_all", description="Otomatis untuk operasi baca yang aman", default=policy["mode"] == "allow_all"),
            discord.SelectOption(label="Manual", value="manual", description="Atur keputusan tiap kategori", default=policy["mode"] == "manual"),
        ]
        self.permission_category_select.options = [
            discord.SelectOption(label=label, value=key, default=key == permission)
            for key, label in PERMISSION_LABELS.items()
        ]
        self.permission_decision_select.options = [
            discord.SelectOption(label=label, value=key, default=key == decision)
            for key, label in DECISION_LABELS.items()
        ]
        self.enable_button.label = "Disable" if enabled else "Enable"
        self.enable_button.style = discord.ButtonStyle.danger if enabled else discord.ButtonStyle.success
        self.connect_button.disabled = self.selected != "github" or connected
        self.disconnect_button.disabled = self.selected != "github" or not connected
        self.enable_button.disabled = False
        embed.set_footer(text="Pengaturan privat per akun Discord • Write selalu perlu konfirmasi • Panel kedaluwarsa dalam 15 menit")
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


class PermissionCategorySelect(discord.ui.Select):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        options = [discord.SelectOption(label=label, value=key) for key, label in PERMISSION_LABELS.items()]
        super().__init__(placeholder="Pilih kategori permission", min_values=1, max_values=1, options=options, row=2)

    async def callback(self, interaction: discord.Interaction):
        self.parent_view.permission_category = self.values[0]
        await self.parent_view.refresh(interaction)


class PermissionDecisionSelect(discord.ui.Select):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        options = [discord.SelectOption(label=label, value=key) for key, label in DECISION_LABELS.items()]
        super().__init__(placeholder="Atur: Izinkan / Tanya dulu / Tolak", min_values=1, max_values=1, options=options, row=3)

    async def callback(self, interaction: discord.Interaction):
        await set_plugin_permission(
            self.parent_view.owner_id,
            self.parent_view.selected,
            self.parent_view.permission_category,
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
        super().__init__(label="Connect", style=discord.ButtonStyle.success, row=4, disabled=True)

    async def callback(self, interaction: discord.Interaction):
        if self.parent_view.selected != "github":
            await interaction.response.send_message(
                "Connect untuk provider ini belum tersedia. Status tidak akan dibuat Connected sebelum integrasinya aktif.",
                ephemeral=True,
            )
            return
        try:
            url = await create_github_install_url(self.parent_view.owner_id)
        except RuntimeError as exc:
            await interaction.response.send_message(f"GitHub belum siap: {exc}", ephemeral=True)
            return
        link_view = discord.ui.View(timeout=300)
        link_view.add_item(discord.ui.Button(label="Install Clouzer on GitHub", style=discord.ButtonStyle.link, url=url))
        await interaction.response.send_message(
            "Pilih akun/organisasi dan repository yang boleh diakses Clouzer. Clouzer dapat membaca dan menyiapkan perubahan sesuai permission App; setiap penulisan tetap meminta persetujuan eksplisit.",
            view=link_view,
            ephemeral=True,
        )


class PluginDisconnectButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="Disconnect", style=discord.ButtonStyle.danger, row=4, disabled=True)

    async def callback(self, interaction: discord.Interaction):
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
