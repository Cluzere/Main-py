import unittest
from unittest.mock import AsyncMock

from clouzer_github_finalization import synthesize_github_final_response


class GithubFinalSynthesisTests(unittest.IsolatedAsyncioTestCase):
    async def test_activity_only_history_gets_tool_free_final_text(self):
        runner = AsyncMock(return_value=("  Ringkasan berhasil dibaca.  ", []))
        history = [
            {"type": "function_call", "name": "github_read_file", "call_id": "read-1"},
            {"type": "function_call_output", "call_id": "read-1", "output": "complete=true"},
            {"type": "function_call", "name": "clouzer_activity", "call_id": "activity-1"},
            {"type": "function_call_output", "call_id": "activity-1", "output": "displayed=true"},
        ]
        text, ignored, error = await synthesize_github_final_response(
            runner, [{"role": "user", "content": "Baca file"}], object(), "fast", history
        )
        self.assertEqual(text, "Ringkasan berhasil dibaca.")
        self.assertEqual((ignored, error), (0, None))
        self.assertEqual(runner.await_count, 1)
        self.assertEqual(runner.await_args.kwargs["allow_tools"], False)
        self.assertEqual(runner.await_args.kwargs["allow_image_tool"], False)
        self.assertIs(runner.await_args.kwargs["extra_input"], history)

    async def test_empty_final_output_is_reported_not_fabricated(self):
        runner = AsyncMock(return_value=("", [{"name": "unexpected_tool"}]))
        text, ignored, error = await synthesize_github_final_response(
            runner, [], object(), "fast", [{"type": "function_call_output"}]
        )
        self.assertEqual(text, "")
        self.assertEqual(ignored, 3)
        self.assertEqual(error, "empty")
        self.assertEqual(runner.await_count, 3)

    async def test_provider_exception_is_returned_as_error_marker(self):
        runner = AsyncMock(side_effect=TimeoutError("provider timeout"))
        text, ignored, error = await synthesize_github_final_response(
            runner, [], object(), "fast", [{"type": "function_call_output"}]
        )
        self.assertEqual(text, "")
        self.assertEqual(ignored, 0)
        self.assertEqual(error, "TimeoutError")
        self.assertEqual(runner.await_count, 3)


if __name__ == "__main__":
    unittest.main()
