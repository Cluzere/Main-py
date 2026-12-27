import unittest

from audit_recovery.review_round_2.clouzer_github_finalization import build_github_fallback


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
        self.assertIn("hello", result)
        self.assertIn("bukan rangkuman AI", result)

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
