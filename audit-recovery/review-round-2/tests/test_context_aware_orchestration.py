"""Regression checks for context-aware GitHub tool orchestration."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from clouzer_github_read import github_read_tool_choice


class ContextAwareReadChoiceTests(unittest.TestCase):
    def test_bounded_audit_uses_segment_reader_even_with_qualified_path(self):
        prompt = (
            "Audit src/revisi_audit_final_main.py. Read only relevant functions "
            "and minimum context; do not read the entire file or EOF."
        )
        self.assertEqual(
            github_read_tool_choice(prompt, {"src/revisi_audit_final_main.py"}),
            {"type": "function", "name": "github_read_file_segment"},
        )

    def test_explicit_whole_file_request_keeps_full_reader(self):
        prompt = "Read the entire file src/revisi_audit_final_main.py"
        self.assertEqual(
            github_read_tool_choice(prompt, {"src/revisi_audit_final_main.py"}),
            {"type": "function", "name": "github_read_file"},
        )

    def test_runtime_continuation_preserves_original_read_intent(self):
        source = (ROOT / "revisi_audit_final_main.py").read_text(encoding="utf-8")
        self.assertIn(
            "github_read_tool_choice(\n                                            github_user_request_text,",
            source,
        )
        self.assertNotIn(
            '{"type": "function", "name": "github_read_file"}\n                                        if force_content_read',
            source,
        )

    def test_successful_identical_read_is_reused_across_rounds(self):
        source = (ROOT / "revisi_audit_final_main.py").read_text(encoding="utf-8")
        self.assertIn("github_read_call_cache = {}", source)
        self.assertIn("cached_read_output = github_read_call_cache.get(github_read_cache_key)", source)
        self.assertIn("github_read_call_cache[github_read_cache_key] = result_text", source)
        self.assertIn('"deduplicated=true path=%s"', source)

    def test_selective_result_satisfies_requested_path_without_full_read(self):
        source = (ROOT / "revisi_audit_final_main.py").read_text(encoding="utf-8")
        self.assertIn(
            "github_read_completed_paths | github_read_failed_paths | github_read_selected_paths",
            source,
        )
        self.assertIn("or github_read_incomplete", source)

    def test_checkpoint_promotion_remains_explicit_and_durable(self):
        source = (ROOT / "revisi_audit_final_main.py").read_text(encoding="utf-8")
        self.assertIn("mark_github_segment_promotion_for_resume(copy.deepcopy(github_call))", source)
        self.assertIn('"resume_kind": "github_read"', source)
        self.assertIn("await self.save_memory()", source)


if __name__ == "__main__":
    unittest.main()
