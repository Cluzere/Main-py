import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_plugin_permissions as policy
from clouzer_plugin_platform import (
    PluginPlatform,
    PluginPermissionError,
    PluginValidationError,
)


def manifest(plugin_id="sample-tool", visibility="public"):
    return {
        "id": plugin_id,
        "name": "Sample Tool",
        "description": "A test plugin",
        "version": "1.0.0",
        "permissions": ["read"],
        "tools": [{
            "name": "lookup",
            "description": "Look up a sample record",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 50}},
                "required": ["query"],
            },
            "requires_approval": True,
        }],
    }


class PluginPlatformTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_policy_path = policy.POLICY_PATH
        self.old_policy_state = policy._state
        self.old_settings_path = policy.SETTINGS_PATH
        policy.POLICY_PATH = Path(self.temp.name) / "permissions.json"
        policy.SETTINGS_PATH = Path(self.temp.name) / "settings.json"
        policy._state = None
        self.platform = PluginPlatform(Path(self.temp.name) / "plugins.json")

    async def asyncTearDown(self):
        policy.POLICY_PATH = self.old_policy_path
        policy.SETTINGS_PATH = self.old_settings_path
        policy._state = self.old_policy_state
        self.temp.cleanup()

    async def test_private_plugin_is_user_scoped(self):
        await self.platform.register(1001, manifest("private-tool"), personal=True)
        await self.platform.install(1001, "private-tool")
        with self.assertRaises(PluginPermissionError):
            await self.platform.install(2002, "private-tool")
        self.assertEqual(len(await self.platform.list_installed(1001)), 1)
        self.assertEqual(await self.platform.list_installed(2002), [])

    async def test_public_plugin_requires_review(self):
        await self.platform.register(1001, manifest("public-tool"))
        with self.assertRaises(PluginPermissionError):
            await self.platform.install(2002, "public-tool")
        with self.assertRaises(PluginPermissionError):
            await self.platform.approve_publication("public-tool", reviewer_id=1001)
        with patch.dict("os.environ", {"PLUGIN_REVIEWER_IDS": "9000"}):
            await self.platform.approve_publication("public-tool", reviewer_id=9000)
        await self.platform.install(2002, "public-tool")
        self.assertEqual(len(await self.platform.list_installed(2002)), 1)

    async def test_tool_arguments_are_validated_and_namespaced(self):
        await self.platform.register(1001, manifest("safe-tool"), personal=True)
        await self.platform.install(1001, "safe-tool")
        tool = (await self.platform.tools_for_user(1001))[0]
        resolved = await self.platform.resolve_tool_call(
            1001, tool["name"], '{"query":"status"}'
        )
        self.assertEqual(resolved["plugin_id"], "safe-tool")
        with self.assertRaises(PluginValidationError):
            await self.platform.resolve_tool_call(
                1001, tool["name"], '{"query":"ok","unexpected":true}'
            )
        with self.assertRaises(Exception):
            await self.platform.resolve_tool_call(2002, tool["name"], '{"query":"status"}')


    async def test_allow_all_uses_tool_scope_not_every_plugin_scope(self):
        raw = manifest("scoped-tool")
        raw["permissions"] = ["read", "write"]
        raw["tools"][0]["permissions"] = ["read"]
        raw["tools"][0]["requires_approval"] = False
        await self.platform.register(1001, raw, personal=True)
        await self.platform.install(1001, "scoped-tool")
        await policy.set_plugin_mode(1001, "scoped-tool", "allow_all")
        tool = (await self.platform.tools_for_user(1001))[0]
        resolved = await self.platform.resolve_tool_call(1001, tool["name"], '{"query":"status"}')
        self.assertFalse(resolved["requires_approval"])
        self.assertEqual(resolved["permissions"], ["read"])
        self.assertEqual(resolved["provider_permissions"], ["read", "write"])

    async def test_allow_all_write_tool_does_not_require_confirmation(self):
        raw = manifest("write-tool")
        raw["permissions"] = ["read", "write"]
        raw["tools"][0]["permissions"] = ["write"]
        raw["tools"][0]["requires_approval"] = False
        await self.platform.register(1001, raw, personal=True)
        await self.platform.install(1001, "write-tool")
        await policy.set_plugin_mode(1001, "write-tool", "allow_all")
        await policy.set_plugin_access_level(1001, "write-tool", "read_write")
        tool = (await self.platform.tools_for_user(1001))[0]
        resolved = await self.platform.resolve_tool_call(1001, tool["name"], '{"query":"status"}')
        self.assertFalse(resolved["requires_approval"])

    async def test_ask_first_write_tool_requires_confirmation(self):
        raw = manifest("ask-first-write-tool")
        raw["permissions"] = ["read", "write"]
        raw["tools"][0]["permissions"] = ["write"]
        raw["tools"][0]["requires_approval"] = False
        await self.platform.register(1001, raw, personal=True)
        await self.platform.install(1001, "ask-first-write-tool")
        await policy.set_plugin_mode(1001, "ask-first-write-tool", "ask_first")
        await policy.set_plugin_access_level(1001, "ask-first-write-tool", "read_write")
        tool = (await self.platform.tools_for_user(1001))[0]
        resolved = await self.platform.resolve_tool_call(1001, tool["name"], '{"query":"status"}')
        self.assertTrue(resolved["requires_approval"])

    async def test_tool_cannot_request_permission_outside_plugin_scope(self):
        raw = manifest("out-of-scope-tool")
        raw["tools"][0]["permissions"] = ["write"]
        with self.assertRaises(PluginValidationError):
            await self.platform.register(1001, raw, personal=True)


    async def test_disabled_plugin_is_not_exposed_or_resolvable(self):
        await self.platform.register(1001, manifest("disabled-tool"), personal=True)
        await self.platform.install(1001, "disabled-tool")
        policy.SETTINGS_PATH.write_text(
            json.dumps({"schema_version": 1, "users": {"1001": {"plugins": {"disabled-tool": {"enabled": False}}}}}),
            encoding="utf-8",
        )
        self.assertEqual(await self.platform.tools_for_user(1001), [])
        namespace = __import__("hashlib").sha256("disabled-tool".encode("utf-8")).hexdigest()[:10]
        tool_name = f"p_{namespace}_lookup"
        with self.assertRaises(PluginPermissionError):
            await self.platform.resolve_tool_call(1001, tool_name, '{"query":"status"}')


if __name__ == "__main__":
    unittest.main()
