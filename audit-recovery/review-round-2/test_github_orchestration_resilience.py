"""Regression tests for GitHub orchestration resilience and tool contracts."""
import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent
RUNTIME = ROOT / "revisi_audit_final_main.py"
EXTENDED = ROOT / "clouzer_github_extended.py"


class GitHubOrchestrationResilienceTests(unittest.TestCase):
    def test_orchestration_budget_is_configurable_and_higher_than_old_ceiling(self):
        source = RUNTIME.read_text(encoding="utf-8")
        self.assertIn('MAX_GITHUB_ORCHESTRATION_ROUNDS", 128, minimum=128, maximum=128', source)
        self.assertIn('MAX_GITHUB_ORCHESTRATION_CALLS", 512, minimum=512, maximum=512', source)
        # Runtime ENV overrides must not lower the configured orchestration floor.
        self.assertIn('_env_int_capped("MAX_GITHUB_ORCHESTRATION_ROUNDS", 128, minimum=128, maximum=128)', source)
        self.assertIn('_env_int_capped("MAX_GITHUB_ORCHESTRATION_CALLS", 512, minimum=512, maximum=512)', source)
        self.assertIn("github_round < MAX_GITHUB_ORCHESTRATION_ROUNDS", source)
        self.assertIn("github_total_calls < MAX_GITHUB_ORCHESTRATION_CALLS", source)

    def test_continuation_has_three_bounded_attempts(self):
        source = RUNTIME.read_text(encoding="utf-8")
        self.assertIn("retry_delay=1.2,", source)
        self.assertIn("max_attempts=3,", source)

    def test_fault_injection_gate_is_logged_in_chat_and_regenerate_paths(self):
        source = RUNTIME.read_text(encoding="utf-8")
        self.assertIn("fault_injection_gate env_enabled=%s marker_present=%s armed=%s", source)
        self.assertIn("regenerate_fault_injection_gate env_enabled=%s marker_present=%s armed=%s", source)
        self.assertIn("injected_test_failure=continuation_once", source)

    def test_selective_reads_satisfy_requested_paths_without_forcing_full_read(self):
        source = RUNTIME.read_text(encoding="utf-8")
        self.assertIn(
            "github_read_completed_paths | github_read_failed_paths | github_read_selected_paths",
            source,
        )
        direct_start = source.index('if github_call["name"] == "github_read_file":')
        direct_end = source.index("github_read_checkpoint_state", direct_start)
        direct_checkpoint = source[direct_start:direct_end]
        self.assertIn('"github_pending_calls": [copy.deepcopy(github_call)],', direct_checkpoint)
        self.assertNotIn("mark_github_segment_promotion_for_resume", direct_checkpoint)

        promoted_start = source.index("if explicitly_requested_full_file:")
        promoted_end = source.index("promoted_checkpoint_state", promoted_start)
        promoted_checkpoint = source[promoted_start:promoted_end]
        self.assertIn(
            '"github_pending_calls": [mark_github_segment_promotion_for_resume(copy.deepcopy(github_call))],',
            promoted_checkpoint,
        )

    def test_continuation_uses_paths_from_current_orchestration_scope(self):
        source = RUNTIME.read_text(encoding="utf-8")
        continuation_start = source.index("plugin_follow_text, next_calls = await run_github_continuation_with_retry(")
        continuation_end = source.index("on_retry=_on_github_continuation_retry", continuation_start)
        continuation = source[continuation_start:continuation_end]
        self.assertIn("requested_file_paths,", continuation)
        self.assertNotIn("github_requested_paths", continuation)

    def test_merge_method_schema_matches_github_rest_enum(self):
        source = EXTENDED.read_text(encoding="utf-8")
        self.assertIn('"enum":["merge","squash","rebase"]', source)
        self.assertIn('"enum":["MERGE","SQUASH","REBASE"]', source)
        self.assertIn('if name == "github_enable_auto_merge":', source)
        self.assertIn('_normalize_merge_method(args.get("merge_method"))', source)


    def test_legacy_merge_method_values_are_normalized_before_rest(self):
        import ast
        tree = ast.parse(EXTENDED.read_text(encoding="utf-8"))
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_normalize_merge_method")
        namespace = {"Any": object}
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(EXTENDED), "exec"), namespace)
        normalize = namespace["_normalize_merge_method"]
        self.assertEqual(normalize("MERGE"), "merge")
        self.assertEqual(normalize("SQUASH"), "squash")
        self.assertEqual(normalize("ReBaSe"), "rebase")
        with self.assertRaises(ValueError):
            normalize("octopus")

    def test_runtime_modules_compile(self):
        for path in (RUNTIME, EXTENDED):
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


if __name__ == "__main__":
    unittest.main()
