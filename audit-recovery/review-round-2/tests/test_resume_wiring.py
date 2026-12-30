import ast
import json
import unittest
from pathlib import Path

SOURCE = Path("audit-recovery/review-round-2/revisi_audit_final_main.py")


class ResumeWiringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)

    def test_checkpoint_persists_resume_kind_and_failed_read_calls(self):
        self.assertIn('"resume_kind": "github_read"', self.source)
        self.assertIn('"github_pending_calls":', self.source)
        self.assertIn('"extra_input": copy.deepcopy(saved_github_history)', self.source)

    def test_github_orchestration_error_enters_error_resume_path(self):
        self.assertIn('raise ResponsesStreamInterrupted(', self.source)
        self.assertIn('if github_last_error or (github_read_intent and not_completed):', self.source)

    def test_verified_github_read_output_is_not_cut_below_context_budget(self):
        self.assertIn('result_text[:MAX_GITHUB_READ_CONTEXT_CHARS + 50_000]', self.source)
        self.assertNotIn('result_text[:500000]', self.source)

    def test_resume_github_read_uses_remaining_budget_and_preserves_valid_json(self):
        self.assertIn("resume_read_context_chars = github_read_context_chars_from_history(history)", self.source)
        self.assertIn("max_total_chars=remaining_read_budget", self.source)
        self.assertIn('json.dumps({"success": True, "data": tool_result}, ensure_ascii=False)', self.source)
        self.assertNotIn('json.dumps({"success": True, "data": tool_result}, ensure_ascii=False)[:500000]', self.source)

    def test_resume_history_context_counter_counts_only_successful_file_content(self):
        node = next(
            item for item in self.tree.body
            if isinstance(item, ast.FunctionDef) and item.name == "github_read_context_chars_from_history"
        )
        namespace = {"json": json}
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<resume-context-helper>", "exec"), namespace)
        history = [
            {"type": "function_call_output", "output": json.dumps({"success": True, "data": {"content": "abc"}})},
            {"type": "function_call_output", "output": json.dumps({"success": True, "data": {"content": "de"}})},
            {"type": "function_call_output", "output": json.dumps({"success": False, "data": {"content": "ignored"}})},
            {"type": "function_call_output", "output": "not-json"},
            {"type": "message", "content": "ignored"},
        ]
        self.assertEqual(namespace["github_read_context_chars_from_history"](history), 5)

    def test_github_context_budget_is_preflighted_and_deferred_without_stream_failure(self):
        self.assertIn("GitHubReadContextBudgetExceeded", self.source)
        self.assertIn("max_total_chars=remaining_read_budget", self.source)
        self.assertIn("github_read_deferred_paths", self.source)
        self.assertIn("deferred=context_budget", self.source)
        self.assertIn("github_read_completed_paths | github_read_selected_paths | github_read_not_found_paths | github_read_deferred_paths", self.source)
        self.assertIn("Batas konteks per giliran tercapai", self.source)


    def test_deferred_path_state_is_initialized_before_optional_github_orchestration(self):
        guard = self.source.rfind("                if github_calls:")
        initialized = self.source.rfind("                github_read_deferred_paths = set()", 0, guard)
        self.assertGreaterEqual(
            initialized, 0,
            "Deferred GitHub path state must exist even when a normal chat has no GitHub calls",
        )

    def test_github_read_checkpoint_rejection_is_fail_soft_for_active_read_and_resume(self):
        self.assertIn("def build_github_read_progress_checkpoint(", self.source)
        self.assertGreaterEqual(self.source.count("build_github_read_progress_checkpoint("), 3)
        self.assertIn('reason=%s', self.source)
        self.assertIn('durable checkpoint disabled; continuing verified in-memory read', self.source)
        self.assertNotIn('raise RuntimeError("Checkpoint chunk tidak lolos validasi atau batas penyimpanan.")', self.source)
        self.assertNotIn('raise RuntimeError("Checkpoint Resume chunk tidak lolos validasi.")', self.source)

    def test_resume_retries_only_read_only_github_tools(self):
        self.assertIn('allowed_read_names = {', self.source)
        self.assertIn('"github_read_file", "github_read_file_segment"', self.source)
        self.assertIn('read_complete_github_file(', self.source)
        self.assertIn('synthesize_github_final_response(', self.source)

    def test_github_final_synthesis_failure_enters_durable_resume_handler(self):
        candidates = [
            node for node in ast.walk(self.tree)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "synthesis_text"
            and node.orelse
        ]
        self.assertTrue(candidates, "GitHub final synthesis branch must exist")
        self.assertTrue(
            any(
                any(isinstance(child, ast.Raise) for child in ast.walk(node))
                for node in candidates
            ),
            "Empty/failed GitHub final synthesis must raise into the failed-turn Resume handler",
        )
        self.assertIn('Hasil tool dipertahankan untuk Resume.', self.source)

    def test_resume_button_is_attached_only_to_saved_error_checkpoint(self):
        self.assertIn('view=AIResumeView(self) if resume_checkpoint_saved else None', self.source)
        self.assertIn('resume_checkpoint_saved = guild_state["pending_resume_turn"] is not None', self.source)


    def test_resume_copy_includes_previous_partial_and_continuation_without_duplication(self):
        function_node = next(
            node for node in self.tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "build_resume_clipboard_text"
        )
        namespace = {}
        exec(compile(ast.Module(body=[function_node], type_ignores=[]), "<resume-helper>", "exec"), namespace)
        combine = namespace["build_resume_clipboard_text"]
        self.assertEqual(combine("Jawaban awal", "Lanjutan"), "Jawaban awal\n\nLanjutan")
        self.assertEqual(combine("Jawaban awal", "Jawaban awal\n\nLanjutan"), "Jawaban awal\n\nLanjutan")
        self.assertEqual(combine("", "Hasil resume"), "Hasil resume")
        self.assertEqual(combine("Jawaban awal", ""), "Jawaban awal")

    def test_resume_clipboard_uses_combined_checkpoint_text(self):
        self.assertIn("build_resume_clipboard_text(", self.source)
        self.assertIn('checkpoint.get("partial_text")', self.source)
        self.assertIn('checkpoint.get("final_text")', self.source)

    def test_github_resume_persists_each_chunk_and_passes_checkpoint_to_reader(self):
        self.assertIn('"github_read_progress"', self.source)
        self.assertIn('"chunk_content": content', Path("audit-recovery/review-round-2/clouzer_github_read.py").read_text(encoding="utf-8"))
        self.assertIn('resume_state=checkpoint.get("github_read_progress")', self.source)
        self.assertIn('await self.bot_instance.save_memory()', self.source)

    def test_existing_generation_resume_path_remains(self):
        self.assertIn('allow_tools=False, allow_image_tool=False', self.source)
        self.assertIn('AIResumeView(self.bot_instance)', self.source)


    def test_promoted_segment_full_read_persists_each_chunk_for_resume(self):
        promoted = self.source.index("if explicitly_requested_full_file:")
        promoted_block = self.source[promoted:promoted + 12000]
        self.assertIn("github_pending_calls", promoted_block)
        self.assertIn("async def _github_promoted_read_progress", promoted_block)
        self.assertIn("progress_callback=_github_promoted_read_progress", promoted_block)

    def test_github_read_checkpoint_preserves_source_prefix_and_allows_large_serialized_state(self):
        self.assertIn("safe_progress_content = scrub_secrets(raw_progress_content)", self.source)
        self.assertNotIn("scrub_secrets(scrub_base64_text(raw_progress_content))", self.source)
        self.assertIn('len(normalized_progress["content"]) <= 1_200_000', self.source)
        self.assertIn("checkpoint_size > 5_000_000", self.source)
        self.assertIn("[RESUME] checkpoint rejected by serialized size", self.source)
        self.assertIn("[RESUME] github_read_progress rejected by secret scanner", self.source)

    def test_explicit_whole_file_segment_request_is_promoted_to_verified_full_read(self):
        self.assertIn("explicitly_requested_full_file = (", self.source)
        self.assertIn("and github_read_is_explicit_full_file_request(github_user_request_text)", self.source)
        self.assertNotIn("and not github_read_is_selective_request(github_user_request_text)", self.source)
        self.assertIn("result = await read_complete_github_file(", self.source)
        promoted = self.source.index("explicitly_requested_full_file = (")
        budget_check = self.source.index(
            "if github_read_context_chars + read_content_chars > MAX_GITHUB_READ_CONTEXT_CHARS:",
            promoted,
        )
        mark_complete = self.source.index("github_read_completed_paths.add(segment_path)", promoted)
        self.assertLess(
            budget_check,
            mark_complete,
            "A requested file must not be marked complete before budget validation succeeds",
        )
        self.assertIn("promoted_segment_to_full_read", self.source)
        self.assertIn("github_read_selected_paths.add(segment_path)", self.source)
        self.assertIn("selective_segment_verified", self.source)


if __name__ == "__main__":
    unittest.main()
