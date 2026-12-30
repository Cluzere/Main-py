import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_plugin_permissions as policy


class PluginPermissionPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_path = policy.POLICY_PATH
        self.old_settings_path = policy.SETTINGS_PATH
        self.old_state = policy._state
        policy.POLICY_PATH = Path(self.temp.name) / "permissions.json"
        policy.SETTINGS_PATH = Path(self.temp.name) / "settings.json"
        policy._state = None

    async def asyncTearDown(self):
        policy.POLICY_PATH = self.old_path
        policy.SETTINGS_PATH = self.old_settings_path
        policy._state = self.old_state
        self.temp.cleanup()

    async def test_ask_first_requires_approval_for_every_call(self):
        result = await policy.evaluate_plugin_call(101, "github", ["read"], requires_approval=False)
        self.assertTrue(result["requires_approval"])
        self.assertEqual(result["mode"], "ask_first")

    async def test_allow_all_auto_allows_safe_read_only_call(self):
        await policy.set_plugin_mode(101, "github", "allow_all")
        result = await policy.evaluate_plugin_call(101, "github", ["read"], requires_approval=False)
        self.assertFalse(result["requires_approval"])

    async def test_read_only_blocks_write_even_in_allow_all(self):
        await policy.set_plugin_mode(101, "github", "allow_all")
        with self.assertRaises(policy.PluginPolicyError):
            await policy.evaluate_plugin_call(101, "github", ["write"], requires_approval=False)

    async def test_allow_all_read_write_auto_allows_write_without_confirmation(self):
        await policy.set_plugin_mode(101, "github", "allow_all")
        await policy.set_plugin_access_level(101, "github", "read_write")
        result = await policy.evaluate_plugin_call(101, "github", ["write"], requires_approval=True)
        self.assertFalse(result["requires_approval"])
        self.assertEqual(result["access_level"], "read_write")

    async def test_ask_first_read_write_requires_approval_for_write(self):
        await policy.set_plugin_mode(101, "github", "ask_first")
        await policy.set_plugin_access_level(101, "github", "read_write")
        result = await policy.evaluate_plugin_call(101, "github", ["write"], requires_approval=False)
        self.assertTrue(result["requires_approval"])

    async def test_manual_requires_approval_for_each_call(self):
        await policy.set_plugin_mode(101, "github", "manual")
        result = await policy.evaluate_plugin_call(101, "github", ["read"], requires_approval=False)
        self.assertTrue(result["requires_approval"])

    async def test_removed_external_request_permission_is_rejected(self):
        with self.assertRaises(policy.PluginPolicyError):
            await policy.evaluate_plugin_call(101, "github", ["external_request"], requires_approval=False)

    async def test_legacy_policy_migrates_and_drops_old_permission_fields(self):
        policy.POLICY_PATH.write_text(json.dumps({
            "schema_version": 1,
            "users": {"101": {"plugins": {"github": {
                "mode": "allow_all",
                "permissions": {
                    "read": "allow",
                    "write": "ask",
                    "external_request": "ask",
                },
            }}}},
        }), encoding="utf-8")
        policy._state = None
        result = await policy.get_plugin_policy(101, "github")
        self.assertEqual(result, {"mode": "allow_all", "access_level": "read_write"})
        saved = json.loads(policy.POLICY_PATH.read_text(encoding="utf-8"))
        saved_plugin = saved["users"]["101"]["plugins"]["github"]
        self.assertEqual(saved_plugin, {"mode": "allow_all", "access_level": "read_write"})
        self.assertNotIn("external_request", policy.POLICY_PATH.read_text(encoding="utf-8"))

    async def test_legacy_explicit_write_deny_migrates_to_read_only(self):
        policy.POLICY_PATH.write_text(json.dumps({
            "schema_version": 1,
            "users": {"101": {"plugins": {"github": {
                "mode": "allow_all", "permissions": {"write": "deny"},
            }}}},
        }), encoding="utf-8")
        policy._state = None
        result = await policy.get_plugin_policy(101, "github")
        self.assertEqual(result["access_level"], "read_only")

    async def test_provider_scope_cannot_be_expanded_by_allow_all(self):
        await policy.set_plugin_mode(101, "github", "allow_all")
        with self.assertRaises(policy.PluginPolicyError):
            await policy.evaluate_plugin_call(101, "github", ["admin"], requires_approval=False)

    async def test_preferences_are_isolated_by_discord_user(self):
        await policy.set_plugin_mode(101, "github", "allow_all")
        await policy.set_plugin_access_level(101, "github", "read_write")
        a = await policy.get_plugin_policy(101, "github")
        b = await policy.get_plugin_policy(202, "github")
        self.assertEqual(a["mode"], "allow_all")
        self.assertEqual(a["access_level"], "read_write")
        self.assertEqual(b["mode"], "ask_first")
        self.assertEqual(b["access_level"], "read_only")


if __name__ == "__main__":
    unittest.main()
