import sys
import unittest
import hashlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clouzer_github_continuation import run_github_continuation_with_retry
from clouzer_github_read import (
    CHUNK_CHARS,
    GitHubReadContextBudgetExceeded,
    read_complete_github_file,
    github_read_request_metadata,
    github_read_is_selective_request,
    github_read_is_explicit_full_file_request,
    github_read_tool_choice,
    github_requested_file_matches,
    select_github_read_recovery_tools,
    mark_github_segment_promotion_for_resume,
    github_resume_call_requires_full_read,
)


class CompleteGitHubReadTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def git_blob_sha(text):
        raw = text.encode("utf-8")
        return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()

    async def test_reads_all_chunks_sequentially_and_verifies_eof(self):
        source = "abcdefghij"
        calls = []

        async def execute(user_id, tool_name, args, session):
            calls.append(dict(args))
            offset = args["offset"]
            size = 4
            end = min(len(source), offset + size)
            return {
                "content": source[offset:end],
                "offset": offset,
                "next_offset": end if end < len(source) else None,
                "total_chars": len(source),
                "sha": self.git_blob_sha(source), "size_bytes": len(source.encode("utf-8")),
                "complete": end >= len(source),
                "truncated": end < len(source),
            }

        progress = []
        async def on_progress(item):
            progress.append(item)

        result = await read_complete_github_file(
            execute, 42, {"repository": "owner/repo", "path": "memory.md", "ref": "main"},
            object(), progress_callback=on_progress,
        )
        self.assertEqual(result["content"], source)
        self.assertTrue(result["complete"])
        self.assertFalse(result["truncated"])
        self.assertIsNone(result["next_offset"])
        self.assertEqual(result["chunks_read"], 3)
        self.assertEqual([x["offset"] for x in calls], [0, 4, 8])
        self.assertTrue(all(x["max_chars"] == CHUNK_CHARS for x in calls))
        self.assertEqual([x["_cache_continuation"] for x in calls], [False, True, True])
        self.assertEqual(CHUNK_CHARS, 300_000)
        self.assertEqual(progress[-1]["read_chars"], len(source))

    async def test_honors_smaller_requested_chunk_size(self):
        source = "abcdefghij"
        calls = []

        async def execute(user_id, tool_name, args, session):
            calls.append(dict(args))
            offset = args["offset"]
            end = min(len(source), offset + 4)
            return {
                "content": source[offset:end],
                "offset": offset,
                "next_offset": end if end < len(source) else None,
                "total_chars": len(source),
                "sha": self.git_blob_sha(source), "size_bytes": len(source.encode("utf-8")),
                "complete": end >= len(source),
                "truncated": end < len(source),
            }

        result = await read_complete_github_file(
            execute, 42,
            {"repository": "owner/repo", "path": "memory.md", "max_chars": 10_000},
            object(),
        )
        self.assertEqual(result["content"], source)
        self.assertTrue(all(call["max_chars"] == 10_000 for call in calls))

    async def test_complete_read_ignores_model_offset_and_starts_from_zero(self):
        source = "abcdefghij"
        calls = []

        async def execute(user_id, tool_name, args, session):
            calls.append(dict(args))
            offset = args["offset"]
            end = min(len(source), offset + 4)
            return {
                "content": source[offset:end],
                "offset": offset,
                "next_offset": end if end < len(source) else None,
                "total_chars": len(source),
                "sha": self.git_blob_sha(source), "size_bytes": len(source.encode("utf-8")),
                "complete": end >= len(source),
                "truncated": end < len(source),
            }

        result = await read_complete_github_file(
            execute, 42,
            {"repository": "owner/repo", "path": "memory.md", "offset": 12},
            object(),
        )
        self.assertEqual(result["content"], source)
        self.assertEqual([call["offset"] for call in calls], [0, 4, 8])

    async def test_invalid_chunk_size_falls_back_to_safe_default(self):
        calls = []

        async def execute(user_id, tool_name, args, session):
            calls.append(dict(args))
            return {
                "content": "abc", "offset": 0, "next_offset": None,
                "total_chars": 3, "sha": self.git_blob_sha("abc"), "size_bytes": 3,
                "complete": True, "truncated": False,
            }

        await read_complete_github_file(
            execute, 42,
            {"repository": "owner/repo", "path": "memory.md", "max_chars": "invalid"},
            object(),
        )
        self.assertEqual(calls[0]["max_chars"], CHUNK_CHARS)

    async def test_rejects_skipped_chunk_offset(self):
        source = "abcdef"
        async def execute(user_id, tool_name, args, session):
            return {
                "content": "abc", "offset": 0, "next_offset": 4,
                "total_chars": len(source), "sha": self.git_blob_sha(source),
                "size_bytes": len(source.encode("utf-8")), "complete": False, "truncated": True,
            }
        with self.assertRaisesRegex(RuntimeError, "Panjang potongan"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "x.md"}, object()
            )

    async def test_rejects_premature_eof(self):
        source = "abcdef"
        async def execute(user_id, tool_name, args, session):
            return {
                "content": "abc", "offset": 0, "next_offset": None,
                "total_chars": len(source), "sha": self.git_blob_sha(source),
                "size_bytes": len(source.encode("utf-8")), "complete": True, "truncated": False,
            }
        with self.assertRaisesRegex(RuntimeError, "Panjang konten akhir"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "x.md"}, object()
            )

    async def test_live_integrity_self_test_suite_executes_all_adversarial_cases(self):
        from clouzer_github_read import run_github_integrity_self_tests
        result = await run_github_integrity_self_tests()
        self.assertTrue(result["all_passed"], result)
        self.assertEqual(result["executed"], 10)
        self.assertEqual(result["failed"], 0)

    async def test_rejects_non_advancing_offset(self):
        async def execute(user_id, tool_name, args, session):
            return {"content": "abc", "offset": 0, "next_offset": 0,
                    "total_chars": 5, "sha": "a" * 40, "size_bytes": 5, "complete": False, "truncated": True}
        with self.assertRaisesRegex(RuntimeError, "tidak maju"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "x.md"}, object()
            )

    async def test_rejects_content_that_matches_metadata_but_not_canonical_git_blob(self):
        canonical = "complete-original-content"
        altered = "complete-altered-content!"
        canonical_sha = self.git_blob_sha(canonical)

        async def execute(user_id, tool_name, args, session):
            return {
                "content": altered,
                "offset": 0,
                "next_offset": None,
                "total_chars": len(canonical),
                "sha": canonical_sha,
                "size_bytes": len(canonical.encode("utf-8")),
                "complete": True,
                "truncated": False,
            }

        with self.assertRaisesRegex(RuntimeError, "Git blob SHA-1"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "tampered.md"}, object()
            )

    async def test_rejects_byte_size_mismatch_even_when_character_count_matches(self):
        source = "café"

        async def execute(user_id, tool_name, args, session):
            return {
                "content": source,
                "offset": 0,
                "next_offset": None,
                "total_chars": len(source),
                "sha": self.git_blob_sha(source),
                "size_bytes": len(source.encode("utf-8")) + 1,
                "complete": True,
                "truncated": False,
            }

        with self.assertRaisesRegex(RuntimeError, "Ukuran byte"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "unicode.md"}, object()
            )

    async def test_rejects_blob_change_between_chunks(self):
        async def execute(user_id, tool_name, args, session):
            offset = args["offset"]
            return {"content": "abc" if offset == 0 else "de",
                    "offset": offset, "next_offset": 3 if offset == 0 else None,
                    "total_chars": 5, "sha": "a" * 40 if offset == 0 else "b" * 40, "size_bytes": 5,
                    "complete": offset != 0, "truncated": offset == 0}
        with self.assertRaisesRegex(RuntimeError, "berubah"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "x.md"}, object()
            )

    async def test_rejects_missing_next_offset(self):
        async def execute(user_id, tool_name, args, session):
            return {"content": "abc", "offset": 0, "next_offset": None,
                    "total_chars": 5, "sha": "a" * 40, "size_bytes": 5, "complete": False, "truncated": True}
        with self.assertRaisesRegex(RuntimeError, "next_offset"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "x.md"}, object()
            )


    async def test_rejects_inconsistent_truncated_flag(self):
        async def execute(user_id, tool_name, args, session):
            return {"content": "abc", "offset": 0, "next_offset": None,
                    "total_chars": 3, "sha": "a" * 40, "size_bytes": 3, "complete": True, "truncated": True}
        with self.assertRaisesRegex(RuntimeError, "truncated"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "x.md"}, object()
            )

    async def test_reads_master_memory_sized_file_above_previous_450k_ceiling(self):
        source = "x" * 504_730
        async def execute(user_id, tool_name, args, session):
            offset = args["offset"]
            end = min(len(source), offset + args["max_chars"])
            return {
                "content": source[offset:end], "offset": offset,
                "next_offset": end if end < len(source) else None,
                "total_chars": len(source), "sha": self.git_blob_sha(source), "size_bytes": len(source.encode("utf-8")),
                "complete": end >= len(source), "truncated": end < len(source),
            }
        result = await read_complete_github_file(
            execute, 42, {"repository":"owner/repo","path":"MASTER_MEMORY.md"}, object()
        )
        self.assertTrue(result["complete"])
        self.assertEqual(len(result["content"]), 504_730)
        self.assertEqual(result["chunks_read"], 2)

    async def test_preflights_total_context_budget_before_downloading_remaining_chunks(self):
        source = "x" * 600_000
        calls = []

        async def execute(user_id, tool_name, args, session):
            calls.append(dict(args))
            offset = args["offset"]
            end = min(len(source), offset + args["max_chars"])
            return {
                "content": source[offset:end], "offset": offset,
                "next_offset": end if end < len(source) else None,
                "total_chars": len(source), "sha": self.git_blob_sha(source), "size_bytes": len(source.encode("utf-8")),
                "complete": end >= len(source), "truncated": end < len(source),
            }

        with self.assertRaises(GitHubReadContextBudgetExceeded) as raised:
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "large.md"},
                object(), max_total_chars=50_000,
            )
        self.assertEqual(raised.exception.total_chars, 600_000)
        self.assertEqual(raised.exception.remaining_chars, 50_000)
        # The first bounded response exposes total_chars; no later chunk is fetched.
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["offset"], 0)
        self.assertEqual(calls[0]["max_chars"], 50_000)

    async def test_rejects_file_over_context_budget_without_claiming_complete(self):
        async def execute(user_id, tool_name, args, session):
            return {"content": "", "offset": 0, "next_offset": None,
                    "total_chars": 1_500_001, "sha": "a" * 40, "size_bytes": 1_500_001, "complete": False, "truncated": True}
        with self.assertRaisesRegex(RuntimeError, "batas analisis aman"):
            await read_complete_github_file(
                execute, 42, {"repository": "owner/repo", "path": "large.md"}, object()
            )


    def test_detects_explicit_master_memory_read_request(self):
        intent, files = github_read_request_metadata(
            "Baca MASTER_MEMORY_CLASHER_AI.md dari Cluzere/ChatGPT-Private-Memory branch main"
        )
        self.assertTrue(intent)
        self.assertEqual(files, {"master_memory_clasher_ai.md"})

    def test_detects_original_master_memory_request_without_filename(self):
        intent, files = github_read_request_metadata(
            "Coba baca isi master memory clasher. Lu rangkum ke gua"
        )
        self.assertTrue(intent)
        self.assertEqual(files, set())

    def test_github_status_check_does_not_trigger_repository_read(self):
        intent, files = github_read_request_metadata("Cek status GitHub dan branch main")
        self.assertFalse(intent)
        self.assertEqual(files, set())

    def test_explicit_github_file_target_triggers_read_intent(self):
        intent, files = github_read_request_metadata("Baca README.md dari GitHub")
        self.assertTrue(intent)
        self.assertEqual(files, {"readme.md"})

    def test_generic_local_checks_do_not_trigger_github_read_recovery(self):
        intent, files = github_read_request_metadata("Cek cuaca hari ini")
        self.assertFalse(intent)
        self.assertEqual(files, set())

    def test_repository_path_is_sufficient_github_context(self):
        intent, files = github_read_request_metadata("Ringkas file README.md dari Cluzere/Main-py")
        self.assertTrue(intent)
        self.assertEqual(files, {"readme.md"})

    def test_detects_project_audit_as_github_read_intent(self):
        intent, files = github_read_request_metadata(
            "Audit total proyek Cluzere/Main-py, baca dan periksa seluruh source yang berjalan"
        )
        self.assertTrue(intent)
        self.assertEqual(files, set())

    def test_detects_review_and_summary_intent(self):
        intent, files = github_read_request_metadata("Tolong rangkum MASTER_MEMORY_CLASHER_AI.md")
        self.assertTrue(intent)
        self.assertEqual(files, {"master_memory_clasher_ai.md"})

    def test_explicit_no_read_clause_is_not_treated_as_read_intent(self):
        intent, files = github_read_request_metadata("Jangan baca MASTER_MEMORY_CLASHER_AI.md")
        self.assertFalse(intent)
        self.assertEqual(files, set())

    def test_positive_and_negative_file_requests_are_separated(self):
        intent, files = github_read_request_metadata("Baca A.md dari GitHub, jangan baca B.md")
        self.assertTrue(intent)
        self.assertEqual(files, {"a.md"})

    def test_negated_full_file_and_function_block_request_stays_selective(self):
        prompt = (
            "Audit READ-ONLY terhadap revisi_audit_final_main.py. "
            "Cari blok explicitly_requested_full_file, segment_only, dan github_read_selected_paths; "
            "baca definisi fungsi/blok terkait dan konteks minimum. "
            "Jangan melakukan EOF/full-file read."
        )
        self.assertTrue(github_read_is_selective_request(prompt))
        self.assertFalse(github_read_is_explicit_full_file_request(prompt))

    def test_positive_explicit_full_file_request_is_recognized(self):
        self.assertTrue(github_read_is_explicit_full_file_request("Baca seluruh file README.md"))
        self.assertTrue(github_read_is_explicit_full_file_request("Read the entire file README.md"))

    def test_negated_full_file_request_is_not_promoted(self):
        self.assertFalse(github_read_is_explicit_full_file_request("Baca README.md, tapi jangan full-file read"))
        self.assertFalse(github_read_is_explicit_full_file_request("Do not read the whole file"))

    def test_selective_request_routes_to_segment_reader_even_with_qualified_path(self):
        prompt = (
            "Audit src/revisi_audit_final_main.py. Read only the relevant functions and minimum context; "
            "do not read the entire file or EOF."
        )
        choice = github_read_tool_choice(prompt, {"src/revisi_audit_final_main.py"})
        self.assertEqual(choice, {"type": "function", "name": "github_read_file_segment"})

    def test_explicit_full_file_request_keeps_full_reader_for_qualified_path(self):
        prompt = "Read the entire file src/revisi_audit_final_main.py"
        choice = github_read_tool_choice(prompt, {"src/revisi_audit_final_main.py"})
        self.assertEqual(choice, {"type": "function", "name": "github_read_file"})

    def test_unqualified_ordinary_read_keeps_required_tool_choice(self):
        choice = github_read_tool_choice("Read README.md from GitHub", {"readme.md"})
        self.assertEqual(choice, "required")

    def test_requested_file_matching_uses_path_and_supports_basename_requests(self):
        self.assertTrue(github_requested_file_matches("docs/master.md", "repo/docs/master.md"))
        self.assertFalse(github_requested_file_matches("docs/master.md", "repo/archive/master.md"))
        self.assertTrue(github_requested_file_matches("master.md", "repo/docs/master.md"))

    def test_read_recovery_catalog_excludes_mutations_and_unrelated_tools(self):
        tools = [
            {"type": "function", "name": "github_get_repository_tree"},
            {"type": "function", "name": "github_list_directory"},
            {"type": "function", "name": "github_read_file"},
            {"type": "function", "name": "github_read_file_segment"},
            {"type": "function", "name": "github_update_file"},
            {"type": "function", "name": "github_dispatch_workflow"},
        ]
        selected = select_github_read_recovery_tools(tools)
        self.assertEqual(
            [tool["name"] for tool in selected],
            ["github_get_repository_tree", "github_list_directory", "github_read_file", "github_read_file_segment"],
        )


class GitHubResumePromotionTests(unittest.TestCase):
    def test_promoted_segment_checkpoint_is_marked_for_full_file_resume(self):
        pending = {
            "type": "function_call",
            "name": "github_read_file_segment",
            "arguments": '{"repository":"owner/repo","path":"src/app.py","offset":0}',
        }
        promoted = mark_github_segment_promotion_for_resume(pending)
        self.assertTrue(promoted["resume_as_full_file"])
        self.assertTrue(github_resume_call_requires_full_read(promoted))
        self.assertNotIn("resume_as_full_file", pending)

    def test_direct_full_file_checkpoint_does_not_use_segment_promotion_marker(self):
        pending = {
            "type": "function_call",
            "name": "github_read_file",
            "arguments": '{"repository":"owner/repo","path":"src/app.py"}',
        }
        self.assertTrue(github_resume_call_requires_full_read(pending))
        with self.assertRaisesRegex(ValueError, "harus berasal dari github_read_file_segment"):
            mark_github_segment_promotion_for_resume(pending)

    def test_ordinary_segment_resume_remains_selective(self):
        pending = {
            "type": "function_call",
            "name": "github_read_file_segment",
            "arguments": '{"repository":"owner/repo","path":"src/app.py","offset":120}',
        }
        self.assertFalse(github_resume_call_requires_full_read(pending))


if __name__ == "__main__":
    unittest.main()


class GitHubContinuationRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_opt_in_failure_injection_fails_once_then_calls_continuation_once(self):
        attempts = 0
        async def continuation():
            nonlocal attempts
            attempts += 1
            return "ok"
        sleeps = []
        async def fake_sleep(delay):
            sleeps.append(delay)
        result = await run_github_continuation_with_retry(
            continuation, sleep=fake_sleep, retry_delay=0.8, max_attempts=2,
            fail_first_attempt=True,
        )
        self.assertEqual(result, "ok")
        self.assertEqual(attempts, 1)
        self.assertEqual(sleeps, [0.8])

    async def test_transient_failure_retries_same_history_without_replaying_tools(self):
        history = [
            {"type": "function_call", "name": "github_read_file", "call_id": "read-1"},
            {"type": "function_call_output", "call_id": "read-1", "output": "FILE_A_COMPLETE"},
        ]
        original_history = list(history)
        history_ids = []
        attempts = 0
        sleeps = []
        retry_events = []

        async def continuation():
            nonlocal attempts
            attempts += 1
            history_ids.append(id(history))
            self.assertEqual(history, original_history)
            if attempts == 1:
                raise RuntimeError("simulated ResponsesStreamInterrupted")
            return "continued", [{"name": "github_read_file", "call_id": "read-2"}]

        async def on_retry(exc, attempt):
            retry_events.append((str(exc), attempt))

        async def fake_sleep(delay):
            sleeps.append(delay)

        result = await run_github_continuation_with_retry(
            continuation, on_retry=on_retry, sleep=fake_sleep, retry_delay=0.8
        )

        self.assertEqual(result[0], "continued")
        self.assertEqual(attempts, 2)
        self.assertEqual(history_ids, [id(history), id(history)])
        self.assertEqual(history, original_history)
        self.assertEqual(retry_events, [("simulated ResponsesStreamInterrupted", 1)])
        self.assertEqual(sleeps, [0.8])

    async def test_two_failures_stop_after_exactly_two_attempts(self):
        attempts = 0
        sleeps = []

        async def continuation():
            nonlocal attempts
            attempts += 1
            raise RuntimeError(f"failure-{attempts}")

        async def fake_sleep(delay):
            sleeps.append(delay)

        with self.assertRaisesRegex(RuntimeError, "failure-2"):
            await run_github_continuation_with_retry(
                continuation, sleep=fake_sleep, retry_delay=0.8
            )

        self.assertEqual(attempts, 2)
        self.assertEqual(sleeps, [0.8])

    async def test_one_attempt_mode_does_not_retry(self):
        attempts = 0

        async def continuation():
            nonlocal attempts
            attempts += 1
            raise RuntimeError("terminal")

        with self.assertRaisesRegex(RuntimeError, "terminal"):
            await run_github_continuation_with_retry(
                continuation, max_attempts=1, retry_delay=0
            )

        self.assertEqual(attempts, 1)

    async def test_invalid_retry_limits_are_rejected(self):
        async def continuation():
            return "unused"

        with self.assertRaises(ValueError):
            await run_github_continuation_with_retry(continuation, max_attempts=0)
        with self.assertRaises(ValueError):
            await run_github_continuation_with_retry(continuation, retry_delay=-1)


class GitHubContinuationRuntimeWiringTests(unittest.TestCase):
    def test_runtime_retries_model_continuation_with_accumulated_history(self):
        runtime = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = runtime.read_text(encoding="utf-8")
        self.assertIn("from clouzer_github_continuation import (", source)
        self.assertIn("run_github_continuation_with_retry,", source)
        self.assertIn("plugin_follow_text, next_calls = await run_github_continuation_with_retry(", source)
        self.assertIn("extra_input=github_history", source)
        self.assertIn("additional_tools=turn_plugin_tools", source)

    def test_github_tool_execution_is_outside_retry_helper(self):
        runtime = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = runtime.read_text(encoding="utf-8")
        helper_call = source.index("plugin_follow_text, next_calls = await run_github_continuation_with_retry(")
        tool_loop = source.index("for github_index, github_call in enumerate(pending_github_calls")
        self.assertLess(tool_loop, helper_call)
        self.assertIn("github_history.extend(round_outputs)", source)


    def test_retry_status_edit_failure_cannot_abort_model_retry(self):
        runtime = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = runtime.read_text(encoding="utf-8")
        callback_start = source.index("async def _on_github_continuation_retry(")
        callback_end = source.index("inject_test_failure = github_continuation_test_fail_pending", callback_start)
        callback = source[callback_start:callback_end]
        self.assertIn("try:", callback)
        self.assertIn("await edit_turn_status_message(", callback)
        self.assertIn("except Exception as status_exc:", callback)
        self.assertIn("continuation_status_update_failed=%s", callback)
        self.assertIn("continuation_attempts_complete=true outcome=success", source)


class GitHubContinuationFaultInjectionGateTests(unittest.TestCase):
    def test_requires_both_environment_flag_and_explicit_prompt_marker(self):
        from clouzer_github_continuation import (
            GITHUB_CONTINUATION_TEST_MARKER,
            should_inject_github_continuation_test_failure,
        )
        self.assertTrue(should_inject_github_continuation_test_failure(
            "1", "please run " + GITHUB_CONTINUATION_TEST_MARKER
        ))
        self.assertFalse(should_inject_github_continuation_test_failure(
            "0", "please run " + GITHUB_CONTINUATION_TEST_MARKER
        ))
        self.assertFalse(should_inject_github_continuation_test_failure(
            "1", "ordinary GitHub read request"
        ))
        self.assertFalse(should_inject_github_continuation_test_failure(
            None, "please run " + GITHUB_CONTINUATION_TEST_MARKER
        ))

    def test_runtime_wires_one_shot_injection_inside_retry_operation(self):
        runtime = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = runtime.read_text(encoding="utf-8")
        self.assertIn('os.getenv("CLOUZER_TEST_GITHUB_CONTINUATION_FAIL_ONCE")', source)
        self.assertIn("should_inject_github_continuation_test_failure(", source)
        self.assertIn("fail_first_attempt=inject_test_failure", source)
        normal_chat = source.rfind("github_continuation_test_fail_pending = should_inject_github_continuation_test_failure(")
        normal_chat_start = source.rfind("if github_calls:", 0, normal_chat)
        normal_chat_end = source.find("while pending_github_calls", normal_chat)
        ordinary_turn_state = source.rfind("# This state is also rendered for ordinary turns", 0, normal_chat)
        self.assertGreater(normal_chat_start, ordinary_turn_state)
        self.assertIn("github_user_request_text,", source[normal_chat:normal_chat_end])
        self.assertIn("fault_injection_gate env_enabled=%s marker_present=%s armed=%s", source[normal_chat:normal_chat_end])
        self.assertIn('logging.warning(\n                        "[GITHUB-READ-ORCHESTRATION] fault_injection_gate', source[normal_chat:normal_chat_end])
        helper = Path(__file__).resolve().parents[1] / "clouzer_github_continuation.py"
        helper_source = helper.read_text(encoding="utf-8")
        self.assertIn("simulated first-attempt interruption", helper_source)
        self.assertIn("plugin_follow_text, next_calls = await run_github_continuation_with_retry(", source)
