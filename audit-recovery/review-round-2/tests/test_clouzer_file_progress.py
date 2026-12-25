import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clouzer_progress import file_generation_timeout_values, github_tool_progress_text


class FileGenerationProgressTests(unittest.TestCase):
    def test_plain_text_has_hard_120_second_deadline(self):
        values = file_generation_timeout_values("txt", 240, 60)
        self.assertEqual(values, {
            "total": 120.0,
            "connect": 15.0,
            "sock_connect": 15.0,
            "sock_read": 45.0,
        })

    def test_simple_text_timeout_can_be_configured_lower(self):
        values = file_generation_timeout_values("txt", 100, 30)
        self.assertEqual(values["total"], 100.0)
        self.assertEqual(values["sock_read"], 30.0)

    def test_complex_document_uses_bounded_configured_timeout(self):
        values = file_generation_timeout_values("pdf", 240, 60)
        self.assertEqual(values, {
            "total": 240.0,
            "connect": 20.0,
            "sock_connect": 20.0,
            "sock_read": 60.0,
        })

    def test_github_progress_names_real_operation_and_repository(self):
        label = github_tool_progress_text(
            "github_get_repository_tree",
            {"repository": "Cluzere/Main-py"},
            2,
            3,
        )
        self.assertIn("Membaca struktur repository", label)
        self.assertIn("Cluzere/Main-py", label)
        self.assertIn("(2/3)", label)

    def test_unknown_github_operation_has_truthful_fallback(self):
        label = github_tool_progress_text("github_future_tool", {}, 1, 1)
        self.assertIn("Menjalankan operasi GitHub", label)


if __name__ == "__main__":
    unittest.main()
