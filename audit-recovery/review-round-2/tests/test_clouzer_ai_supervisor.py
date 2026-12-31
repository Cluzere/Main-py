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

    async def test_tool_summary_omits_source_content(self):
        summary = summarize_supervisor_tool_result(
            "github_read_file",
            {"owner": "Cluzere", "repo": "Main-py", "path": "src/a.py", "token": "secret"},
            {"complete": True, "sha": "abc123", "content": "private source text"},
        )
        self.assertEqual(summary["content_chars"], len("private source text"))
        self.assertNotIn("private source text", json.dumps(summary))
        self.assertNotIn("secret", json.dumps(summary))

    async def test_review_context_separates_worker_claim_from_events(self):
        task_id = await start_supervisor_task(1, 2, 99, "Read source and prove caller", self.db_path)
        evidence = await load_supervisor_evidence(task_id, self.db_path)
        messages = build_supervisor_review_messages(evidence, "I read everything and it passed.")
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("Worker prose is a claim, not evidence", messages[0]["content"])
        self.assertIn("worker_response", messages[1]["content"])
        self.assertIn("supervisor.task.started", messages[1]["content"])


if __name__ == "__main__":
    unittest.main()
