import ast
import unittest
from pathlib import Path


SOURCE_PATH = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
SOURCE = SOURCE_PATH.read_text(encoding="utf-8")


class ConciseOutputPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse(SOURCE)
        bot_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "ClouzerBot"
        )
        method = next(
            node for node in bot_class.body
            if isinstance(node, ast.FunctionDef) and node.name == "to_responses_input"
        )
        module = ast.Module(body=[method], type_ignores=[])
        namespace = {
            "BASE_SYSTEM_PROMPT": "BASE SAFETY AND STYLE PROMPT",
            "CONCISE_OUTPUT_POLICY": "STRICT CONCISE OUTPUT CONTRACT",
        }
        exec(compile(ast.fix_missing_locations(module), str(SOURCE_PATH), "exec"), namespace)
        cls.converter = namespace["to_responses_input"]

    def test_later_system_messages_do_not_replace_base_prompt(self):
        instructions, input_items = self.converter(
            object(),
            [
                {"role": "system", "content": "BASE SAFETY AND STYLE PROMPT"},
                {"role": "user", "content": "Check the repo"},
                {"role": "system", "content": "GITHUB CONNECTION CONTEXT"},
            ],
        )
        self.assertIn("BASE SAFETY AND STYLE PROMPT", instructions)
        self.assertIn("GITHUB CONNECTION CONTEXT", instructions)
        self.assertIn("STRICT CONCISE OUTPUT CONTRACT", instructions)
        self.assertEqual(input_items[0]["content"][0]["text"], "Check the repo")

    def test_duplicate_system_messages_are_not_repeated(self):
        instructions, _ = self.converter(
            object(),
            [
                {"role": "system", "content": "BASE SAFETY AND STYLE PROMPT"},
                {"role": "system", "content": "BASE SAFETY AND STYLE PROMPT"},
            ],
        )
        self.assertEqual(instructions.count("BASE SAFETY AND STYLE PROMPT"), 1)

    def test_dedicated_dm_link_control_is_registered(self):
        self.assertIn('custom_id="ai_dm_link"', SOURCE)
        self.assertIn("async def dm_link_button", SOURCE)
        self.assertIn("Kirim Link via DM", SOURCE)


if __name__ == "__main__":
    unittest.main()
