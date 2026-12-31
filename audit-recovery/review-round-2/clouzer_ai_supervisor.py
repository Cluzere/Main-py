"""Independent, evidence-led observer for supervised CLOUZER Discord sessions.

This module records bounded, redacted execution telemetry and prepares an isolated
review request for a second model call. It never executes worker tools or mutates
repositories. The caller owns authorization and all production safety gates.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

_DEFAULT_DB = Path(
    os.getenv("CLOUZER_SUPERVISOR_DB", "").strip()
    or (Path(__file__).resolve().parent / "clouzer_supervisor.sqlite3")
)
_MAX_EVENTS_PER_TASK = 160
_MAX_TASKS_RETAINED = 500
_TASK_RETENTION_SECONDS = 30 * 86400
_MAX_PAYLOAD_CHARS = 12_000
_SENSITIVE_KEY = re.compile(
    r"(?:token|secret|password|authorization|private.?key|api.?key|cookie|credential)",
    re.I,
)
_SECRET_PATTERNS = (
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*"), "Bearer [REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
)


def _db_path(db_path: str | os.PathLike[str] | None = None) -> str:
    return str(Path(db_path) if db_path is not None else _DEFAULT_DB)


def _connect(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    path = _db_path(db_path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=8.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=8000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS supervisor_channels (
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            owner_id INTEGER NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            updated_at REAL NOT NULL,
            PRIMARY KEY (guild_id, channel_id)
        );
        CREATE TABLE IF NOT EXISTS supervisor_tasks (
            task_id TEXT PRIMARY KEY,
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            owner_id INTEGER NOT NULL,
            goal TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS supervisor_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            created_at REAL NOT NULL,
            payload_json TEXT NOT NULL,
            UNIQUE(task_id, seq),
            FOREIGN KEY(task_id) REFERENCES supervisor_tasks(task_id)
        );
        CREATE INDEX IF NOT EXISTS idx_supervisor_events_task_seq
            ON supervisor_events(task_id, seq);
        """
    )
    return conn


def _safe_value(value: Any, key: str = "", depth: int = 0) -> Any:
    if _SENSITIVE_KEY.search(key or ""):
        return "[REDACTED]"
    if depth > 5:
        return "[DEPTH_LIMIT]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        text = value[:5000]
        for pattern, replacement in _SECRET_PATTERNS:
            text = pattern.sub(replacement, text)
        return text
    if isinstance(value, dict):
        safe = {}
        for index, (child_key, child_value) in enumerate(value.items()):
            if index >= 80:
                safe["_truncated"] = True
                break
            safe[str(child_key)[:120]] = _safe_value(child_value, str(child_key), depth + 1)
        return safe
    if isinstance(value, (list, tuple, set)):
        return [_safe_value(item, key, depth + 1) for item in list(value)[:80]]
    return str(type(value).__name__)


def _json_payload(payload: Any) -> str:
    safe = _safe_value(payload)
    encoded = json.dumps(safe, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded) > _MAX_PAYLOAD_CHARS:
        encoded = json.dumps(
            {"truncated": True, "preview": encoded[:_MAX_PAYLOAD_CHARS - 100]},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    return encoded


def _set_channel(guild_id: int, channel_id: int, owner_id: int, enabled: bool, db_path=None) -> bool:
    conn = _connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO supervisor_channels(guild_id, channel_id, owner_id, enabled, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                owner_id=excluded.owner_id, enabled=excluded.enabled, updated_at=excluded.updated_at
            """,
            (int(guild_id), int(channel_id), int(owner_id), int(bool(enabled)), time.time()),
        )
        conn.commit()
        return True
    finally:
        conn.close()


async def configure_supervisor_channel(
    guild_id: int, channel_id: int, owner_id: int, enabled: bool, db_path=None
) -> bool:
    try:
        return await asyncio.to_thread(_set_channel, guild_id, channel_id, owner_id, enabled, db_path)
    except Exception:
        return False


def _channel_owner(guild_id: int, channel_id: int, db_path=None):
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT owner_id FROM supervisor_channels WHERE guild_id=? AND channel_id=? AND enabled=1",
            (int(guild_id), int(channel_id)),
        ).fetchone()
        return int(row["owner_id"]) if row else None
    finally:
        conn.close()


async def get_supervisor_channel_owner(guild_id: int, channel_id: int, db_path=None):
    try:
        return await asyncio.to_thread(_channel_owner, guild_id, channel_id, db_path)
    except Exception:
        return None


def _start_task(guild_id: int, channel_id: int, owner_id: int, goal: str, db_path=None) -> str:
    task_id = uuid.uuid4().hex
    now = time.time()
    conn = _connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO supervisor_tasks(task_id,guild_id,channel_id,owner_id,goal,status,started_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (task_id, int(guild_id), int(channel_id), int(owner_id), str(_safe_value(goal))[:5000],
             "worker_running", now, now),
        )
        conn.commit()
        # Keep the local event store bounded across restarts and long-running use.
        cutoff = now - _TASK_RETENTION_SECONDS
        stale_ids = [
            row["task_id"] for row in conn.execute(
                "SELECT task_id FROM supervisor_tasks WHERE started_at < ?", (cutoff,)
            ).fetchall()
        ]
        overflow_ids = [
            row["task_id"] for row in conn.execute(
                "SELECT task_id FROM supervisor_tasks ORDER BY started_at DESC LIMIT -1 OFFSET ?",
                (_MAX_TASKS_RETAINED,),
            ).fetchall()
        ]
        expired_ids = list(dict.fromkeys(stale_ids + overflow_ids))
        if expired_ids:
            conn.executemany("DELETE FROM supervisor_events WHERE task_id=?", [(item,) for item in expired_ids])
            conn.executemany("DELETE FROM supervisor_tasks WHERE task_id=?", [(item,) for item in expired_ids])
            conn.commit()
    finally:
        conn.close()
    _record_event(task_id, "supervisor.task.started", {"goal": goal}, db_path)
    return task_id


async def start_supervisor_task(
    guild_id: int, channel_id: int, owner_id: int, goal: str, db_path=None
):
    try:
        return await asyncio.to_thread(_start_task, guild_id, channel_id, owner_id, goal, db_path)
    except Exception:
        return None


def _record_event(task_id: str, event_type: str, payload: Any, db_path=None) -> bool:
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq),0)+1 AS next_seq FROM supervisor_events WHERE task_id=?",
            (str(task_id),),
        ).fetchone()
        seq = int(row["next_seq"])
        conn.execute(
            "INSERT INTO supervisor_events(task_id,seq,event_type,created_at,payload_json) VALUES (?,?,?,?,?)",
            (str(task_id), seq, str(event_type)[:100], time.time(), _json_payload(payload)),
        )
        if seq > _MAX_EVENTS_PER_TASK:
            conn.execute(
                "DELETE FROM supervisor_events WHERE task_id=? AND seq<=?",
                (str(task_id), seq - _MAX_EVENTS_PER_TASK),
            )
        conn.execute(
            "UPDATE supervisor_tasks SET updated_at=? WHERE task_id=?",
            (time.time(), str(task_id)),
        )
        conn.commit()
        return True
    finally:
        conn.close()


async def record_supervisor_event(task_id: str | None, event_type: str, payload: Any, db_path=None) -> bool:
    if not task_id:
        return False
    try:
        return await asyncio.to_thread(_record_event, task_id, event_type, payload, db_path)
    except Exception:
        return False


def _finish_worker_task(task_id: str, status: str, worker_response: str, db_path=None) -> bool:
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE supervisor_tasks SET status=?, updated_at=? WHERE task_id=?",
            (str(status)[:40], time.time(), str(task_id)),
        )
        conn.commit()
    finally:
        conn.close()
    return _record_event(
        task_id,
        "worker.turn.finished",
        {"status": status, "response": worker_response[:5000]},
        db_path,
    )


async def finish_supervisor_worker_task(task_id: str | None, status: str, worker_response: str, db_path=None):
    if not task_id:
        return False
    try:
        return await asyncio.to_thread(_finish_worker_task, task_id, status, worker_response, db_path)
    except Exception:
        return False


def _load_evidence(task_id: str, db_path=None) -> dict[str, Any]:
    conn = _connect(db_path)
    try:
        task = conn.execute(
            "SELECT task_id,guild_id,channel_id,owner_id,goal,status,started_at,updated_at FROM supervisor_tasks WHERE task_id=?",
            (str(task_id),),
        ).fetchone()
        if task is None:
            return {}
        rows = conn.execute(
            "SELECT seq,event_type,created_at,payload_json FROM supervisor_events WHERE task_id=? ORDER BY seq LIMIT ?",
            (str(task_id), _MAX_EVENTS_PER_TASK),
        ).fetchall()
        return {
            "task": dict(task),
            "events": [
                {
                    "seq": int(row["seq"]),
                    "event_type": row["event_type"],
                    "created_at": float(row["created_at"]),
                    "payload": json.loads(row["payload_json"]),
                }
                for row in rows
            ],
        }
    finally:
        conn.close()


async def load_supervisor_evidence(task_id: str, db_path=None):
    try:
        return await asyncio.to_thread(_load_evidence, task_id, db_path)
    except Exception:
        return {}


def summarize_supervisor_tool_result(tool_name: str, arguments: dict, result: Any) -> dict[str, Any]:
    """Keep bounded, redacted result evidence rather than metadata-only summaries.

    GitHub file reads and workflow/log fetches must remain inspectable by the
    independent reviewer. Large payloads retain both the beginning and end so
    source identity and final CI verdict lines are not lost.
    """
    summary: dict[str, Any] = {
        "evidence_schema_version": 2,
        "tool": str(tool_name)[:100],
    }
    if isinstance(arguments, dict):
        for key in ("owner", "repo", "repository", "path", "ref", "branch", "offset", "max_chars"):
            if key in arguments:
                summary[key] = _safe_value(arguments[key], key)

    source = result if isinstance(result, dict) else {}
    if isinstance(source.get("data"), dict):
        nested = source["data"]
        if "success" in source:
            summary["success"] = _safe_value(source["success"], "success")
        source = nested

    for key in (
        "success", "complete", "truncated", "segment_only", "offset", "next_offset",
        "sha", "content_sha", "commit_sha", "head_sha", "head_commit_sha",
        "path", "branch", "repository", "total_count", "chunks_read", "size",
        "run_id", "run_number", "job_id", "workflow_id", "check_suite_id",
        "status", "conclusion", "event", "name", "html_url", "url",
    ):
        if key in source and not _SENSITIVE_KEY.search(key):
            summary[key] = _safe_value(source[key], key)

    content = source.get("content")
    if isinstance(content, str):
        summary["content_chars"] = len(content)
        excerpt_limit = 4600
        if len(content) <= excerpt_limit:
            excerpt = content
            summary["content_truncated"] = False
        else:
            head_chars = 1400
            tail_chars = excerpt_limit - head_chars
            excerpt = (
                content[:head_chars]
                + "\n...[middle omitted; original content retained only by source]...\n"
                + content[-tail_chars:]
            )
            summary["content_truncated"] = True
        summary["content_excerpt"] = _safe_value(excerpt, "content")

    for key in ("repositories", "files", "items", "jobs", "workflow_runs", "check_runs"):
        if isinstance(source.get(key), list):
            summary[key + "_count"] = len(source[key])
    return summary

def build_supervisor_review_messages(evidence: dict[str, Any], worker_response: str) -> list[dict[str, str]]:
    """Build a strict but non-blocking review prompt for the post-turn observer."""
    review_input = {
        "task": evidence.get("task", {}),
        "events": evidence.get("events", []),
        "worker_response": str(_safe_value(worker_response))[:5000],
    }
    system = (
        "You are CLOUZER AI Supervisor, an independent post-turn QA judge. "
        "You are an observer, not the worker and not a tool executor. Never claim to run tools, "
        "inspect live Discord state, read the runtime database directly, or repair code. "
        "Worker prose is a claim, not evidence. Judge only the supplied task and execution events. "
        "CRITICAL NON-BLOCKING RULE: do not require the worker to inspect Supervisor status, read the "
        "Supervisor event ledger, or call a separate Supervisor tool before doing its assigned work. "
        "Those are observer-internal responsibilities, not worker prerequisites. Missing access to "
        "Supervisor runtime observability does not by itself block an otherwise executable GitHub task. "
        "Do not infer that a GitHub tool is unavailable merely because no event exists; absence of an "
        "event means NOT ATTEMPTED/NOT OBSERVED unless an explicit tool-discovery result or tool error "
        "proves unavailability. If worker tools are available in its own tool catalog, the worker should "
        "attempt the requested operation and record the actual result. "
        "Distinguish tool_requested, tool_started, tool_succeeded, tool_failed, cache_reused, and "
        "verified_postcondition. A tool call proves only the fields in its event payload. A successful "
        "GitHub read does not prove a write; a successful CI run applies only to its exact head SHA. "
        "Use PASS only when the goal's required postconditions are supported by matching evidence. "
        "Use FAIL for a demonstrated incorrect result, BLOCKED for a proven external/tool prerequisite "
        "that prevents progress, and UNVERIFIED when evidence is missing or incomplete. "
        "Do not turn missing observer telemetry into a worker failure. Do not ask the user to explain "
        "internal tool names when the worker can inspect its own exposed tool catalog. "
        "Identify the single primary cause and one next action; separate NOT RUN from FAIL. "
        "Respond in concise Indonesian, maximum 900 characters, using exactly these sections: "
        "STATUS, PENYEBAB UTAMA, BUKTI, BELUM TERBUKTI, LANGKAH BERIKUTNYA. "
        "Avoid repeating the same limitation in multiple sections. Never fabricate events or claim "
        "you changed code, ran tools, contacted Discord, or repaired anything."
    )
    user = (
        "Evaluate this completed worker turn using only the attached evidence. "
        "Do not assume events that are absent. Do not treat observer-internal status/ledger access "
        "as a prerequisite for the worker task.\n\n"
        + json.dumps(review_input, ensure_ascii=False, separators=(",", ":"), default=str)[:30000]
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


async def run_llmsrelay_supervisor_review(messages: list[dict[str, str]], *, session_factory=None) -> str:
    """Run an isolated Claude review through the OpenAI-compatible LLMsRelay API.

    Opus is the default judge. Sonnet is used only when the relay explicitly
    rejects the configured primary model as unavailable/unsupported.
    """
    import aiohttp

    api_key = (os.getenv("LLMSRELAY_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("LLMSRELAY_API_KEY belum diatur di environment X Systems.")

    base_url = (os.getenv("LLMSRELAY_BASE_URL") or "https://api.llmsrelay.com/v1").strip().rstrip("/")
    from urllib.parse import urlsplit
    parsed = urlsplit(base_url)
    if (parsed.scheme.lower() != "https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise RuntimeError("LLMSRELAY_BASE_URL harus berupa URL HTTPS yang valid tanpa kredensial.")

    primary = (os.getenv("LLMSRELAY_SUPERVISOR_MODEL") or "claude-opus-5-5").strip()
    fallback = (os.getenv("LLMSRELAY_SUPERVISOR_FALLBACK_MODEL") or "claude-sonnet-4.6").strip()
    models = [primary]
    if fallback and fallback != primary:
        models.append(fallback)

    timeout = aiohttp.ClientTimeout(total=90, connect=15, sock_read=75)
    factory = session_factory or aiohttp.ClientSession
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with factory(timeout=timeout) as session:
        for index, model in enumerate(models):
            payload = {
                "model": model,
                "messages": messages,
                "temperature": 0.1,
                "max_tokens": 1200,
                "stream": False,
            }
            async with session.post(
                base_url + "/chat/completions", headers=headers, json=payload
            ) as response:
                if response.status in {400, 404, 422} and index + 1 < len(models):
                    body = (await response.text())[:1000]
                    lowered = body.lower()
                    if any(marker in lowered for marker in (
                        "model_not_found", "model_not_supported", "model not found",
                        "model not supported", "unsupported model", "does not exist",
                    )):
                        continue
                if response.status < 200 or response.status >= 300:
                    body = (await response.text())[:1000]
                    raise RuntimeError(f"LLMsRelay HTTP {response.status}: {body}")
                data = await response.json(content_type=None)
                content = _extract_llmsrelay_message_content(data)
                if not content:
                    raise RuntimeError("LLMsRelay mengembalikan respons tanpa teks review.")
                return content
    raise RuntimeError("LLMsRelay tidak mengembalikan hasil review.")


def _extract_llmsrelay_message_content(data: Any) -> str:
    """Normalize standard Chat Completions text content without trusting shape."""
    if not isinstance(data, dict):
        return ""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return ""
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts).strip()
    return ""
