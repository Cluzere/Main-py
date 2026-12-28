import ast
import unittest
from pathlib import Path


SOURCE = Path("audit-recovery/review-round-2/revisi_audit_final_main.py")


class ResumeClipboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        function_node = next(
            node for node in cls.tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "build_resume_clipboard_text"
        )
        namespace = {}
        exec(
            compile(
                ast.Module(body=[function_node], type_ignores=[]),
                "<resume-clipboard-helper>",
                "exec",
            ),
            namespace,
        )
        cls.combine = staticmethod(namespace["build_resume_clipboard_text"])

    def test_previous_partial_and_resume_continuation_are_combined(self):
        self.assertEqual(
            self.combine("Jawaban awal", "Lanjutan"),
            "Jawaban awal\n\nLanjutan",
        )

    def test_already_combined_final_text_is_not_duplicated(self):
        self.assertEqual(
            self.combine("Jawaban awal", "Jawaban awal\n\nLanjutan"),
            "Jawaban awal\n\nLanjutan",
        )

    def test_empty_previous_text_returns_resume_text(self):
        self.assertEqual(self.combine("", "Hasil resume"), "Hasil resume")

    def test_empty_resume_text_preserves_previous_text(self):
        self.assertEqual(self.combine("Jawaban awal", ""), "Jawaban awal")

    def test_resume_clipboard_uses_both_checkpoint_fields(self):
        self.assertIn("build_resume_clipboard_text(", self.source)
        self.assertIn('checkpoint.get("partial_text")', self.source)
        self.assertIn('checkpoint.get("final_text")', self.source)


if __name__ == "__main__":
    unittest.main()
