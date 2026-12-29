import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_plugin_runtime as runtime


class PluginRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_box_tools_are_only_exposed_for_connected_enabled_user(self):
        with patch.object(runtime, "is_plugin_enabled", new=AsyncMock(return_value=True)), \
             patch("clouzer_box_oauth.box_is_connected", return_value=True), \
             patch("clouzer_github_app.github_is_connected", new=AsyncMock(return_value=False)):
            tools = await runtime.PluginRuntime().tools_for_user(123)
        self.assertEqual({item["name"] for item in tools}, {
            "box_search_files", "box_list_folder_items", "box_get_file_metadata"
        })

    async def test_box_read_requires_approval_in_ask_first_mode(self):
        with patch.object(runtime, "is_plugin_enabled", new=AsyncMock(return_value=True)), \
             patch("clouzer_box_oauth.box_is_connected", return_value=True), \
             patch.object(runtime, "evaluate_plugin_call", new=AsyncMock(return_value={
                 "requires_approval": True, "mode": "ask_first"
             })):
            with self.assertRaises(runtime.PluginApprovalRequired):
                await runtime.PluginRuntime().execute(123, "box_search_files", {"query": "report"})

    async def test_box_read_executes_only_after_policy_allows_it(self):
        with patch.object(runtime, "is_plugin_enabled", new=AsyncMock(return_value=True)), \
             patch("clouzer_box_oauth.box_is_connected", return_value=True), \
             patch.object(runtime, "evaluate_plugin_call", new=AsyncMock(return_value={
                 "requires_approval": False, "mode": "allow_all"
             })), \
             patch("clouzer_box_oauth.box_api_request", new=AsyncMock(return_value=(
                 200, {}, b'{"total_count":1,"entries":[{"id":"42","name":"report.pdf"}]}'
             ))):
            result = await runtime.PluginRuntime().execute(
                123, "box_search_files", {"query": "report"}
            )
        self.assertTrue(result["ok"])
        self.assertEqual(result["provider"], "box")
        self.assertEqual(result["data"]["entries"][0]["id"], "42")

    async def test_unknown_tool_is_rejected(self):
        with self.assertRaises(runtime.PluginRuntimeError):
            await runtime.PluginRuntime().execute(123, "run_shell", {})

    async def test_box_folder_id_rejects_path_injection(self):
        with patch.object(runtime, "is_plugin_enabled", new=AsyncMock(return_value=True)), \
             patch("clouzer_box_oauth.box_is_connected", return_value=True), \
             patch.object(runtime, "evaluate_plugin_call", new=AsyncMock(return_value={
                 "requires_approval": False, "mode": "allow_all"
             })):
            with self.assertRaises(runtime.PluginRuntimeError):
                await runtime.PluginRuntime().execute(
                    123, "box_list_folder_items", {"folder_id": "../me"}
                )


if __name__ == "__main__":
    unittest.main()
