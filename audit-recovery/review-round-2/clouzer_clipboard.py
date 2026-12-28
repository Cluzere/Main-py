"""Bounded clipboard handoff for the CLOUZER HTTPS website."""
from __future__ import annotations

import asyncio
import html
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

CLIPBOARD_TTL_SECONDS = 300
CLIPBOARD_MAX_ENTRIES = 32
CLIPBOARD_MAX_TEXT_CHARS = 200_000
CLIPBOARD_MAX_TOTAL_CHARS = 1_000_000
DEFAULT_PUBLIC_BASE_URL = "https://clouzer-auth.xsystemsdomains.xyz"


class ClipboardStore:
    """SQLite-backed single-use payload store shared across restarts/workers."""

    def __init__(self, clock=time.time, db_path: str | None = None):
        self._clock = clock
        configured_path = os.getenv("CLIPBOARD_STORE_PATH")
        if db_path is not None:
            self.db_path = db_path
        elif configured_path:
            self.db_path = configured_path
        else:
            # Hosting layouts differ: Wispbyte nests the repository one level
            # deeper than X Systems. Find the actual Pterodactyl container root
            # instead of assuming a fixed number of parent directories.
            source_dir = os.path.dirname(os.path.abspath(__file__))
            candidates = [source_dir]
            parent = source_dir
            while True:
                parent = os.path.dirname(parent)
                if parent == os.path.dirname(parent):
                    break
                candidates.append(parent)
            container_root = next(
                (candidate for candidate in candidates
                 if os.path.basename(candidate).lower() == "container"
                 and os.path.isdir(candidate)),
                os.path.abspath(os.getcwd()),
            )
            self.db_path = os.path.join(container_root, "clouzer_clipboard.sqlite3")
        parent = os.path.dirname(os.path.abspath(self.db_path))
        os.makedirs(parent, exist_ok=True)
        with self._database() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS clipboard_payloads (
                    token TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_clipboard_expiry ON clipboard_payloads(expires_at)"
            )
        self._restrict_file_permissions()

    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=5.0)
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA journal_mode=DELETE")
        return db

    @contextmanager
    def _database(self):
        db = self._connect()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _restrict_file_permissions(self) -> None:
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            # Some hosting filesystems do not expose chmod; the store remains
            # protected by the hosting account's directory permissions.
            pass

    @staticmethod
    def _purge_expired(db, now: float) -> None:
        db.execute("DELETE FROM clipboard_payloads WHERE expires_at <= ?", (now,))

    def put(self, payload: str) -> str:
        if not isinstance(payload, str) or not payload.strip():
            raise ValueError("Clipboard payload must be a non-empty string.")
        if len(payload) > CLIPBOARD_MAX_TEXT_CHARS:
            raise ValueError("Clipboard payload exceeds the 200,000-character limit.")
        if len(payload) > CLIPBOARD_MAX_TOTAL_CHARS:
            raise ValueError("Clipboard payload exceeds the aggregate storage limit.")

        now = self._clock()
        token = secrets.token_urlsafe(32)
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            self._purge_expired(db, now)
            count, total_chars = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(payload)), 0) FROM clipboard_payloads"
            ).fetchone()
            while count >= CLIPBOARD_MAX_ENTRIES or total_chars + len(payload) > CLIPBOARD_MAX_TOTAL_CHARS:
                oldest = db.execute(
                    "SELECT token, length(payload) FROM clipboard_payloads "
                    "ORDER BY created_at ASC, rowid ASC LIMIT 1"
                ).fetchone()
                if oldest is None:
                    break
                db.execute("DELETE FROM clipboard_payloads WHERE token = ?", (oldest[0],))
                count -= 1
                total_chars -= int(oldest[1])
            db.execute(
                "INSERT INTO clipboard_payloads(token, payload, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token, payload, now, now + CLIPBOARD_TTL_SECONDS),
            )
        self._restrict_file_permissions()
        return token

    def get(self, token: str) -> str | None:
        now = self._clock()
        with self._database() as db:
            self._purge_expired(db, now)
            row = db.execute(
                "SELECT payload FROM clipboard_payloads WHERE token = ? AND expires_at > ?",
                (token, now),
            ).fetchone()
        self._restrict_file_permissions()
        return row[0] if row else None

    def consume(self, token: str) -> bool:
        now = self._clock()
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            self._purge_expired(db, now)
            cursor = db.execute(
                "DELETE FROM clipboard_payloads WHERE token = ? AND expires_at > ?",
                (token, now),
            )
            removed = cursor.rowcount > 0
        self._restrict_file_permissions()
        return removed

    @property
    def stats(self) -> tuple[int, int]:
        now = self._clock()
        with self._database() as db:
            self._purge_expired(db, now)
            row = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(payload)), 0) FROM clipboard_payloads"
            ).fetchone()
        self._restrict_file_permissions()
        return int(row[0]), int(row[1])


_CLIPBOARD_STORE = ClipboardStore()


def create_clipboard_payload(payload: str) -> str:
    """Create a bounded temporary payload used by the Discord copy button."""
    return _CLIPBOARD_STORE.put(payload)


def clipboard_public_base_url() -> str:
    """Resolve the configured CLOUZER HTTPS website hostname."""
    candidates = [
        (os.getenv("OAUTH_PUBLIC_URL") or "").strip(),
        (os.getenv("CLIPBOARD_PUBLIC_BASE_URL") or "").strip(),
        (os.getenv("GITHUB_APP_SETUP_URL") or "").strip(),
        (os.getenv("BOX_REDIRECT_URI") or "").strip(),
        DEFAULT_PUBLIC_BASE_URL,
    ]
    for candidate in candidates:
        if not candidate:
            continue
        parsed = urlsplit(candidate)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password:
            return f"https://{parsed.netloc}"
    raise RuntimeError("No public HTTPS base URL is configured for the Wispbyte clipboard page.")


async def create_clipboard_payload_async(payload: str) -> str:
    """Create a short-lived clipboard payload on the HTTPS X Systems website."""
    if not isinstance(payload, str) or not payload.strip():
        raise ValueError("Clipboard payload must be a non-empty string.")
    if len(payload) > CLIPBOARD_MAX_TEXT_CHARS:
        raise ValueError("Clipboard payload exceeds the 200,000-character limit.")
    base = (os.getenv("OAUTH_PUBLIC_URL") or "").strip().rstrip("/")
    secret = (os.getenv("OAUTH_SHARED_SECRET") or "").strip()
    if not base.startswith("https://") or len(secret) < 32:
        raise RuntimeError("X Systems clipboard HTTPS broker is not configured.")
    timeout = aiohttp.ClientTimeout(total=12, connect=5)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(base + "/api/clipboard/create",
                json={"payload": payload}, headers={"X-Clouzer-OAuth-Secret": secret}) as response:
                data = await response.json(content_type=None)
                if response.status != 201 or not isinstance(data, dict):
                    raise RuntimeError("X Systems clipboard service rejected the payload.")
                token = data.get("token")
                if not isinstance(token, str) or not token or any(ch not in
                    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for ch in token):
                    raise RuntimeError("X Systems clipboard service returned an invalid token.")
                return token
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        raise RuntimeError("Could not create the X Systems clipboard link.") from exc

def clipboard_public_url(token: str) -> str:
    if not token or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for ch in token):
        raise ValueError("Invalid clipboard token.")
    return f"{clipboard_public_base_url()}/clipboard/{token}"


async def _clipboard_page(request: web.Request) -> web.Response:
    token = request.match_info["token"]
    if request.app["clipboard_store"].get(token) is None:
        return web.Response(text="Sesi clipboard tidak ditemukan atau sudah kedaluwarsa. Tekan tombol Salin Teks di Discord lagi.",
                            status=410, content_type="text/plain", headers={"Cache-Control": "no-store"})
    safe_token = html.escape(token, quote=True)
    page = """<!doctype html>
<html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Clouzer Clipboard</title>
<style>
:root{color-scheme:dark}body{font:16px system-ui,sans-serif;background:#080b10;color:#eef2f7;margin:0;padding:24px}
main{max-width:620px;margin:8vh auto;background:#111923;border:1px solid #263545;border-radius:18px;padding:24px}
h1{font-size:22px;margin-top:0}p{color:#aab7c6;line-height:1.5}
button{width:100%;padding:15px;border:0;border-radius:12px;background:#1b8992;color:white;font-weight:700;font-size:16px}
textarea{display:none;width:100%;min-height:220px;margin:14px 0;padding:12px;box-sizing:border-box;background:#080b10;color:#eef2f7;border:1px solid #405164;border-radius:10px}
#confirm{display:none;margin-top:10px;background:#34465a}#status{margin-top:14px;min-height:24px}
</style></head><body><main><h1>📋 Clouzer Clipboard</h1>
<p>Jawaban lengkap sudah siap. Tekan tombol di bawah untuk menyalin seluruh teks sekaligus.</p>
<button id="copy" disabled>Memuat teks…</button><textarea id="text" readonly></textarea>
<button id="confirm">Saya sudah menyalin — hapus data</button><p id="status" role="status"></p></main>
<script>
const token=__TOKEN__;
const copyButton=document.getElementById('copy'), textArea=document.getElementById('text');
const confirmButton=document.getElementById('confirm'), status=document.getElementById('status');
let payload='';
async function acknowledge(){const r=await fetch('/clipboard/'+token+'/copied',{method:'POST',cache:'no-store'});if(!r.ok)throw new Error('Konfirmasi penghapusan gagal');payload='';textArea.value='';copyButton.disabled=true;confirmButton.style.display='none';status.textContent='';status.style.display='none';}
async function copyPayload(){if(!payload)return false;try{if(!navigator.clipboard||!navigator.clipboard.writeText)throw new Error('Clipboard API tidak tersedia');await navigator.clipboard.writeText(payload);await acknowledge();return true;}catch(e){return false;}}
function showManualFallback(){copyButton.disabled=false;copyButton.textContent='Salin Semua';textArea.style.display='block';textArea.focus();textArea.select();confirmButton.style.display='block';status.textContent='Penyalinan otomatis dibatasi browser. Teks sudah dipilih; tekan Salin Semua atau gunakan Copy dari menu browser, lalu hapus data sementara.';}
(async()=>{try{const r=await fetch('/clipboard/'+token+'/content',{cache:'no-store'});if(!r.ok)throw new Error('Sesi kedaluwarsa');payload=await r.text();textArea.value=payload;copyButton.textContent='Mencoba salin otomatis…';status.textContent='Mencoba menyalin jawaban ke clipboard…';if(!await copyPayload()){showManualFallback();}}catch(e){copyButton.disabled=true;status.textContent='⚠️ '+e.message;}})();
copyButton.addEventListener('click',async()=>{if(!payload)return;if(await copyPayload())return;showManualFallback();});
confirmButton.addEventListener('click',async()=>{try{await acknowledge();}catch(e){status.textContent='⚠️ Data belum terhapus. Tutup halaman dan coba lagi.';}});
</script></body></html>"""
    page = page.replace("__TOKEN__", __import__("json").dumps(safe_token))
    return web.Response(text=page, content_type="text/html",
                        headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache",
                                 "Referrer-Policy": "no-referrer",
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"})


async def _clipboard_content(request: web.Request) -> web.Response:
    payload = request.app["clipboard_store"].get(request.match_info["token"])
    if payload is None:
        return web.Response(text="Sesi clipboard kedaluwarsa.", status=410,
                            headers={"Cache-Control": "no-store"})
    return web.Response(text=payload, content_type="text/plain", charset="utf-8",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


async def _clipboard_copied(request: web.Request) -> web.Response:
    removed = request.app["clipboard_store"].consume(request.match_info["token"])
    if not removed:
        return web.Response(status=410, headers={"Cache-Control": "no-store"})
    return web.Response(status=204, headers={"Cache-Control": "no-store"})


def register_clipboard_routes(app: web.Application) -> None:
    app["clipboard_store"] = _CLIPBOARD_STORE
    app.router.add_get("/clipboard/{token}", _clipboard_page)
    app.router.add_get("/clipboard/{token}/content", _clipboard_content)
    app.router.add_post("/clipboard/{token}/copied", _clipboard_copied)
