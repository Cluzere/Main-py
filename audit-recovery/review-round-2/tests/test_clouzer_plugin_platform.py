import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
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
        self.platform = PluginPlatform(Path(self.temp.name) / "plugins.json")

    async def asyncTearDown(self):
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


if __name__ == "__main__":
    unittest.main()
