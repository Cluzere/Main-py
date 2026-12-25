"""Per-user Discord UI for Clouzer plugin settings.

Connection state is deliberately separate from the enable switch. This UI does
not claim OAuth is connected until a provider adapter is integrated.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path

import discord

from clouzer_github_oauth import (
    create_github_authorization_url,
    disconnect_github,
    github_is_connected,
)

STATE_PATH = Path(os.getenv("PLUGIN_SETTINGS_FILE", Path(__file__).with_name("plugin_settings.json")))
MAX_STATE_BYTES = 2 * 1024 * 1024
CATALOG = {
    "github": {"name": "GitHub", "description": "Repositori, commit, issue, dan pull request."},
    "google_drive": {"name": "Google Drive", "description": "Cari, baca, dan kelola file Drive."},
    "gmail": {"name": "Gmail", "description": "Cari email dan siapkan balasan."},
    "google_calendar": {"name": "Google Calendar", "description": "Periksa jadwal dan kelola event."},
    "box": {"name": "Box", "description": "Akses file dan folder Box."},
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
    # GitHub connection is derived from the encrypted credential store, never a UI flag.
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
    return f"**{CATALOG[plugin_id]['name']}**\n{CATALOG[plugin_id]['description']}\nKoneksi: {connection} · Penggunaan: **{enabled}**"


class PluginSettingsView(discord.ui.View):
    def __init__(self, owner_id: int, selected: str = "github"):
        super().__init__(timeout=900)
        self.owner_id = int(owner_id)
        self.selected = selected
        self.add_item(PluginPicker(self))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if int(interaction.user.id) != self.owner_id:
            await interaction.response.send_message("Panel ini milik pengguna lain.", ephemeral=True)
            return False
        return True

    async def render(self):
        settings = await _user_settings(self.owner_id)
        embed = discord.Embed(title="Plugin Settings", description="Kelola koneksi dan izin penggunaan plugin Clouzer.", color=discord.Color.orange())
        for plugin_id in CATALOG:
            embed.add_field(name=CATALOG[plugin_id]["name"], value=_status_line(plugin_id, settings[plugin_id]), inline=False)
        connected = bool(settings[self.selected].get("connected"))
        self.connect_button.disabled = self.selected != "github" or connected
        self.disconnect_button.disabled = self.selected != "github" or not connected
        embed.set_footer(text="Status koneksi terpisah dari Enabled/Disabled. Pengaturan tersimpan per akun Discord.")
        return embed

    async def refresh(self, interaction: discord.Interaction):
        await interaction.response.edit_message(embed=await self.render(), view=self)


class PluginPicker(discord.ui.Select):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        options = [discord.SelectOption(label=v["name"], value=k, description=v["description"][:100]) for k, v in CATALOG.items()]
        super().__init__(placeholder="Pilih plugin untuk mengatur", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        self.parent_view.selected = self.values[0]
        await self.parent_view.refresh(interaction)


class PluginEnableButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="Enable / Disable", style=discord.ButtonStyle.primary, row=1)

    async def callback(self, interaction: discord.Interaction):
        plugin_id = self.parent_view.selected
        current = await _user_settings(self.parent_view.owner_id)
        updated = await _set_enabled(self.parent_view.owner_id, plugin_id, not current[plugin_id].get("enabled", True))
        await interaction.response.edit_message(embed=await self.parent_view.render(), view=self.parent_view)


class PluginConnectButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="Connect", style=discord.ButtonStyle.success, row=1, disabled=True)

    async def callback(self, interaction: discord.Interaction):
        plugin_id = self.parent_view.selected
        if plugin_id != "github":
            await interaction.response.send_message(
                "Connect untuk provider ini belum tersedia. Status tidak akan dibuat Connected sebelum OAuth provider aktif.",
                ephemeral=True,
            )
            return
        try:
            url = await create_github_authorization_url(self.parent_view.owner_id)
        except RuntimeError as exc:
            await interaction.response.send_message(f"GitHub belum siap: {exc}", ephemeral=True)
            return
        link_view = discord.ui.View(timeout=300)
        link_view.add_item(discord.ui.Button(label="Authorize GitHub", style=discord.ButtonStyle.link, url=url))
        await interaction.response.send_message(
            "Buka GitHub untuk memberi izin ke Clouzer. Jangan bagikan link otorisasi ini ke orang lain.",
            view=link_view,
            ephemeral=True,
        )


class PluginDisconnectButton(discord.ui.Button):
    def __init__(self, parent: PluginSettingsView):
        self.parent_view = parent
        super().__init__(label="Disconnect", style=discord.ButtonStyle.danger, row=1, disabled=True)

    async def callback(self, interaction: discord.Interaction):
        plugin_id = self.parent_view.selected
        if plugin_id == "github":
            try:
                await disconnect_github(self.parent_view.owner_id)
            except (RuntimeError, OSError) as exc:
                await interaction.response.send_message(
                    f"GitHub belum berhasil diputus: {exc}",
                    ephemeral=True,
                )
                return
            await self.parent_view.refresh(interaction)
            return
        await interaction.response.send_message(
            "Disconnect untuk provider ini belum tersedia karena OAuth belum diaktifkan.",
            ephemeral=True,
        )


# Attach controls after class definitions to keep the panel compact and provider-neutral.
_original_init = PluginSettingsView.__init__
def _view_init(self, owner_id: int, selected: str = "github"):
    _original_init(self, owner_id, selected)
    self.enable_button = PluginEnableButton(self)
    self.connect_button = PluginConnectButton(self)
    self.disconnect_button = PluginDisconnectButton(self)
    self.add_item(self.enable_button)
    self.add_item(self.connect_button)
    self.add_item(self.disconnect_button)
PluginSettingsView.__init__ = _view_init
