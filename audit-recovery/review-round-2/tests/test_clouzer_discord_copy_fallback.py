import ast
import unittest
from pathlib import Path


SOURCE_PATH = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
SOURCE = SOURCE_PATH.read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


class DiscordCopyFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        helper = next(
            node for node in TREE.body
            if isinstance(node, ast.FunctionDef) and node.name == "build_discord_copy_text"
        )
        namespace = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[helper], type_ignores=[])),
                     str(SOURCE_PATH), "exec"), namespace)
        cls.join_chunks = staticmethod(namespace["build_discord_copy_text"])
        view = next(node for node in TREE.body
                    if isinstance(node, ast.ClassDef) and node.name == "AIResponseView")
        cls.copy_callback = next(node for node in view.body
                                 if isinstance(node, ast.AsyncFunctionDef)
                                 and node.name == "dm_text_button")
        cls.view_source = ast.get_source_segment(SOURCE, view) or ""

    def test_copy_reconstructs_all_discord_chunks_in_order(self):
        self.assertEqual(
            self.join_chunks(["Bagian 1", "Bagian 2", "Bagian 3"]),
            "Bagian 1\nBagian 2\nBagian 3",
        )

    def test_copy_ignores_empty_chunks_without_reordering(self):
        self.assertEqual(
            self.join_chunks(["Bagian 1", "", "  ", "Bagian 2"]),
            "Bagian 1\nBagian 2",
        )

    def test_invalid_copy_payload_returns_empty_text(self):
        self.assertEqual(self.join_chunks(None), "")
        self.assertEqual(self.join_chunks(["", None, 12]), "")

    def test_copy_button_is_always_registered_without_clipboard_service(self):
        self.assertIn('label="📨 Kirim Teks via DM"', self.view_source)
        self.assertIn('custom_id="ai_dm_text"', self.view_source)
        self.assertIn('label="📋 Salin Teks"', self.view_source)
        self.assertIn('style=discord.ButtonStyle.link', self.view_source)
        self.assertIn('url=clipboard_url', self.view_source)

    def test_copy_callback_reconstructs_saved_multi_message_answer(self):
        callback_source = ast.get_source_segment(SOURCE, self.copy_callback) or ""
        self.assertIn("get_copy_target", callback_source)
        self.assertIn("fetch_message", callback_source)
        self.assertIn("copy_target.get(\"message_ids\")", callback_source)
        self.assertIn("copy_target.get(\"owner_id\")", callback_source)
        self.assertIn("copy_target.get(\"channel_id\")", callback_source)
        self.assertIn("build_discord_copy_text", callback_source)


if __name__ == "__main__":
    unittest.main()
