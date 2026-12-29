"""Minimal Box OAuth callback service for CLOUZER.

Required environment:
  BOX_CLIENT_ID
  BOX_CLIENT_SECRET
  BOX_REDIRECT_URI (https://clouzer-auth.xsystemsdomains.xyz/callback)
Optional:
  BOX_OAUTH_PORT (defaults to PORT, then 15497)
  BOX_TOKEN_FILE (defaults to ./box_tokens.json)

Never log or return OAuth tokens to the browser.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
from clouzer_clipboard import register_clipboard_routes

log = logging.getLogger("clouzer.box_oauth")

BOX_AUTHORIZE_URL = "https://account.box.com/api/oauth2/authorize"
BOX_TOKEN_URL = "https://api.box.com/oauth2/token"


def _required_env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _token_path(user_id: int) -> Path:
    """Return an isolated token file for one Discord user; never share a global Box token."""
    uid = str(int(user_id))
    if not uid.isdigit() or int(uid) <= 0:
        raise ValueError("Discord user ID is invalid.")
    raw = Path((os.getenv("BOX_TOKEN_FILE") or "box_tokens.json").strip()).expanduser().resolve()
    directory = raw.parent / (raw.stem + "_users")
    return directory / (uid + ".json")


def _direct_public_base() -> str:
    """Return the configured stable public HTTPS origin for direct bot callbacks."""
    base = _required_env("CLOUZER_OAUTH_DIRECT_PUBLIC_URL").rstrip("/")
    if not base:
        return ""
    from urllib.parse import urlsplit
    parsed = urlsplit(base)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise RuntimeError("CLOUZER_OAUTH_DIRECT_PUBLIC_URL harus berupa origin HTTPS tanpa path.")
    return base


def create_box_login_url(user_id: int) -> str:
    """Create a short-lived, user-bound state and return the active OAuth login URL."""
    secret = _required_env("OAUTH_SHARED_SECRET")
    direct_base = _direct_public_base()
    direct_mode = (os.getenv("CLOUZER_OAUTH_DIRECT_CALLBACK") or "").strip().lower() in {"1", "true", "yes", "on"}
    broker_base = _required_env("OAUTH_PUBLIC_URL").rstrip("/")
    base = direct_base if direct_mode or direct_base else broker_base
    if direct_mode and not direct_base:
        raise RuntimeError("OAuth direct callback aktif tetapi URL publik HTTPS belum tersedia.")
    if len(secret) < 32 or not base.startswith("https://"):
        raise RuntimeError("OAuth HTTPS endpoint belum dikonfigurasi dengan benar.")
    issued = str(int(time.time()))
    uid = str(int(user_id))
    if not uid.isdigit() or int(uid) <= 0:
        raise ValueError("Discord user ID is invalid.")
    nonce = secrets.token_urlsafe(24)
    message = (issued + "." + uid + "." + nonce).encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    state = issued + "." + uid + "." + nonce + "." + signature
    return base + "/login?" + urlencode({"state": state})


def box_is_connected(user_id: int) -> bool:
    payload = _load_tokens(_token_path(user_id))
    return bool(payload and payload.get("access_token") and payload.get("refresh_token"))

def _box_redirect_uri() -> str:
    """Return the exact callback URI used by both authorization and token exchange."""
    direct_base = _direct_public_base()
    direct_mode = (os.getenv("CLOUZER_OAUTH_DIRECT_CALLBACK") or "").strip().lower() in {"1", "true", "yes", "on"}
    if direct_mode and not direct_base:
        raise RuntimeError("OAuth direct callback aktif tetapi URL publik HTTPS belum tersedia.")
    if direct_base:
        canonical = direct_base + "/callback"
        configured = _required_env("BOX_REDIRECT_URI")
        if configured.rstrip("/") != canonical:
            raise RuntimeError("BOX_REDIRECT_URI harus sama persis dengan CLOUZER_OAUTH_DIRECT_PUBLIC_URL/callback.")
        return canonical
    public_base = _required_env("OAUTH_PUBLIC_URL").rstrip("/")
    if public_base.startswith("https://"):
        canonical = public_base + "/callback"
        configured = _required_env("BOX_REDIRECT_URI")
        if configured and configured.rstrip("/") != canonical:
            log.warning("BOX_REDIRECT_URI differs from the active OAuth broker callback; using OAUTH_PUBLIC_URL/callback.")
        return canonical
    return _required_env("BOX_REDIRECT_URI")



def disconnect_box(user_id: int) -> None:
    path = _token_path(user_id)
    try:
        path.unlink()
    except FileNotFoundError:
        pass


async def verify_box_connection(user_id: int) -> dict:
    if not box_is_connected(user_id):
        return {"status": "not_connected", "connected": False}
    try:
        status, _, body = await box_api_request(
            "GET", "https://api.box.com/2.0/users/me",
            user_id=user_id, params={"fields": "id,name,login"},
        )
        payload = json.loads(body.decode("utf-8", errors="replace") or "{}")
        if status != 200 or not isinstance(payload, dict) or not payload.get("id"):
            return {"status": "verification_failed", "connected": False,
                    "reason": "Box tidak dapat memverifikasi akun yang tersimpan."}
        return {"status": "connected", "connected": True,
                "account_name": str(payload.get("name") or "Box user")[:120],
                "account_login": str(payload.get("login") or "")[:200]}
    except Exception as exc:
        log.warning("Box connection verification failed for Discord user %s (%s).",
                    int(user_id), type(exc).__name__)
        return {"status": "verification_failed", "connected": False,
                "reason": "Verifikasi Box gagal. Coba perbarui status atau hubungkan ulang."}


def _save_tokens(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.chmod(temp, 0o600)
    except OSError:
        pass
    os.replace(temp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


async def _health(_: web.Request) -> web.Response:
    return web.json_response({"service": "clouzer-box-oauth", "status": "ok"})

async def _direct_login(request: web.Request) -> web.StreamResponse:
    """Start Box OAuth with a Discord-user-bound signed state."""
    state = request.query.get("state", "")
    user_id = _box_user_from_state(state)
    if user_id is None:
        return web.Response(text="Permintaan koneksi tidak valid atau kedaluwarsa. Mulai ulang dari Discord.",
                            status=400, headers={"Cache-Control": "no-store"})
    try:
        redirect_uri = _box_redirect_uri()
    except RuntimeError:
        return web.Response(text="Konfigurasi callback Box tidak cocok.", status=503)
    query = urlencode({
        "response_type": "code",
        "client_id": _required_env("BOX_CLIENT_ID"),
        "redirect_uri": redirect_uri,
        "state": state,
        "access_type": "offline",
    })
    raise web.HTTPFound(BOX_AUTHORIZE_URL + "?" + query)


async def _direct_callback(request: web.Request) -> web.Response:
    """Exchange a validated callback and persist tokens under the Discord user ID."""
    if request.query.get("error"):
        return web.Response(text="Login Box dibatalkan atau ditolak. Kembali ke Discord dan coba lagi.",
                            status=400, headers={"Cache-Control": "no-store"})
    code = request.query.get("code", "")
    state = request.query.get("state", "")
    if not code or len(code) > 4096 or _box_user_from_state(state) is None:
        return web.Response(text="Callback Box tidak valid atau kedaluwarsa.",
                            status=400, headers={"Cache-Control": "no-store"})
    try:
        await process_box_broker_callback(code, state)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, RuntimeError):
        log.exception("Direct Box OAuth callback failed.")
        return web.Response(text="CLOUZER gagal menyelesaikan koneksi Box. Kembali ke Discord dan coba lagi.",
                            status=502, headers={"Cache-Control": "no-store"})
    return web.Response(
        text="Box berhasil terhubung ke CLOUZER. Token tersimpan untuk akun Discord yang memulai koneksi.",
        content_type="text/plain",
        headers={"Cache-Control": "no-store"},
    )



async def _login(request: web.Request) -> web.StreamResponse:
    client_id = request.app["client_id"]
    redirect_uri = request.app["redirect_uri"]
    state = secrets.token_urlsafe(32)
    request.app["states"][state] = time.monotonic()
    # Expire stale states and bound memory use.
    now = time.monotonic()
    states = request.app["states"]
    for old_state, created in list(states.items()):
        if now - created > 600:
            states.pop(old_state, None)
    while len(states) > 20:
        states.pop(next(iter(states)))
    query = urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
    })
    raise web.HTTPFound(BOX_AUTHORIZE_URL + "?" + query)


async def _callback(request: web.Request) -> web.Response:
    if request.query.get("error"):
        # Do not reflect arbitrary provider descriptions or credentials.
        log.warning("Box OAuth authorization was declined or failed.")
        return web.Response(text="Login Box gagal atau dibatalkan. Silakan buka /login dan coba lagi.",
                            status=400)

    code = request.query.get("code", "")
    state = request.query.get("state", "")
    if not code or not state:
        return web.Response(text="Callback tidak lengkap.", status=400)

    states = request.app["states"]
    created = states.pop(state, None)
    if created is None or time.monotonic() - created > 600:
        return web.Response(text="State OAuth tidak valid atau kedaluwarsa. Buka /login lagi.",
                            status=400)

    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": request.app["client_id"],
        "client_secret": request.app["client_secret"],
        "redirect_uri": request.app["redirect_uri"],
    }
    try:
        async with request.app["http"].post(
            BOX_TOKEN_URL, data=form, timeout=aiohttp.ClientTimeout(total=25)
        ) as response:
            payload = await response.json(content_type=None)
            if response.status != 200 or not isinstance(payload, dict) or not payload.get("access_token"):
                log.error("Box token exchange failed (HTTP %s).", response.status)
                return web.Response(text="Box menolak pertukaran token. Periksa Redirect URI dan konfigurasi aplikasi.",
                                    status=502)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        log.exception("Box token endpoint could not be reached.")
        return web.Response(text="Tidak dapat menghubungi layanan token Box. Coba lagi nanti.",
                            status=502)

    try:
        _save_tokens(request.app["token_path"], {
            "access_token": payload.get("access_token"),
            "refresh_token": payload.get("refresh_token"),
            "token_type": payload.get("token_type"),
            "expires_in": payload.get("expires_in"),
            "obtained_at": int(time.time()),
            "issued_token_type": payload.get("issued_token_type"),
        })
    except OSError:
        log.exception("Could not persist Box OAuth tokens.")
        return web.Response(text="Login berhasil, tetapi penyimpanan token gagal. Periksa storage server.",
                            status=500)

    log.info("Box OAuth authorization completed; tokens saved locally.")
    return web.Response(
        text="Koneksi OAuth Box berhasil. Token tersimpan aman di server. Kamu boleh menutup halaman ini.",
        content_type="text/plain",
    )


def _box_user_from_state(state: str) -> int | None:
    secret = _required_env("OAUTH_SHARED_SECRET")
    if not secret or len(secret) < 32 or not isinstance(state, str):
        return None
    parts = state.split(".")
    if len(parts) != 4:
        return None
    issued, user_id, nonce, supplied = parts
    if not issued.isdigit() or not user_id.isdigit() or int(user_id) <= 0 or not nonce or len(nonce) > 100:
        return None
    try:
        age = int(time.time()) - int(issued)
    except ValueError:
        return None
    if age < -60 or age > 600:
        return None
    message = (issued + "." + user_id + "." + nonce).encode("ascii", errors="ignore")
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return int(user_id) if hmac.compare_digest(expected, supplied) else None


async def process_box_broker_callback(code: str, state: str) -> None:
    """Validate Discord-bound state, exchange the code, and persist tokens per user."""
    user_id = _box_user_from_state(state)
    if not code or len(code) > 4096 or user_id is None:
        raise ValueError("Box OAuth callback state is invalid or expired.")
    client_id = _required_env("BOX_CLIENT_ID")
    client_secret = _required_env("BOX_CLIENT_SECRET")
    redirect_uri = _box_redirect_uri()
    if not client_id or not client_secret or not redirect_uri.startswith("https://") or not redirect_uri.endswith("/callback"):
        raise RuntimeError("Box OAuth credentials or HTTPS redirect URI are not configured.")
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }
    timeout = aiohttp.ClientTimeout(total=25)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(BOX_TOKEN_URL, data=form) as response:
            payload = await response.json(content_type=None)
            if response.status >= 500:
                log.error("Box token exchange through HTTPS broker returned HTTP %s.", response.status)
                raise aiohttp.ClientError("Box token endpoint is temporarily unavailable.")
            if response.status != 200 or not isinstance(payload, dict) or not payload.get("access_token"):
                log.error("Box token exchange through HTTPS broker failed (HTTP %s).", response.status)
                raise RuntimeError("Box authorization code exchange failed.")
            if not payload.get("refresh_token"):
                log.error("Box token exchange succeeded without a refresh token for Discord user %s.", user_id)
                raise RuntimeError(
                    "Box tidak menerbitkan refresh token. Pastikan login meminta offline access "
                    "dan aplikasi Box mengizinkan refresh token, lalu hubungkan ulang."
                )
    _save_tokens(_token_path(user_id), {
        "access_token": payload.get("access_token"),
        "refresh_token": payload.get("refresh_token"),
        "token_type": payload.get("token_type"),
        "expires_in": payload.get("expires_in"),
        "obtained_at": int(time.time()),
        "issued_token_type": payload.get("issued_token_type"),
    })
    log.info("Box OAuth callback completed for Discord user %s; tokens saved per user.", user_id)


async def _close_http_session(app: web.Application) -> None:
    await app["http"].close()


async def start_box_oauth_server() -> web.AppRunner | None:
    client_id = _required_env("BOX_CLIENT_ID")
    client_secret = _required_env("BOX_CLIENT_SECRET")
    redirect_uri = _required_env("BOX_REDIRECT_URI")
    box_enabled = bool(client_id and client_secret and redirect_uri)
    github_enabled = bool(
        (os.getenv("GITHUB_APP_ID") or "").strip()
        and (os.getenv("GITHUB_APP_SLUG") or "").strip()
        and (os.getenv("GITHUB_APP_SETUP_URL") or "").strip()
        and (
            (os.getenv("GITHUB_APP_PRIVATE_KEY") or "").strip()
            or (os.getenv("GITHUB_APP_PRIVATE_KEY_BASE64") or "").strip()
        )
    )
    if not box_enabled and not github_enabled:
        log.warning("OAuth listener disabled: configure Box OAuth or GitHub App settings.")
        return None

    port_raw = (os.getenv("BOX_OAUTH_PORT") or os.getenv("PORT") or "15497").strip()
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise RuntimeError("BOX_OAUTH_PORT/PORT must be a valid integer.") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("BOX_OAUTH_PORT/PORT is outside the valid TCP port range.")
    if box_enabled and (not redirect_uri.startswith("https://") or not redirect_uri.endswith("/callback")):
        raise RuntimeError("BOX_REDIRECT_URI must be the exact HTTPS callback URL ending in /callback.")

    app = web.Application(client_max_size=16 * 1024)
    register_clipboard_routes(app)
    app["http"] = aiohttp.ClientSession()
    app.on_cleanup.append(_close_http_session)
    app.router.add_get("/health", _health)
    direct_base = _direct_public_base()
    direct_mode = bool(direct_base) or (os.getenv("CLOUZER_OAUTH_DIRECT_CALLBACK") or "").strip().lower() in {"1", "true", "yes", "on"}
    if direct_mode:
        if box_enabled:
            if _box_redirect_uri() != direct_base + "/callback":
                raise RuntimeError("Direct Box callback URL is inconsistent.")
            app.router.add_get("/login", _direct_login)
            app.router.add_get("/callback", _direct_callback)
        if github_enabled and direct_base:
            expected_github = direct_base + "/github/callback"
            configured_github = _required_env("GITHUB_APP_SETUP_URL").rstrip("/")
            if configured_github != expected_github:
                raise RuntimeError("GITHUB_APP_SETUP_URL harus sama persis dengan CLOUZER_OAUTH_DIRECT_PUBLIC_URL/github/callback.")
    else:
        # Legacy HTTPS broker remains supported until direct callback mode is
        # configured and verified end-to-end for every provider.
        log.info("OAuth callback mode: external HTTPS broker.")
    if github_enabled:
        from clouzer_github_app import register_github_app_routes
        register_github_app_routes(app)

    runner = web.AppRunner(app, access_log=None)
    try:
        await runner.setup()
        site = web.TCPSite(runner, host="0.0.0.0", port=port)
        await site.start()
    except Exception:
        await runner.cleanup()
        await app["http"].close()
        raise
    log.warning("OAuth callback listener started on 0.0.0.0:%s (Box=%s, GitHub App=%s).", port, box_enabled, github_enabled)
    if not direct_mode and _required_env("OAUTH_PUBLIC_URL") and _required_env("OAUTH_SHARED_SECRET"):
        from clouzer_oauth_broker import run_oauth_broker
        app["oauth_broker_task"] = asyncio.create_task(run_oauth_broker(app), name="clouzer-oauth-https-broker")
        app.on_cleanup.append(lambda _app: _cancel_broker_task(_app))
    elif direct_mode:
        log.warning("OAuth direct callback mode enabled; broker polling is disabled. Waiting for a public HTTPS URL.")
    elif direct_base:
        log.warning("OAuth direct callback mode enabled at %s; broker polling is disabled for this process.", direct_base)
    return runner


async def _cancel_broker_task(app: web.Application) -> None:
    task = app.get("oauth_broker_task")
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# Refresh locks are isolated per Discord user to prevent cross-account token races.
_REFRESH_LOCKS: dict[str, asyncio.Lock] = {}


def _load_tokens(path: Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError):
        return None


async def get_valid_access_token(user_id: int) -> str:
    """Return a usable Box access token belonging only to the supplied Discord user."""
    uid = str(int(user_id))
    path = _token_path(int(user_id))
    lock = _REFRESH_LOCKS.setdefault(uid, asyncio.Lock())
    async with lock:
        current = _load_tokens(path)
        if not current:
            raise RuntimeError("Box belum terhubung ke akun Discord ini. Buka /plugin → Box → Hubungkan.")
        access_token = str(current.get("access_token") or "")
        refresh_token = str(current.get("refresh_token") or "")
        try:
            expires_in = max(0, int(current.get("expires_in") or 0))
            obtained_at = int(current.get("obtained_at") or 0)
        except (TypeError, ValueError):
            expires_in, obtained_at = 0, 0
        if access_token and obtained_at + expires_in > int(time.time()) + 90:
            return access_token
        if not refresh_token:
            raise RuntimeError("Refresh token Box tidak tersedia. Hubungkan ulang akun Box ini.")
        form = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": _required_env("BOX_CLIENT_ID"),
            "client_secret": _required_env("BOX_CLIENT_SECRET"),
        }
        if not form["client_id"] or not form["client_secret"]:
            raise RuntimeError("BOX_CLIENT_ID/BOX_CLIENT_SECRET belum dikonfigurasi.")
        timeout = aiohttp.ClientTimeout(total=25)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(BOX_TOKEN_URL, data=form) as response:
                    payload = await response.json(content_type=None)
                    if response.status != 200 or not isinstance(payload, dict) or not payload.get("access_token"):
                        log.error("Box refresh-token exchange failed (HTTP %s) for Discord user %s.",
                                  response.status, uid)
                        raise RuntimeError("Refresh token Box ditolak. Hubungkan ulang akun Box ini.")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            log.exception("Box refresh-token endpoint could not be reached for Discord user %s.", uid)
            raise RuntimeError("Tidak dapat memperbarui token Box; coba lagi nanti.") from exc
        rotated = {
            "access_token": payload.get("access_token"),
            "refresh_token": payload.get("refresh_token") or refresh_token,
            "token_type": payload.get("token_type") or current.get("token_type"),
            "expires_in": payload.get("expires_in"),
            "obtained_at": int(time.time()),
            "issued_token_type": payload.get("issued_token_type"),
        }
        _save_tokens(path, rotated)
        log.info("Box access token refreshed for Discord user %s.", uid)
        return str(rotated["access_token"])


async def box_api_request(method: str, endpoint: str, *, user_id: int, **kwargs):
    """Authenticated Box API request scoped to one Discord user's token."""
    if not endpoint.startswith("https://api.box.com/2.0/"):
        raise ValueError("Only Box API v2 HTTPS endpoints are allowed.")
    timeout = kwargs.pop("timeout", aiohttp.ClientTimeout(total=30))
    headers = dict(kwargs.pop("headers", {}) or {})
    for attempt in range(2):
        token = await get_valid_access_token(user_id)
        request_headers = dict(headers)
        request_headers["Authorization"] = "Bearer " + token
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.request(method.upper(), endpoint, headers=request_headers, **kwargs) as response:
                body = await response.read()
                if response.status == 401 and attempt == 0:
                    lock = _REFRESH_LOCKS.setdefault(str(int(user_id)), asyncio.Lock())
                    async with lock:
                        saved = _load_tokens(_token_path(user_id)) or {}
                        saved["obtained_at"] = 0
                        _save_tokens(_token_path(user_id), saved)
                    continue
                return response.status, response.headers, body
    raise RuntimeError("Box API authentication failed after token refresh.")
