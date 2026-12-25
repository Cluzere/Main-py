"""Per-Discord-user GitHub OAuth for Clouzer.

Requires GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, GITHUB_REDIRECT_URI and
GITHUB_TOKEN_ENCRYPTION_KEY (a Fernet key). Tokens are encrypted at rest.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

log = logging.getLogger("clouzer.github_oauth")
AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
API_USER_URL = "https://api.github.com/user"
_pending: dict[str, tuple[str, float]] = {}
_pending_lock = asyncio.Lock()
_store_lock = asyncio.Lock()


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _token_path() -> Path:
    return Path(_env("GITHUB_TOKEN_FILE") or "github_tokens.enc.json").expanduser().resolve()


def _fernet():
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise RuntimeError("Dependency cryptography belum terpasang.") from exc
    key = _env("GITHUB_TOKEN_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError("GITHUB_TOKEN_ENCRYPTION_KEY belum diatur.")
    try:
        return Fernet(key.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("GITHUB_TOKEN_ENCRYPTION_KEY bukan Fernet key yang valid.") from exc


def _load_store() -> dict:
    path = _token_path()
    if not path.exists():
        return {}
    if path.stat().st_size > 2 * 1024 * 1024:
        raise RuntimeError("Penyimpanan token GitHub melewati batas ukuran.")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or any(not str(k).isdigit() or not isinstance(v, dict) for k, v in data.items()):
        raise RuntimeError("Format penyimpanan token GitHub tidak valid.")
    return data


def _save_store(data: dict) -> None:
    path = _token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        try:
            if os.path.exists(temp):
                os.unlink(temp)
        except OSError:
            pass


async def create_github_authorization_url(discord_user_id: int) -> str:
    client_id = _env("GITHUB_CLIENT_ID")
    redirect_uri = _env("GITHUB_REDIRECT_URI")
    if not client_id or not _env("GITHUB_CLIENT_SECRET") or not redirect_uri:
        raise RuntimeError("GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, dan GITHUB_REDIRECT_URI wajib dikonfigurasi.")
    if not redirect_uri.startswith("https://") or not redirect_uri.endswith("/github/callback"):
        raise RuntimeError("GITHUB_REDIRECT_URI harus HTTPS dan berakhir dengan /github/callback.")
    # Fail before opening the provider page if secure token storage is unavailable.
    _fernet()
    state = secrets.token_urlsafe(32)
    async with _pending_lock:
        now = time.monotonic()
        for old, (_, created) in list(_pending.items()):
            if now - created > 600:
                _pending.pop(old, None)
        while len(_pending) >= 500:
            _pending.pop(next(iter(_pending)))
        _pending[state] = (str(int(discord_user_id)), now)
    return AUTHORIZE_URL + "?" + urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "read:user public_repo",
        "state": state,
    })


async def github_is_connected(discord_user_id: int) -> bool:
    try:
        record = _load_store().get(str(int(discord_user_id)))
        if not record or not record.get("token"):
            return False
        token = _fernet().decrypt(record["token"].encode("ascii")).decode("utf-8")
        return bool(token)
    except Exception:
        return False


async def disconnect_github(discord_user_id: int) -> bool:
    async with _store_lock:
        data = await asyncio.to_thread(_load_store)
        record = data.get(str(int(discord_user_id)))
        if not record:
            return False
        encrypted = str(record.get("token") or "")
        token = _fernet().decrypt(encrypted.encode("ascii")).decode("utf-8") if encrypted else ""
        client_id, client_secret = _env("GITHUB_CLIENT_ID"), _env("GITHUB_CLIENT_SECRET")
        if token:
            if not client_id or not client_secret:
                raise RuntimeError("Konfigurasi Client ID/Secret diperlukan untuk mencabut akses GitHub.")
            timeout = aiohttp.ClientTimeout(total=15)
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.delete(
                        f"https://api.github.com/applications/{client_id}/grant",
                        auth=aiohttp.BasicAuth(client_id, client_secret),
                        json={"access_token": token},
                        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
                    ) as response:
                        if response.status not in (204, 404):
                            raise RuntimeError("GitHub belum mengonfirmasi pencabutan akses. Token lokal tetap dipertahankan.")
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                raise RuntimeError("Tidak dapat menghubungi GitHub untuk mencabut akses. Token lokal tetap dipertahankan.") from exc
        data.pop(str(int(discord_user_id)), None)
        await asyncio.to_thread(_save_store, data)
        return True


async def _github_callback(request: web.Request) -> web.Response:
    if request.query.get("error"):
        return web.Response(text="Otorisasi GitHub dibatalkan atau ditolak. Kembali ke Discord dan coba lagi.", status=400)
    code, state = request.query.get("code", ""), request.query.get("state", "")
    if not code or not state:
        return web.Response(text="Callback GitHub tidak lengkap.", status=400)
    async with _pending_lock:
        pending = _pending.pop(state, None)
    if not pending or time.monotonic() - pending[1] > 600:
        return web.Response(text="Sesi OAuth tidak valid atau kedaluwarsa. Jalankan Connect dari Discord lagi.", status=400)
    user_id = pending[0]
    client_id, client_secret = _env("GITHUB_CLIENT_ID"), _env("GITHUB_CLIENT_SECRET")
    redirect_uri = _env("GITHUB_REDIRECT_URI")
    if not client_id or not client_secret or not redirect_uri:
        return web.Response(text="Konfigurasi OAuth GitHub belum lengkap.", status=503)
    timeout = aiohttp.ClientTimeout(total=20)
    try:
        async with request.app["http"].post(
            TOKEN_URL,
            data={"client_id": client_id, "client_secret": client_secret, "code": code, "redirect_uri": redirect_uri},
            headers={"Accept": "application/json"},
            timeout=timeout,
        ) as response:
            token_data = await response.json(content_type=None)
            if response.status != 200 or not isinstance(token_data, dict) or not token_data.get("access_token"):
                log.warning("GitHub OAuth token exchange rejected (HTTP %s).", response.status)
                return web.Response(text="GitHub menolak pertukaran token. Periksa Client ID, Secret, dan callback URL.", status=502)
        access_token = str(token_data["access_token"])
        async with request.app["http"].get(
            API_USER_URL,
            headers={"Authorization": "Bearer " + access_token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
            timeout=timeout,
        ) as response:
            profile = await response.json(content_type=None)
            if response.status != 200 or not isinstance(profile, dict) or not profile.get("id"):
                log.warning("GitHub identity verification failed (HTTP %s).", response.status)
                return web.Response(text="Identitas akun GitHub tidak dapat diverifikasi.", status=502)
        encrypted = _fernet().encrypt(access_token.encode("utf-8")).decode("ascii")
        async with _store_lock:
            data = await asyncio.to_thread(_load_store)
            data[user_id] = {
                "token": encrypted,
                "github_user_id": int(profile["id"]),
                "login": str(profile.get("login") or "")[:100],
                "connected_at": int(time.time()),
            }
            await asyncio.to_thread(_save_store, data)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, RuntimeError):
        log.exception("GitHub OAuth callback failed.")
        return web.Response(text="Koneksi GitHub gagal diproses. Periksa konfigurasi dan coba lagi.", status=502)
    return web.Response(
        text="GitHub berhasil terhubung ke akun Discord Clouzer kamu. Kembali ke Discord; status koneksi akan tampil Connected.",
        content_type="text/plain",
    )


def register_github_oauth_routes(app: web.Application) -> bool:
    if not (_env("GITHUB_CLIENT_ID") and _env("GITHUB_CLIENT_SECRET") and _env("GITHUB_REDIRECT_URI")):
        return False
    redirect_uri = _env("GITHUB_REDIRECT_URI")
    if not redirect_uri.startswith("https://") or not redirect_uri.endswith("/github/callback"):
        raise RuntimeError("GITHUB_REDIRECT_URI harus HTTPS dan berakhir dengan /github/callback.")
    app.router.add_get("/github/callback", _github_callback)
    return True
