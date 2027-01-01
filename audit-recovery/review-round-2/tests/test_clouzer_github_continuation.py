import unittest

from clouzer_github_continuation import run_github_continuation_with_retry


class GitHubContinuationRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_transient_continuation_with_progressive_backoff(self):
        attempts = []
        delays = []

        async def operation():
            attempts.append(len(attempts) + 1)
            if len(attempts) < 3:
                raise ConnectionError("simulated stream interruption")
            return "recovered"

        async def fake_sleep(delay):
            delays.append(delay)

        result = await run_github_continuation_with_retry(
            operation,
            sleep=fake_sleep,
            retry_delay=1.2,
            max_attempts=3,
        )

        self.assertEqual(result, "recovered")
        self.assertEqual(len(attempts), 3)
        self.assertEqual(delays, [1.2, 2.4])

    async def test_preserves_final_exception_after_retry_budget(self):
        attempts = []

        async def operation():
            attempts.append(1)
            raise TimeoutError("provider stream timed out")

        async def fake_sleep(_delay):
            return None

        with self.assertRaisesRegex(TimeoutError, "provider stream timed out"):
            await run_github_continuation_with_retry(
                operation,
                sleep=fake_sleep,
                retry_delay=0,
                max_attempts=3,
            )

        self.assertEqual(len(attempts), 3)


if __name__ == "__main__":
    unittest.main()
