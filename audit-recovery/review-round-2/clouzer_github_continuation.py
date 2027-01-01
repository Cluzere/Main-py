"""Bounded retry helper for GitHub model continuations.

Only the model continuation is retried. Callers must keep tool execution outside
this helper and close over the already accumulated tool history.
"""
import asyncio


async def run_github_continuation_with_retry(
    operation,
    *,
    on_retry=None,
    sleep=asyncio.sleep,
    retry_delay=0.8,
    max_attempts=2,
    fail_first_attempt=False,
):
    """Run a continuation with bounded retries, preserving caller-owned state."""
    if not callable(operation):
        raise TypeError("operation must be callable")
    if not isinstance(max_attempts, int) or max_attempts < 1:
        raise ValueError("max_attempts must be a positive integer")
    if retry_delay < 0:
        raise ValueError("retry_delay must be non-negative")

    for attempt in range(1, max_attempts + 1):
        try:
            if attempt == 1 and fail_first_attempt:
                raise RuntimeError(
                    "CLOUZER_TEST_GITHUB_CONTINUATION_FAIL_ONCE: simulated first-attempt interruption"
                )
            return await operation()
        except Exception as exc:
            if attempt >= max_attempts:
                raise
            if on_retry is not None:
                await on_retry(exc, attempt)
            if retry_delay:
                # Back off progressively to avoid hammering a provider during a short outage.
                await sleep(retry_delay * attempt)

    raise RuntimeError("unreachable continuation retry state")


# Runtime fault injection is intentionally opt-in and requires a request marker.
# This prevents a temporary environment flag from affecting unrelated GitHub turns.
GITHUB_CONTINUATION_TEST_MARKER = "[CLOUZER-CONTINUATION-FAIL-ONCE-TEST]"


def should_inject_github_continuation_test_failure(environment_value, request_text):
    """Return true only for an explicitly marked request with the test flag enabled."""
    return str(environment_value or "").strip() == "1" and GITHUB_CONTINUATION_TEST_MARKER in str(request_text or "")
