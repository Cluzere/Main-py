"""Tests for the independent CLOUZER AI Supervisor evidence store."""
import asyncio
import json
import tempfile
import unittest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from clouzer_ai_supervisor import (
    build_supervisor_review_messages,
    configure_supervisor_channel,
    finish_supervisor_worker_task,
    get_supervisor_channel_owner,
    load_supervisor_evidence,
    record_supervisor_event,
    start_supervisor_task,
    summarize_supervisor_tool_result,
)


class SupervisorStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "supervisor.sqlite3"

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_channel_enable_disable_is_owner_scoped(self):
        self.assertTrue(await configure_supervisor_channel(1, 2, 99, True, self.db_path))
        self.assertEqual(await get_supervisor_channel_owner(1, 2, self.db_path), 99)
        self.assertTrue(await configure_supervisor_channel(1, 2, 99, False, self.db_path))
        self.assertIsNone(await get_supervisor_channel_owner(1, 2, self.db_path))

    async def test_task_events_are_ordered_and_secret_values_redacted(self):
        task_id = await start_supervisor_task(1, 2, 99, "Audit repository safely", self.db_path)
        self.assertTrue(task_id)
        await record_supervisor_event(
            task_id,
            "worker.tool.started",
            {"tool": "github_read_file", "api_token": "should-not-persist", "path": "src/a.py"},
            self.db_path,
        )
        await record_supervisor_event(
            task_id,
            "worker.tool.succeeded",
            {"tool": "github_read_file", "complete": True, "sha": "abc123", "content_chars": 120},
            self.db_path,
        )
        await finish_supervisor_worker_task(task_id, "worker_completed", "Audit summary", self.db_path)
        evidence = await load_supervisor_evidence(task_id, self.db_path)
        self.assertEqual([event["seq"] for event in evidence["events"]], [1, 2, 3, 4])
        serialized = json.dumps(evidence, ensure_ascii=False)
        self.assertNotIn("should-not-persist", serialized)
        self.assertIn("[REDACTED]", serialized)
        self.assertEqual(evidence["task"]["status"], "worker_completed")

    async def test_tool_summary_preserves_bounded_source_evidence_and_redacts_secrets(self):
        source = "private source text"
        summary = summarize_supervisor_tool_result(
            "github_read_file",
            {"owner": "Cluzere", "repo": "Main-py", "path": "src/a.py", "token": "secret"},
            {"success": True, "complete": True, "sha": "abc123",
             "content": source + "\\nAuthorization: Bearer ghp_" + ("A" * 30)},
        )
        serialized = json.dumps(summary)
        self.assertEqual(summary["content_chars"], len(source + "\\nAuthorization: Bearer ghp_" + ("A" * 30)))
        self.assertIn("private source text", summary["content_excerpt"])
        self.assertNotIn("ghp_" + ("A" * 30), serialized)
        self.assertNotIn("secret", serialized)
        self.assertEqual(summary["sha"], "abc123")
        self.assertEqual(summary["evidence_schema_version"], 2)

    async def test_tool_summary_keeps_ci_identity_and_log_tail(self):
        log = "START-OF-LOG\\n" + ("middle\\n" * 1800) + "Ran 6 tests in 0.005s\\nOK"
        summary = summarize_supervisor_tool_result(
            "github_fetch_workflow_job_logs",
            {"repo": "Cluzere/Main-py"},
            {"content": log, "run_id": 53028725436, "job_id": 164199577859,
             "head_sha": "9dda5ac290b5175a6fd77863fac62981d3190783",
             "status": "completed", "conclusion": "success",
             "html_url": "https://github.com/Cluzere/Main-py/actions/runs/53028725436"},
        )
        self.assertEqual(summary["run_id"], 53028725436)
        self.assertEqual(summary["job_id"], 164199577859)
        self.assertEqual(summary["head_sha"], "9dda5ac290b5175a6fd77863fac62981d3190783")
        self.assertEqual(summary["conclusion"], "success")
        self.assertTrue(summary["content_truncated"])
        self.assertIn("START-OF-LOG", summary["content_excerpt"])
        self.assertIn("Ran 6 tests", summary["content_excerpt"])
        self.assertIn("OK", summary["content_excerpt"])
        self.assertNotIn("middle\\n" * 500, summary["content_excerpt"])

    async def test_review_context_separates_worker_claim_from_events(self):
        task_id = await start_supervisor_task(1, 2, 99, "Read source and prove caller", self.db_path)
        evidence = await load_supervisor_evidence(task_id, self.db_path)
        messages = build_supervisor_review_messages(evidence, "I read everything and it passed.")
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("Worker prose is a claim, not evidence", messages[0]["content"])
        self.assertIn("worker_response", messages[1]["content"])
        self.assertIn("supervisor.task.started", messages[1]["content"])


    async def test_review_does_not_gate_worker_on_observer_runtime_access(self):
        task_id = await start_supervisor_task(1, 2, 99, "Create a test branch and run CI", self.db_path)
        evidence = await load_supervisor_evidence(task_id, self.db_path)
        system = build_supervisor_review_messages(evidence, "Worker could not inspect supervisor ledger.")
        prompt = system[0]["content"].lower()
        self.assertIn("do not require the worker to inspect supervisor status", prompt)
        self.assertIn("does not by itself block", prompt)
        self.assertIn("absence of an event means not attempted/not observed", prompt)
        self.assertIn("do not turn missing observer telemetry into a worker failure", prompt)

    async def test_review_requires_compact_single_cause_report(self):
        task_id = await start_supervisor_task(1, 2, 99, "Run tests", self.db_path)
        evidence = await load_supervisor_evidence(task_id, self.db_path)
        system = build_supervisor_review_messages(evidence, "No tests run.")
        prompt = system[0]["content"]
        self.assertIn("maximum 900 characters", prompt)
        self.assertIn("PENYEBAB UTAMA", prompt)
        self.assertIn("LANGKAH BERIKUTNYA", prompt)
        self.assertIn("Avoid repeating the same limitation", prompt)

    async def test_llmsrelay_payload_uses_opus_and_standard_chat_completions(self):
        from clouzer_ai_supervisor import _extract_llmsrelay_message_content
        self.assertEqual(
            _extract_llmsrelay_message_content({
                "choices": [{"message": {"content": "STATUS: PASS"}}]
            }),
            "STATUS: PASS",
        )
        self.assertEqual(
            _extract_llmsrelay_message_content({
                "choices": [{"message": {"content": [{"type": "text", "text": "STATUS: "}, {"text": "PASS"}]}}]
            }),
            "STATUS: \nPASS",
        )

    async def test_llmsrelay_review_uses_opus_default_and_openai_compatible_endpoint(self):
        import os
        from unittest.mock import patch
        from clouzer_ai_supervisor import run_llmsrelay_supervisor_review

        class FakeResponse:
            status = 200
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def json(self, content_type=None):
                return {"choices": [{"message": {"content": "STATUS: UNVERIFIED"}}]}
            async def text(self):
                return ""

        captured = {}
        class FakeSession:
            def __init__(self, **kwargs):
                self.timeout = kwargs.get("timeout")
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            def post(self, url, headers, json):
                captured["request"] = {"url": url, "headers": headers, "json": json}
                return FakeResponse()

        with patch.dict(os.environ, {
            "LLMSRELAY_API_KEY": "test-key",
            "LLMSRELAY_BASE_URL": "https://api.llmsrelay.com/v1",
        }, clear=False):
            os.environ.pop("LLMSRELAY_SUPERVISOR_MODEL", None)
            os.environ.pop("LLMSRELAY_SUPERVISOR_FALLBACK_MODEL", None)
            result = await run_llmsrelay_supervisor_review(
                [{"role": "system", "content": "judge"}],
                session_factory=FakeSession,
            )
        self.assertEqual(result, "STATUS: UNVERIFIED")
        self.assertEqual(captured["request"]["url"], "https://api.llmsrelay.com/v1/chat/completions")
        self.assertEqual(captured["request"]["json"]["model"], "claude-opus-5-5")
        self.assertEqual(captured["request"]["headers"]["Authorization"], "Bearer test-key")

    async def test_llmsrelay_review_fails_closed_without_key(self):
        import os
        from unittest.mock import patch
        from clouzer_ai_supervisor import run_llmsrelay_supervisor_review
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "LLMSRELAY_API_KEY"):
                await run_llmsrelay_supervisor_review([])


if __name__ == "__main__":
    unittest.main()
