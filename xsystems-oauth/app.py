"""HTTPS OAuth callback broker for CLOUZER on X Systems.

This service only receives Box/GitHub browser callbacks and queues them in SQLite.
The CLOUZER bot polls this website over outbound HTTPS; this app never calls the bot.
"""
from __future__ import annotations

import hashlib
import html
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode

from flask import Flask, Response, jsonify, redirect, request

def _load_private_config(path: Path | None = None) -> None:
    """Load private KEY=VALUE settings without shell execution or env overrides."""
    config_path = path or Path(__file__).resolve().with_name("oauth.env")
    try:
        lines = config_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key and key.replace("_", "").isalnum():
            os.environ.setdefault(key, value)


# Keep oauth.env beside app.py, outside public/static directories.
_load_private_config()

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 256 * 1024




DEFAULT_DB = Path(__file__).resolve().with_name("data") / "oauth_queue.sqlite3"
DB_PATH = Path((os.getenv("OAUTH_DB_PATH") or str(DEFAULT_DB)).strip()).expanduser()

# Persistent, bounded broker diagnostics. Never log query strings, request bodies,
# OAuth codes, state values, authorization headers, or token payloads.
LOG_PATH = DB_PATH.parent / "oauth_broker.log"
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
if not any(getattr(handler, "baseFilename", None) == str(LOG_PATH.resolve()) for handler in app.logger.handlers):
    _log_handler = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    _log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    app.logger.addHandler(_log_handler)
app.logger.setLevel(logging.INFO)
BOX_AUTHORIZE_URL = "https://account.box.com/api/oauth2/authorize"
QUEUE_LIMIT = 500
EVENT_TTL_SECONDS = 600
CLAIM_TTL_SECONDS = 45


def _secret() -> str:
    value = (os.getenv("OAUTH_SHARED_SECRET") or "").strip()
    if len(value) < 32:
        raise RuntimeError("OAUTH_SHARED_SECRET is not configured correctly.")
    return value


def _db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA secure_delete=ON")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS oauth_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            provider TEXT NOT NULL,
            state TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            claim_until INTEGER NOT NULL DEFAULT 0,
            UNIQUE(provider, state)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_oauth_events_claim ON oauth_events(claim_until, id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS clipboard_payloads (token TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_clipboard_expiry ON clipboard_payloads(expires_at)")
    return conn


def _enqueue(provider: str, state: str, payload: dict) -> None:
    if not state or len(state) > 512:
        raise ValueError("Invalid OAuth state.")
    now = int(time.time())
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM oauth_events WHERE created_at < ?", (now - EVENT_TTL_SECONDS,))
        count = db.execute("SELECT COUNT(*) FROM oauth_events").fetchone()[0]
        existing = db.execute(
            "SELECT id FROM oauth_events WHERE provider=? AND state=?",
            (provider, state),
        ).fetchone()
        if not existing and count >= QUEUE_LIMIT:
            raise RuntimeError("OAuth callback queue is full.")
        db.execute(
            "INSERT OR IGNORE INTO oauth_events(provider,state,payload,created_at) VALUES(?,?,?,?)",
            (provider, state, encoded, now),
        )


def _valid_api_request() -> bool:
    supplied = request.headers.get("X-Clouzer-OAuth-Secret", "")
    expected = os.getenv("OAUTH_SHARED_SECRET", "").strip()
    return len(expected) >= 32 and hmac.compare_digest(supplied, expected)


def _valid_box_state(state: str) -> bool:
    """Accept only a short-lived state signed by the bot and bound to a Discord user."""
    try:
        secret = _secret()
    except RuntimeError:
        return False
    if not isinstance(state, str) or len(state) > 512:
        return False
    parts = state.split(".")
    if len(parts) != 4:
        return False
    issued, user_id, nonce, supplied = parts
    if not issued.isdigit() or not user_id.isdigit() or int(user_id) <= 0 or not nonce:
        return False
    try:
        age = int(time.time()) - int(issued)
    except ValueError:
        return False
    if age < -60 or age > 600:
        return False
    message = (issued + "." + user_id + "." + nonce).encode("ascii", errors="ignore")
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, supplied)


@app.before_request
def _diagnostic_request_start():
    request.environ["clouzer_started_at"] = time.monotonic()


@app.after_request
def _diagnostic_request_finish(response):
    started = request.environ.get("clouzer_started_at")
    duration_ms = round((time.monotonic() - started) * 1000, 1) if started else -1
    # Path only: query parameters can contain OAuth state/code and are forbidden in logs.
    app.logger.info("http method=%s path=%s status=%s duration_ms=%s",
                    request.method, request.path[:120], response.status_code, duration_ms)
    return response


@app.get("/")
def index():
    return jsonify({"service": "clouzer-oauth-https-broker", "status": "online"})


@app.get("/health")
def health():
    try:
        with _db() as db:
            db.execute("SELECT 1")
        configured = len((os.getenv("OAUTH_SHARED_SECRET") or "").strip()) >= 32
        return jsonify({"service": "clouzer-oauth-https-broker", "status": "ok",
                        "broker_secret_configured": configured})
    except Exception:
        app.logger.exception("OAuth broker health check failed.")
        return jsonify({"service": "clouzer-oauth-https-broker", "status": "error"}), 503


@app.get("/login")
def box_login():
    client_id = (os.getenv("BOX_CLIENT_ID") or "").strip()
    redirect_uri = (os.getenv("BOX_REDIRECT_URI") or "").strip()
    if not client_id or not redirect_uri.startswith("https://") or not redirect_uri.endswith("/callback"):
        return Response("Box OAuth website configuration is incomplete.", status=503, content_type="text/plain")
    state = request.args.get("state", "")
    if not _valid_box_state(state):
        return Response("Invalid or expired connection request. Return to Discord and press Connect again.",
                        status=400, content_type="text/plain",
                        headers={"Cache-Control": "no-store"})
    query = urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        # Box only issues a refresh token when offline access is requested.
        "access_type": "offline",
    })
    return redirect(BOX_AUTHORIZE_URL + "?" + query, code=302)


@app.get("/callback")
def box_callback():
    state = request.args.get("state", "")
    if request.args.get("error"):
        return Response("Box login was cancelled or rejected. Return to Discord and try again.",
                        status=400, content_type="text/plain")
    code = request.args.get("code", "")
    if not code or not state or not _valid_box_state(state):
        return Response("Incomplete, invalid, or expired Box OAuth callback.", status=400,
                        content_type="text/plain", headers={"Cache-Control": "no-store"})
    try:
        _enqueue("box", state, {"code": code, "state": state})
    except (ValueError, RuntimeError):
        app.logger.exception("Could not queue Box OAuth callback.")
        return Response("Could not queue Box login. Return to Discord and try again.",
                        status=503, content_type="text/plain")
    return Response("Box callback received. Return to Discord; CLOUZER is completing the connection.",
                    status=202, content_type="text/plain",
                    headers={"Cache-Control": "no-store"})


@app.get("/github/callback")
def github_callback():
    state = request.args.get("state", "")
    installation_id = request.args.get("installation_id", "")
    setup_action = request.args.get("setup_action", "")
    if not state or not installation_id.isdigit() or len(installation_id) > 20 or setup_action not in {"install", "update"}:
        return Response("Incomplete GitHub App callback.", status=400, content_type="text/plain")
    try:
        _enqueue("github", state, {
            "state": state,
            "installation_id": installation_id,
            "setup_action": setup_action,
        })
    except (ValueError, RuntimeError):
        app.logger.exception("Could not queue GitHub App callback.")
        return Response("Could not queue GitHub connection. Return to Discord and try again.",
                        status=503, content_type="text/plain")
    return Response("GitHub callback received. Return to Discord; CLOUZER is verifying the installation.",
                    status=202, content_type="text/plain",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/oauth/poll")
def poll_events():
    if not _valid_api_request():
        return jsonify({"error": "unauthorized"}), 401
    try:
        limit = min(10, max(1, int(request.args.get("limit", "10"))))
    except ValueError:
        return jsonify({"error": "invalid_limit"}), 400
    now = int(time.time())
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM oauth_events WHERE created_at < ?", (now - EVENT_TTL_SECONDS,))
        rows = db.execute(
            "SELECT id, provider, payload FROM oauth_events "
            "WHERE claim_until <= ? ORDER BY id ASC LIMIT ?",
            (now, limit),
        ).fetchall()
        if not rows:
            return ("", 204, {"Cache-Control": "no-store"})
        ids = [int(row["id"]) for row in rows]
        placeholders = ",".join("?" for _ in ids)
        db.execute(
            f"UPDATE oauth_events SET claim_until=? WHERE id IN ({placeholders})",
            [now + CLAIM_TTL_SECONDS, *ids],
        )
        events = [{
            "id": int(row["id"]),
            "provider": row["provider"],
            "payload": json.loads(row["payload"]),
        } for row in rows]
    return jsonify({"events": events}), 200, {"Cache-Control": "no-store"}


@app.post("/api/oauth/ack")
def acknowledge_event():
    if not _valid_api_request():
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    event_id = str(body.get("id", ""))
    if not event_id.isdigit():
        return jsonify({"error": "invalid_event_id"}), 400
    with _db() as db:
        db.execute("DELETE FROM oauth_events WHERE id=?", (int(event_id),))
    return ("", 204, {"Cache-Control": "no-store"})

@app.get("/api/diagnostics/logs")
def diagnostics_logs():
    if not _valid_api_request():
        return jsonify({"error": "unauthorized"}), 401
    try:
        limit = min(200, max(1, int(request.args.get("limit", "120"))))
    except ValueError:
        return jsonify({"error": "invalid_limit"}), 400
    lines = []
    try:
        if LOG_PATH.is_file():
            with LOG_PATH.open("r", encoding="utf-8", errors="replace") as handle:
                lines = handle.readlines()[-limit:]
    except OSError:
        app.logger.exception("Could not read broker diagnostic log.")
        return jsonify({"error": "log_unavailable"}), 503
    try:
        with _db() as db:
            queue_count = int(db.execute("SELECT COUNT(*) FROM oauth_events").fetchone()[0])
            clipboard_count = int(db.execute("SELECT COUNT(*) FROM clipboard_payloads").fetchone()[0])
    except Exception:
        app.logger.exception("Could not read broker diagnostic counters.")
        queue_count, clipboard_count = -1, -1
    return jsonify({
        "service": "clouzer-oauth-https-broker",
        "generated_at": int(time.time()),
        "log_lines": [line.rstrip("\\r\\n")[:1200] for line in lines],
        "queue_depth": queue_count,
        "active_clipboard_records": clipboard_count,
        "log_rotation": {"max_bytes": 1_000_000, "backups": 3},
    }), 200, {"Cache-Control": "no-store"}


@app.post("/api/clipboard/create")
def create_clipboard():
    if not _valid_api_request():
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True) or {}
    payload = body.get("payload")
    if not isinstance(payload, str) or not payload.strip() or len(payload) > 200_000:
        return jsonify({"error": "invalid_payload"}), 400
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with _db() as db:
        db.execute("DELETE FROM clipboard_payloads WHERE expires_at <= ?", (now,))
        db.execute("INSERT INTO clipboard_payloads(token,payload,created_at,expires_at) VALUES(?,?,?,?)",
                   (token, payload, now, now + 300))
    return jsonify({"token": token, "expires_in": 300}), 201, {"Cache-Control": "no-store"}


@app.get("/clipboard/<token>")
def clipboard_page(token):
    with _db() as db:
        row = db.execute("SELECT payload FROM clipboard_payloads WHERE token=? AND expires_at>?",
                         (token, int(time.time()))).fetchone()
    if not row:
        return Response("Clipboard session expired.", status=410, content_type="text/plain")
    safe_payload = html.escape(row["payload"])
    page = (
        "<!doctype html><html lang='id'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<meta name='referrer' content='no-referrer'><title>Clouzer Clipboard</title>"
        "<style>:root{color-scheme:dark}body{font:16px system-ui;background:#080b10;color:#eee;padding:20px}"
        "main{max-width:700px;margin:6vh auto;background:#111923;padding:22px;border-radius:16px}"
        "textarea{width:100%;height:65vh;box-sizing:border-box;background:#080b10;color:#eee;padding:12px}"
        "button{padding:14px 22px;background:#1b8992;color:white;border:0;border-radius:10px;font-weight:700}</style>"
        "</head><body><main><h2>Clouzer Clipboard</h2>"
        "<p>Link berlaku lima menit. Tekan tombol untuk menyalin seluruh teks.</p>"
        "<textarea id='payload' readonly>" + safe_payload + "</textarea>"
        "<p><button id='copy'>Salin Semua</button></p><p id='status' role='status'></p>"
        "<script>document.getElementById('copy').addEventListener('click',async function(){"
        "const area=document.getElementById('payload');const status=document.getElementById('status');"
        "try{await navigator.clipboard.writeText(area.value);status.textContent='Berhasil disalin.';}"
        "catch(e){area.focus();area.select();status.textContent='Teks dipilih. Gunakan Copy dari menu browser.';}"
        "});</script></main></body></html>"
    )
    return Response(page, content_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                             "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"})



if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "26011")))
