"""Bounded final-answer synthesis for completed GitHub tool chains."""

from typing import Any, Awaitable, Callable


async def synthesize_github_final_response(
    run_responses_ai: Callable[..., Awaitable[tuple[str, list[dict[str, Any]]]]],
    payload_messages: list[dict[str, Any]],
    status_msg: Any,
    mode: str,
    github_history: list[dict[str, Any]],
) -> tuple[str, int, str | None]:
    """Return final text, ignored call count, and an error marker.

    Exactly one tool-free provider call is made. Empty output is distinguished from
    provider exceptions so callers can report an honest, actionable failure.
    """
    try:
        text, calls = await run_responses_ai(
            payload_messages,
            status_msg,
            mode=mode,
            allow_tools=False,
            allow_image_tool=False,
            extra_input=github_history,
        )
    except Exception as exc:  # provider/network errors are surfaced as a safe marker
        return "", 0, type(exc).__name__
    normalized = text.strip() if isinstance(text, str) else ""
    return normalized, len(calls or []), None if normalized else "empty"
