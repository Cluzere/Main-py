import asyncio
import pathlib
import unittest

from clouzer_github_continuation import run_github_continuation_with_retry


ROOT = pathlib.Path(__file__).resolve().parent
RUNTIME = ROOT / "revisi_audit_final_main.py"


class GitHubContinuationRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_transient_failure_retries_same_history_without_replaying_tools(self):
        history = [
            {"type": "function_call", "name": "github_read_file", "call_id": "read-1"},
            {"type": "function_call_output", "call_id": "read-1", "output": "FILE_A_COMPLETE"},
        ]
        original_history = list(history)
        observed_history_ids = []
        attempts = 0
        sleeps = []
        retry_events = []

        async def continuation():
            nonlocal attempts
            attempts += 1
            observed_history_ids.append(id(history))
            self.assertEqual(history, original_history)
            if attempts == 1:
                raise RuntimeError("simulated ResponsesStreamInterrupted")
            return "continued", [{"name": "github_read_file", "call_id": "read-2"}]

        async def on_retry(exc, attempt):
            retry_events.append((str(exc), attempt))

        async def fake_sleep(delay):
            sleeps.append(delay)

        result = await run_github_continuation_with_retry(
            continuation,
            on_retry=on_retry,
            sleep=fake_sleep,
            retry_delay=0.8,
        )

        self.assertEqual(result[0], "continued")
        self.assertEqual(attempts, 2)
        self.assertEqual(observed_history_ids, [id(history), id(history)])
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

    async def test_single_attempt_mode_does_not_retry(self):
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


    async def test_retries_transient_continuation_up_to_three_attempts(self):
        attempts = 0
        async def continuation():
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise TimeoutError("temporary stream interruption")
            return "recovered"
        async def fake_sleep(_delay):
            return None
        result = await run_github_continuation_with_retry(
            continuation, sleep=fake_sleep, retry_delay=0, max_attempts=3
        )
        self.assertEqual(result, "recovered")
        self.assertEqual(attempts, 3)

    async def test_invalid_retry_limits_are_rejected(self):
        async def continuation():
            return "unused"

        with self.assertRaises(ValueError):
            await run_github_continuation_with_retry(continuation, max_attempts=0)
        with self.assertRaises(ValueError):
            await run_github_continuation_with_retry(continuation, retry_delay=-1)


class GitHubContinuationIntegrationTests(unittest.TestCase):
    def test_runtime_uses_retry_helper_with_accumulated_history(self):
        source = RUNTIME.read_text(encoding="utf-8")
        self.assertIn("from clouzer_github_continuation import (", source)
        self.assertIn("run_github_continuation_with_retry,", source)
        self.assertIn("plugin_follow_text, next_calls = await run_github_continuation_with_retry(", source)
        self.assertIn("extra_input=github_history", source)
        self.assertIn("additional_tools=turn_plugin_tools", source)
        self.assertIn("tool_choice=", source)

    def test_tool_execution_is_outside_the_retry_helper(self):
        source = RUNTIME.read_text(encoding="utf-8")
        helper_call = source.index("plugin_follow_text, next_calls = await run_github_continuation_with_retry(")
        tool_loop = source.index("for github_index, github_call in enumerate(pending_github_calls")
        self.assertLess(tool_loop, helper_call)
        self.assertIn("github_history.extend(round_outputs)", source)


if __name__ == "__main__":
    unittest.main()
