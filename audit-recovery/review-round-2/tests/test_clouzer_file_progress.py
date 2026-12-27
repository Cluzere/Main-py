import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clouzer_progress import file_generation_timeout_values, github_tool_progress_text, is_lightweight_file_format
from clouzer_activity import activity_tool_definition, normalize_activity_message
from clouzer_file_creation import create_document_file


class FileGenerationProgressTests(unittest.TestCase):
    def test_plain_text_has_hard_120_second_deadline(self):
        values = file_generation_timeout_values("txt", 240, 60)
        self.assertEqual(values, {
            "total": 120.0,
            "connect": 15.0,
            "sock_connect": 15.0,
            "sock_read": 60.0,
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
        self.assertIn("GitHub", label)
        self.assertNotIn("🐙", label)
        self.assertNotIn("(2/3)", label)



    def test_activity_status_uses_service_specific_identity(self):
        github = normalize_activity_message(
            "Sedang membandingkan hasil CI dengan perubahan workflow.",
            "github",
        )
        box = normalize_activity_message(
            "Sedang memeriksa isi dokumen yang tersimpan.",
            "box",
        )
        self.assertIn("GitHub", github)
        self.assertTrue(github.startswith("◉"))
        self.assertIn("Box", box)
        self.assertTrue(box.startswith("▣"))

    def test_activity_status_can_infer_github_service(self):
        label = normalize_activity_message(
            "Sedang menelusuri regex pada repository untuk mencari penyebab error."
        )
        self.assertIn("GitHub", label)
        self.assertTrue(label.startswith("◉"))

    def test_activity_tool_exposes_service_selection(self):
        definition = activity_tool_definition()
        self.assertIn("service", definition["parameters"]["properties"])
        self.assertIn("github", definition["parameters"]["properties"]["service"]["enum"])
        self.assertIn("box", definition["parameters"]["properties"]["service"]["enum"])

    def test_txt_is_scheduled_as_lightweight_but_pdf_is_not(self):
        self.assertTrue(is_lightweight_file_format("txt"))
        self.assertTrue(is_lightweight_file_format(".md"))
        self.assertFalse(is_lightweight_file_format("pdf"))

    def test_txt_builder_is_local_utf8_and_validates_content(self):
        data, filename, mime = create_document_file("txt", "buatkan file txt", "Isi teks biasa.")
        self.assertEqual(data, "Isi teks biasa.".encode("utf-8"))
        self.assertTrue(filename.endswith(".txt"))
        self.assertEqual(mime, "text/plain; charset=utf-8")

    def test_unknown_github_operation_has_truthful_fallback(self):
        label = github_tool_progress_text("github_future_tool", {}, 1, 1)
        self.assertIn("Menjalankan operasi GitHub", label)


if __name__ == "__main__":
    unittest.main()
