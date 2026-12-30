import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_plugin_settings as ui


class PluginSettingsDiscordTests(unittest.IsolatedAsyncioTestCase):
    async def test_panel_is_private_to_the_owning_discord_user(self):
        view = ui.PluginSettingsView(123)
        response = SimpleNamespace(send_message=AsyncMock())
        interaction = SimpleNamespace(user=SimpleNamespace(id=456), response=response)
        self.assertFalse(await view.interaction_check(interaction))
        response.send_message.assert_awaited_once()
        self.assertTrue(response.send_message.await_args.kwargs["ephemeral"])

    async def test_access_level_dropdown_persists_read_write(self):
        parent = SimpleNamespace(owner_id=123, selected="github", refresh=AsyncMock())
        control = ui.AccessLevelSelect(parent)
        control._values = ["read_write"]
        with patch.object(ui, "set_plugin_access_level", new=AsyncMock()) as setter:
            await control.callback(SimpleNamespace())
        setter.assert_awaited_once_with(123, "github", "read_write")
        parent.refresh.assert_awaited_once()

    async def test_mode_dropdown_persists_allow_all(self):
        parent = SimpleNamespace(owner_id=123, selected="github", refresh=AsyncMock())
        control = ui.PluginModeSelect(parent)
        control._values = ["allow_all"]
        with patch.object(ui, "set_plugin_mode", new=AsyncMock()) as setter:
            await control.callback(SimpleNamespace())
        setter.assert_awaited_once_with(123, "github", "allow_all")
        parent.refresh.assert_awaited_once()

    async def test_enable_button_toggles_only_selected_users_plugin(self):
        parent = SimpleNamespace(owner_id=123, selected="github", refresh=AsyncMock())
        control = ui.PluginEnableButton(parent)
        with patch.object(ui, "_user_settings", new=AsyncMock(return_value={
            "github": {"enabled": True}
        })), patch.object(ui, "_set_enabled", new=AsyncMock()) as setter:
            await control.callback(SimpleNamespace())
        setter.assert_awaited_once_with(123, "github", False)
        parent.refresh.assert_awaited_once()

    async def test_pat_connect_control_is_only_visible_for_github(self):
        github_view = ui.PluginSettingsView(123, selected="github")
        box_view = ui.PluginSettingsView(123, selected="box")
        drive_view = ui.PluginSettingsView(123, selected="google_drive")
        base_policy = {"mode": "ask_first", "access_level": "read_only"}
        settings = {
            "github": {"connected": False, "enabled": True, "policy": base_policy},
            "box": {"connected": False, "enabled": True, "policy": base_policy},
            "google_drive": {"connected": None, "enabled": True, "policy": base_policy},
        }
        with patch.object(ui, "_user_settings", new=AsyncMock(return_value=settings)):
            await github_view.render()
            await box_view.render()
            await drive_view.render()
        self.assertIn(github_view.pat_connect_button, github_view.children)
        self.assertNotIn(box_view.pat_connect_button, box_view.children)
        self.assertNotIn(drive_view.pat_connect_button, drive_view.children)

    async def test_pat_control_is_removed_when_switching_away_from_github(self):
        view = ui.PluginSettingsView(123, selected="github")
        settings = {
            "github": {"connected": False, "enabled": True,
                       "policy": {"mode": "allow_all", "access_level": "read_write"}},
            "box": {"connected": False, "enabled": True,
                    "policy": {"mode": "ask_first", "access_level": "read_only"}},
        }
        with patch.object(ui, "_user_settings", new=AsyncMock(return_value=settings)):
            await view.render()
            self.assertIn(view.pat_connect_button, view.children)
            view.selected = "box"
            await view.render()
        self.assertNotIn(view.pat_connect_button, view.children)
        self.assertEqual(view.mode_select.options[0].label, "Ask First")
        self.assertTrue(any(option.label == "Allow All" for option in view.mode_select.options))

    async def test_box_panel_enables_connect_when_user_is_not_connected(self):
        view = ui.PluginSettingsView(123, selected="box")
        settings = {
            "box": {
                "connected": False, "enabled": True,
                "policy": {"mode": "ask_first", "access_level": "read_only"},
            }
        }
        with patch.object(ui, "_user_settings", new=AsyncMock(return_value=settings)):
            embed = await view.render()
        self.assertIn("Box", embed.title)
        self.assertFalse(view.connect_button.disabled)
        self.assertTrue(view.disconnect_button.disabled)
        self.assertIn("BELUM TERHUBUNG", embed.description)

    async def test_box_connect_button_generates_user_bound_broker_link(self):
        view = ui.PluginSettingsView(123, selected="box")
        response = SimpleNamespace(send_message=AsyncMock())
        interaction = SimpleNamespace(response=response)
        with patch.object(ui, "verify_box_connection", new=AsyncMock(return_value={
            "status": "not_connected", "connected": False,
        })), patch.object(ui, "create_box_login_url", return_value=(
            "https://clouzer-auth.xsystemsdomains.xyz/login?state=signed-user-state"
        )):
            await view.connect_button.callback(interaction)
        response.send_message.assert_awaited_once()
        kwargs = response.send_message.await_args.kwargs
        self.assertIn("Hubungkan akun Box", response.send_message.await_args.args[0])
        self.assertEqual(
            kwargs["view"].children[0].url,
            "https://clouzer-auth.xsystemsdomains.xyz/login?state=signed-user-state",
        )

    async def test_box_disconnect_is_scoped_to_current_discord_user(self):
        view = ui.PluginSettingsView(123, selected="box")
        response = SimpleNamespace(edit_message=AsyncMock())
        followup = SimpleNamespace(send=AsyncMock())
        interaction = SimpleNamespace(response=response, followup=followup)
        view.refresh = AsyncMock()
        with patch.object(ui, "disconnect_box") as disconnect:
            await view.disconnect_button.callback(interaction)
        disconnect.assert_called_once_with(123)
        view.refresh.assert_awaited_once_with(interaction)
        followup.send.assert_awaited_once()

    async def test_github_panel_renders_verified_connection_and_read_write_state(self):
        view = ui.PluginSettingsView(123)
        view.github_verification = {
            "status": "connected", "connected": True,
            "account_login": "owner", "repository_count": 3,
        }
        settings = {
            "github": {
                "connected": True, "enabled": True,
                "policy": {"mode": "allow_all", "access_level": "read_write"},
            }
        }
        with patch.object(ui, "_user_settings", new=AsyncMock(return_value=settings)), \
             patch.object(ui, "github_installation_info", new=AsyncMock(return_value={
                 "account_login": "owner"
             })):
            embed = await view.render()
        self.assertIn("GitHub", embed.title)
        self.assertTrue(any("AKUN GITHUB" in field.name for field in embed.fields))
        self.assertTrue(any("Membaca dan mengubah" in field.value for field in embed.fields))
        self.assertTrue(view.connect_button.disabled)
        self.assertFalse(view.disconnect_button.disabled)


if __name__ == "__main__":
    unittest.main()
