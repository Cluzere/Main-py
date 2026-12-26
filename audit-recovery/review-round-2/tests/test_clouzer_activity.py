import importlib.util
import pathlib
import unittest


MODULE_PATH = pathlib.Path(__file__).resolve().parent.parent / "clouzer_activity.py"
SPEC = importlib.util.spec_from_file_location("clouzer_activity", MODULE_PATH)
activity = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(activity)


class DynamicActivityNarrationTests(unittest.TestCase):
    def test_tool_definition_requests_model_authored_natural_language(self):
        tool = activity.activity_tool_definition()
        self.assertEqual(tool["name"], "clouzer_report_activity")
        self.assertIn("bahasa pengguna", tool["description"])
        self.assertIn("message", tool["parameters"]["properties"])
        self.assertEqual(tool["parameters"]["required"], ["message"])

    def test_normalize_keeps_specific_natural_progress(self):
        result = activity.normalize_activity_message(
            "Sedang membaca MASTER_MEMORY_CLASHER_AI.md dari branch main."
        )
        self.assertEqual(
            result,
            "◉ **GitHub** · *Sedang membaca MASTER_MEMORY_CLASHER_AI.md dari branch main.*",
        )

    def test_normalize_rejects_empty_or_non_string_status(self):
        self.assertIsNone(activity.normalize_activity_message(""))
        self.assertIsNone(activity.normalize_activity_message("ok"))
        self.assertIsNone(activity.normalize_activity_message(None))

    def test_normalize_bounds_length_and_sanitizes_mentions(self):
        result = activity.normalize_activity_message("@everyone " + ("memeriksa repository " * 30))
        self.assertLessEqual(len(result), activity.MAX_ACTIVITY_CHARS + 30)
        self.assertNotIn("@everyone", result)
        self.assertIn("@ everyone", result)

    def test_function_output_reports_actual_display_result(self):
        self.assertEqual(activity.activity_tool_output(True), '{"displayed":true}')
        self.assertEqual(
            activity.activity_tool_output(False),
            '{"displayed":false,"reason":"invalid_status"}',
        )


if __name__ == "__main__":
    unittest.main()
