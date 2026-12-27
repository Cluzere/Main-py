import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path("audit-recovery/review-round-2/clouzer_github_finalization.py")
SPEC = importlib.util.spec_from_file_location("clouzer_github_finalization", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
build_github_fallback = MODULE.build_github_fallback


class GitHubFinalizationFallbackTests(unittest.TestCase):
    def test_fallback_renders_saved_tool_outputs_without_provider(self):
        history = [
            {"type": "function_call", "call_id": "c1", "name": "github_read_file"},
            {"type": "function_call_output", "call_id": "c1",
             "output": '{"success": true, "data": {"path": "README.md", "content": "hello"}}'},
        ]
        result = build_github_fallback(history)
        self.assertIn("github_read_file", result)
        self.assertIn("README.md", result)
        self.assertIn("konten=5 karakter", result)
        self.assertNotIn('"content"', result)
        self.assertNotIn("hello", result)
        self.assertLess(len(result), 2000)

    def test_fallback_does_not_claim_success_without_outputs(self):
        self.assertEqual(build_github_fallback([]), "")

    def test_failed_tool_output_is_marked_as_failed(self):
        history = [
            {"type": "function_call", "call_id": "c1", "name": "github_read_file"},
            {"type": "function_call_output", "call_id": "c1",
             "output": '{"success": false, "reason": "not found"}'},
        ]
        self.assertIn("GAGAL: not found", build_github_fallback(history))


if __name__ == "__main__":
    unittest.main()
