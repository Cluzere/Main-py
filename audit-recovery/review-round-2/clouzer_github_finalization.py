"""Resilient final-answer synthesis for completed GitHub tool chains.

The final answer must not depend on a second provider call after GitHub work has
already completed. We retry transient provider failures, then render a truthful
local fallback from the persisted function_call_output records.
"""

import asyncio
import json
from typing import Any, Awaitable, Callable


def build_github_fallback(github_history: list[dict[str, Any]]) -> str:
    """Render saved GitHub tool results without inventing a model-generated summary."""
    names_by_call_id: dict[str, str] = {}
    outputs: list[tuple[str, Any]] = []
    for item in github_history or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "function_call":
            call_id = str(item.get("call_id") or "")
            if call_id:
                names_by_call_id[call_id] = str(item.get("name") or "GitHub tool")
        elif item.get("type") == "function_call_output":
            call_id = str(item.get("call_id") or "")
            raw = item.get("output", "")
            if raw is None or raw == "":
                continue
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
            except (TypeError, ValueError):
                parsed = raw
            if parsed is None or parsed == "":
                continue
            outputs.append((names_by_call_id.get(call_id, "GitHub tool"), parsed))

    if not outputs:
        return ""

    # Keep the emergency fallback useful in Discord. Raw JSON dumps made a
    # failed synthesis look like a multi-page answer and buried the actual status.
    parts = [
        "⚠️ Rangkuman otomatis gagal; status singkat hasil GitHub yang tersimpan:",
    ]
    remaining = 9000
    for index, (name, result) in enumerate(outputs[:8], 1):
        if remaining <= 0:
            parts.append("[Hasil lain tidak ditampilkan agar pesan tetap ringkas.]")
            break
        if isinstance(result, dict):
            success = result.get("success")
            data = result.get("data", result.get("result", result))
            if success is False:
                rendered = "GAGAL: " + str(result.get("reason") or result.get("error") or "operasi gagal")
            elif isinstance(data, dict):
                fields = []
                for key in ("path", "ref", "sha", "complete", "total", "count", "url", "message", "state"):
                    value = data.get(key)
                    if value is not None:
                        fields.append(f"{key}={value}")
                rendered = "; ".join(fields) or "Berhasil; detail tersimpan."
                if data.get("content"):
                    rendered += f"; konten={len(str(data['content']))} karakter"
            else:
                rendered = "Berhasil."
        else:
            rendered = str(result)
        block = f"{index}. **{name}** — {rendered[:1200]}"
        parts.append(block)
        remaining -= len(block)
    if len(outputs) > 8:
        parts.append(f"[{len(outputs) - 8} hasil lain tidak ditampilkan.]")
    return "\n".join(parts)


async def synthesize_github_final_response(
    run_responses_ai: Callable[..., Awaitable[tuple[str, list[dict[str, Any]]]]],
    payload_messages: list[dict[str, Any]],
    status_msg: Any,
    mode: str,
    github_history: list[dict[str, Any]],
) -> tuple[str, int, str | None]:
    """Retry bounded synthesis; always fall back to persisted tool results if possible."""
    last_error: str | None = None
    ignored_call_count = 0
    for attempt in range(3):
        try:
            text, calls = await run_responses_ai(
                payload_messages,
                status_msg,
                mode=mode,
                allow_tools=False,
                allow_image_tool=False,
                extra_input=github_history,
            )
            ignored_call_count += len(calls or [])
            normalized = text.strip() if isinstance(text, str) else ""
            if normalized:
                return normalized, ignored_call_count, None
            last_error = "empty"
        except Exception as exc:
            last_error = type(exc).__name__
        if attempt < 2:
            await asyncio.sleep(1.0 * (attempt + 1))

    fallback = build_github_fallback(github_history)
    if fallback:
        return fallback, ignored_call_count, "fallback:" + str(last_error or "empty")
    return "", ignored_call_count, last_error or "empty"
