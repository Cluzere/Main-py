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
        self.old_state = policy._state
        policy.POLICY_PATH = Path(self.temp.name) / "permissions.json"
        policy._state = None

    async def asyncTearDown(self):
        policy.POLICY_PATH = self.old_path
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

    async def test_allow_all_cannot_bypass_write_confirmation(self):
        await policy.set_plugin_mode(101, "github", "allow_all")
        result = await policy.evaluate_plugin_call(101, "github", ["write"], requires_approval=False)
        self.assertTrue(result["requires_approval"])

    async def test_manual_deny_blocks_call(self):
        await policy.set_plugin_mode(101, "github", "manual")
        await policy.set_plugin_permission(101, "github", "read", "deny")
        with self.assertRaises(policy.PluginPolicyError):
            await policy.evaluate_plugin_call(101, "github", ["read"], requires_approval=False)

    async def test_manual_ask_requires_approval(self):
        await policy.set_plugin_mode(101, "github", "manual")
        await policy.set_plugin_permission(101, "github", "read", "ask")
        result = await policy.evaluate_plugin_call(101, "github", ["read"], requires_approval=False)
        self.assertTrue(result["requires_approval"])

    async def test_provider_scope_cannot_be_expanded_by_allow_all(self):
        await policy.set_plugin_mode(101, "github", "allow_all")
        with self.assertRaises(policy.PluginPolicyError):
            await policy.evaluate_plugin_call(101, "github", ["admin"], requires_approval=False)

    async def test_preferences_are_isolated_by_discord_user(self):
        await policy.set_plugin_mode(101, "github", "allow_all")
        a = await policy.get_plugin_policy(101, "github")
        b = await policy.get_plugin_policy(202, "github")
        self.assertEqual(a["mode"], "allow_all")
        self.assertEqual(b["mode"], "ask_first")


if __name__ == "__main__":
    unittest.main()
