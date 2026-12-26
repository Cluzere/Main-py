"""Bounded, short-lived clipboard handoff for the CLOUZER Wispbyte web listener."""
from __future__ import annotations

import html
import os
import secrets
import time
from collections import OrderedDict
from urllib.parse import urlsplit

from aiohttp import web

CLIPBOARD_TTL_SECONDS = 300
CLIPBOARD_MAX_ENTRIES = 32
CLIPBOARD_MAX_TEXT_CHARS = 150_000
CLIPBOARD_MAX_TOTAL_CHARS = 1_000_000
DEFAULT_PUBLIC_BASE_URL = "https://clouzer-box.wispbyte.app"


class ClipboardStore:
    """In-memory single-use payload store with strict TTL and aggregate limits."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._items: OrderedDict[str, tuple[str, float]] = OrderedDict()
        self._total_chars = 0

    def _purge_expired(self) -> None:
        now = self._clock()
        for token, (payload, expires_at) in list(self._items.items()):
            if expires_at <= now:
                self._items.pop(token, None)
                self._total_chars -= len(payload)

    def put(self, payload: str) -> str:
        if not isinstance(payload, str) or not payload.strip():
            raise ValueError("Clipboard payload must be a non-empty string.")
        if len(payload) > CLIPBOARD_MAX_TEXT_CHARS:
            raise ValueError("Clipboard payload exceeds the 150,000-character limit.")
        self._purge_expired()
        while self._items and (
            len(self._items) >= CLIPBOARD_MAX_ENTRIES
            or self._total_chars + len(payload) > CLIPBOARD_MAX_TOTAL_CHARS
        ):
            _, (old_payload, _) = self._items.popitem(last=False)
            self._total_chars -= len(old_payload)
        if len(payload) > CLIPBOARD_MAX_TOTAL_CHARS:
            raise ValueError("Clipboard payload exceeds the aggregate storage limit.")
        token = secrets.token_urlsafe(32)
        self._items[token] = (payload, self._clock() + CLIPBOARD_TTL_SECONDS)
        self._total_chars += len(payload)
        return token

    def get(self, token: str) -> str | None:
        self._purge_expired()
        item = self._items.get(token)
        if item is None:
            return None
        self._items.move_to_end(token)
        return item[0]

    def consume(self, token: str) -> bool:
        self._purge_expired()
        item = self._items.pop(token, None)
        if item is None:
            return False
        self._total_chars -= len(item[0])
        return True

    @property
    def stats(self) -> tuple[int, int]:
        self._purge_expired()
        return len(self._items), self._total_chars


_CLIPBOARD_STORE = ClipboardStore()


def create_clipboard_payload(payload: str) -> str:
    """Create a bounded temporary payload used by the Discord copy button."""
    return _CLIPBOARD_STORE.put(payload)


def clipboard_public_base_url() -> str:
    """Resolve the existing Wispbyte HTTPS hostname; no second hosting service is used."""
    candidates = [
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
async function acknowledge(){const r=await fetch('/clipboard/'+token+'/copied',{method:'POST',cache:'no-store'});if(!r.ok)throw new Error('Konfirmasi penghapusan gagal');payload='';textArea.value='';copyButton.disabled=true;confirmButton.style.display='none';status.textContent='✅ Berhasil disalin. Data sementara sudah dihapus dari server.';}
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
