"""GitHub App installation integration for Clouzer.

Uses one Clouzer-owned GitHub App. Installation IDs are mapped to Discord user IDs;
short-lived installation tokens are minted on demand and never persisted.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from collections import OrderedDict
from typing import Any
from urllib.parse import quote


import aiohttp
import discord
from aiohttp import web

log = logging.getLogger("clouzer.github_app")
API = "https://api.github.com"
PENDING: dict[str, tuple[str, float]] = {}
PENDING_LOCK = asyncio.Lock()
STORE_LOCK = asyncio.Lock()
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}
_PAT_CACHE: dict[str, tuple[str, float]] = {}
_REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
MAX_FILE_BYTES = 20 * 1024 * 1024

MAX_RESPONSE_BYTES = 1024 * 1024
# Cache a decoded blob during multi-chunk reads so pagination does not download
# the same GitHub Contents/Blob response repeatedly. Keys include Discord user
# identity to prevent cross-account content reuse.
_GITHUB_FILE_CACHE: OrderedDict[tuple[str, str, str, str], tuple[float, str, str, int, int]] = OrderedDict()
_GITHUB_FILE_CACHE_BYTES = 0
_GITHUB_FILE_CACHE_LIMIT = 24 * 1024 * 1024
_GITHUB_FILE_CACHE_TTL = 90.0


def _github_file_cache_get(key):
    global _GITHUB_FILE_CACHE_BYTES
    entry = _GITHUB_FILE_CACHE.get(key)
    if entry is None:
        return None
    expires_at, decoded, sha, size_bytes, weight = entry
    if expires_at <= time.monotonic():
        _GITHUB_FILE_CACHE.pop(key, None)
        _GITHUB_FILE_CACHE_BYTES = max(0, _GITHUB_FILE_CACHE_BYTES - weight)
        return None
    _GITHUB_FILE_CACHE.move_to_end(key)
    return decoded, sha, size_bytes


def _github_file_cache_set(key, decoded, sha, size_bytes):
    global _GITHUB_FILE_CACHE_BYTES
    weight = len(decoded.encode("utf-8"))
    if weight <= 0 or weight > _GITHUB_FILE_CACHE_LIMIT:
        return
    old = _GITHUB_FILE_CACHE.pop(key, None)
    if old is not None:
        _GITHUB_FILE_CACHE_BYTES = max(0, _GITHUB_FILE_CACHE_BYTES - old[4])
    while _GITHUB_FILE_CACHE and _GITHUB_FILE_CACHE_BYTES + weight > _GITHUB_FILE_CACHE_LIMIT:
        _, evicted = _GITHUB_FILE_CACHE.popitem(last=False)
        _GITHUB_FILE_CACHE_BYTES = max(0, _GITHUB_FILE_CACHE_BYTES - evicted[4])
    _GITHUB_FILE_CACHE[key] = (
        time.monotonic() + _GITHUB_FILE_CACHE_TTL, decoded, sha, size_bytes, weight
    )
    _GITHUB_FILE_CACHE_BYTES += weight


def _github_file_cache_clear():
    global _GITHUB_FILE_CACHE_BYTES
    _GITHUB_FILE_CACHE.clear()
    _GITHUB_FILE_CACHE_BYTES = 0


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _private_key():
    try:
        from cryptography.hazmat.primitives import serialization
    except ImportError as exc:
        raise RuntimeError("Dependency cryptography belum terpasang.") from exc
    raw_b64 = _env("GITHUB_APP_PRIVATE_KEY_BASE64")
    raw = ""
    if raw_b64:
        try:
            raw = base64.b64decode(raw_b64, validate=True).decode("utf-8")
        except Exception as exc:
            raise RuntimeError("GITHUB_APP_PRIVATE_KEY_BASE64 tidak valid.") from exc
    else:
        raw = _env("GITHUB_APP_PRIVATE_KEY")
    raw = raw.replace("\\n", "\n")
    if not raw:
        raise RuntimeError("GITHUB_APP_PRIVATE_KEY atau GITHUB_APP_PRIVATE_KEY_BASE64 belum diatur.")
    try:
        return serialization.load_pem_private_key(raw.encode("utf-8"), password=None)
    except Exception as exc:
        raise RuntimeError("Private key GitHub App tidak valid.") from exc


def _jwt() -> str:
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as exc:
        raise RuntimeError("Dependency cryptography belum terpasang.") from exc
    app_id = _env("GITHUB_APP_ID")
    if not app_id.isdigit():
        raise RuntimeError("GITHUB_APP_ID belum diatur atau tidak valid.")
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": now - 30, "exp": now + 8 * 60, "iss": app_id}
    encode = lambda value: base64.urlsafe_b64encode(
        json.dumps(value, separators=(",", ":")).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    unsigned = encode(header) + "." + encode(payload)
    signature = _private_key().sign(unsigned.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return unsigned + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")


def _store_path() -> Path:
    return Path(_env("GITHUB_APP_INSTALLATIONS_FILE") or "github_app_installations.json").expanduser().resolve()


def _pending_path() -> Path:
    configured = _env("GITHUB_APP_PENDING_FILE")
    if configured:
        return Path(configured).expanduser().resolve()
    return _store_path().with_name("github_app_pending.json")

def _pat_store_path() -> Path:
    return Path(_env("GITHUB_PAT_STORE_FILE") or "github_pat_connections.enc").expanduser().resolve()


def _pat_fernet():
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise RuntimeError("Dependency cryptography belum terpasang untuk penyimpanan PAT.") from exc
    key = _env("GITHUB_PAT_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError("GITHUB_PAT_ENCRYPTION_KEY belum dikonfigurasi. Buat Fernet key acak dan simpan sebagai secret hosting.")
    try:
        return Fernet(key.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("GITHUB_PAT_ENCRYPTION_KEY bukan Fernet key yang valid.") from exc


def _load_pat_store() -> dict[str, dict[str, Any]]:
    path = _pat_store_path()
    if not path.exists():
        return {}
    if path.stat().st_size > 2 * 1024 * 1024:
        raise RuntimeError("Database koneksi GitHub PAT melewati batas ukuran.")
    try:
        raw = _pat_fernet().decrypt(path.read_bytes())
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("Database PAT tidak dapat didekripsi; koneksi ditolak.") from exc
    if not isinstance(data, dict) or any(not str(k).isdigit() or not isinstance(v, dict) for k, v in data.items()):
        raise RuntimeError("Database GitHub PAT rusak; akses ditolak.")
    return data


def _save_pat_store(data: dict[str, dict[str, Any]]) -> None:
    path = _pat_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    encrypted = _pat_fernet().encrypt(json.dumps(data, separators=(",", ":")).encode("utf-8"))
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(encrypted)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            if os.path.exists(temporary):
                os.unlink(temporary)
        except OSError:
            pass


async def github_pat_info(discord_user_id: int) -> dict[str, Any] | None:
    data = await asyncio.to_thread(_load_pat_store)
    record = data.get(str(int(discord_user_id)))
    if not isinstance(record, dict):
        return None
    return {key: value for key, value in record.items() if key != "token"}


async def _get_github_pat(discord_user_id: int) -> str | None:
    uid = str(int(discord_user_id))
    cached = _PAT_CACHE.get(uid)
    if cached and cached[1] > time.monotonic() + 30:
        return cached[0]
    data = await asyncio.to_thread(_load_pat_store)
    record = data.get(uid)
    if not isinstance(record, dict) or not isinstance(record.get("token"), str):
        return None
    token = str(record["token"])
    if not token:
        return None
    _PAT_CACHE[uid] = (token, time.monotonic() + 60)
    return token


async def save_github_pat(discord_user_id: int, token: str) -> dict[str, Any]:
    """Validate a user's PAT against GitHub before encrypting it per Discord user."""
    token = str(token or "").strip()
    if not 20 <= len(token) <= 500 or any(ch.isspace() for ch in token):
        raise ValueError("PAT tidak valid. Tempel fine-grained token lengkap tanpa spasi.")
    if not token.startswith(("github_pat_", "ghp_")):
        raise ValueError("Gunakan GitHub Fine-grained PAT (disarankan) atau classic PAT yang memang kamu buat.")
    # Fail before making any outbound request if encryption-at-rest is not configured.
    _pat_fernet()
    timeout = aiohttp.ClientTimeout(total=20)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{API}/user", headers=_headers(token), allow_redirects=False) as response:
                raw = await _read_complete_response_body(response, 64 * 1024, "verifikasi PAT")
                data = _parse_github_json(raw, response, "verifikasi PAT")
                if response.status != 200 or not isinstance(data, dict) or not data.get("login") or not data.get("id"):
                    raise RuntimeError(f"GitHub menolak PAT (HTTP {response.status}). Periksa token dan masa berlakunya.")
                account = {"account_login": str(data["login"])[:100],
                           "account_id": int(data["id"]),
                           "connected_at": int(time.time()),
                           "auth_method": "fine_grained_pat" if token.startswith("github_pat_") else "classic_pat"}
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise RuntimeError("Tidak dapat menghubungi GitHub untuk memverifikasi PAT.") from exc
    uid = str(int(discord_user_id))
    async with STORE_LOCK:
        store = await asyncio.to_thread(_load_pat_store)
        store[uid] = {**account, "token": token}
        await asyncio.to_thread(_save_pat_store, store)
        _PAT_CACHE[uid] = (token, time.monotonic() + 60)
    _clear_user_token_cache(discord_user_id)
    return {key: value for key, value in account.items()}


async def disconnect_github_pat(discord_user_id: int) -> bool:
    uid = str(int(discord_user_id))
    async with STORE_LOCK:
        store = await asyncio.to_thread(_load_pat_store)
        removed = store.pop(uid, None) is not None
        if removed:
            await asyncio.to_thread(_save_pat_store, store)
        _PAT_CACHE.pop(uid, None)
    return removed


async def _verify_github_pat(discord_user_id: int) -> dict[str, Any]:
    token = await _get_github_pat(discord_user_id)
    if not token:
        return {"status": "not_connected", "connected": False}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(f"{API}/user", headers=_headers(token), allow_redirects=False) as response:
                raw = await _read_complete_response_body(response, 64 * 1024, "verifikasi koneksi PAT")
                data = _parse_github_json(raw, response, "verifikasi koneksi PAT")
                if response.status != 200 or not isinstance(data, dict):
                    return {"status": "verification_failed", "connected": False,
                            "reason": f"GitHub API HTTP {response.status}"}
        return {"status": "connected", "connected": True,
                "account_login": str(data.get("login") or ""),
                "account_id": data.get("id"), "auth_method": "pat"}
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, RuntimeError) as exc:
        return {"status": "verification_failed", "connected": False, "reason": str(exc)[:200]}


async def github_auth_method(discord_user_id: int) -> str | None:
    if await github_installation_info(discord_user_id):
        return "github_app"
    if await github_pat_info(discord_user_id):
        return "pat"
    return None


def _load_pending_store() -> dict[str, dict[str, Any]]:
    path = _pending_path()
    if not path.exists():
        return {}
    if path.stat().st_size > 512 * 1024:
        raise RuntimeError("Database sesi Connect GitHub melewati batas ukuran.")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise RuntimeError("Database sesi Connect GitHub rusak.")
    valid = {}
    for state, record in data.items():
        if (isinstance(state, str) and isinstance(record, dict)
                and str(record.get("discord_user_id", "")).isdigit()
                and isinstance(record.get("created_at"), (int, float))):
            valid[state] = record
    return valid


def _save_pending_store(data: dict[str, dict[str, Any]]) -> None:
    path = _pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        try:
            if os.path.exists(temp):
                os.unlink(temp)
        except OSError:
            pass


def _load_store() -> dict[str, Any]:
    path = _store_path()
    if not path.exists():
        return {}
    if path.stat().st_size > 2 * 1024 * 1024:
        raise RuntimeError("Database instalasi GitHub App melewati batas ukuran.")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or any(not str(k).isdigit() or not isinstance(v, dict) for k, v in data.items()):
        raise RuntimeError("Database instalasi GitHub App rusak; akses ditolak.")
    return data


def _save_store(data: dict[str, Any]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        try:
            if os.path.exists(temp):
                os.unlink(temp)
        except OSError:
            pass


async def create_github_install_url(discord_user_id: int) -> str:
    slug = _env("GITHUB_APP_SLUG")
    callback = _env("GITHUB_APP_SETUP_URL")
    if not slug or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", slug):
        raise RuntimeError("GITHUB_APP_SLUG belum dikonfigurasi.")
    if not callback.startswith("https://") or not callback.endswith("/github/callback"):
        raise RuntimeError("GITHUB_APP_SETUP_URL harus HTTPS dan berakhir /github/callback.")
    _private_key()  # Fail before redirect if App credentials are not ready.
    state = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode("ascii")
    async with PENDING_LOCK:
        now_mono = time.monotonic()
        for key, (_, created) in list(PENDING.items()):
            if now_mono - created > 600:
                PENDING.pop(key, None)
        pending_store = await asyncio.to_thread(_load_pending_store)
        now_wall = time.time()
        pending_store = {
            key: value for key, value in pending_store.items()
            if now_wall - float(value.get("created_at", 0)) <= 600
        }
        if len(pending_store) >= 500:
            raise RuntimeError("Terlalu banyak sesi Connect GitHub yang aktif.")
        pending_store[state] = {
            "discord_user_id": str(int(discord_user_id)),
            "created_at": now_wall,
        }
        await asyncio.to_thread(_save_pending_store, pending_store)
        PENDING[state] = (str(int(discord_user_id)), now_mono)
    return f"https://github.com/apps/{slug}/installations/new?state={quote(state)}"


async def github_is_connected(discord_user_id: int) -> bool:
    try:
        if str(int(discord_user_id)) in await asyncio.to_thread(_load_store):
            return True
        return await github_pat_info(discord_user_id) is not None
    except Exception:
        log.exception("Unable to read GitHub connection state.")
        return False


async def github_installation_info(discord_user_id: int) -> dict[str, Any] | None:
    data = await asyncio.to_thread(_load_store)
    value = data.get(str(int(discord_user_id)))
    return dict(value) if isinstance(value, dict) else None


def _clear_user_token_cache(discord_user_id: int) -> None:
    prefix = str(int(discord_user_id))
    for key in list(_TOKEN_CACHE):
        if key == prefix or key.startswith(prefix + ":"):
            _TOKEN_CACHE.pop(key, None)


async def disconnect_github(discord_user_id: int) -> bool:
    async with STORE_LOCK:
        data = await asyncio.to_thread(_load_store)
        removed_app = data.pop(str(int(discord_user_id)), None) is not None
        if removed_app:
            await asyncio.to_thread(_save_store, data)
        pat_store = await asyncio.to_thread(_load_pat_store)
        removed_pat = pat_store.pop(str(int(discord_user_id)), None) is not None
        if removed_pat:
            await asyncio.to_thread(_save_pat_store, pat_store)
        _PAT_CACHE.pop(str(int(discord_user_id)), None)
        _clear_user_token_cache(discord_user_id)
        return removed_app or removed_pat


async def _github_callback(request: web.Request) -> web.Response:
    state = request.query.get("state", "")
    installation_id = request.query.get("installation_id", "")
    setup_action = request.query.get("setup_action", "")
    if not state or not installation_id.isdigit() or len(installation_id) > 20 or setup_action not in {"install", "update"}:
        return web.Response(text="Callback instalasi GitHub tidak lengkap.", status=400)

    # Read (do not consume) the pending state first. A temporary GitHub API
    # outage must not destroy the user's only valid installation callback.
    async with PENDING_LOCK:
        pending_store = await asyncio.to_thread(_load_pending_store)
        persisted = pending_store.get(state)
        if persisted is not None:
            created_at = float(persisted.get("created_at", 0))
            pending_user_id = str(persisted.get("discord_user_id", ""))
            if time.time() - created_at <= 600 and pending_user_id.isdigit():
                pending = (pending_user_id, time.monotonic())
            else:
                pending_store.pop(state, None)
                await asyncio.to_thread(_save_pending_store, pending_store)
                pending = None
        else:
            pending = PENDING.get(state)
            if pending and time.monotonic() - pending[1] > 600:
                PENDING.pop(state, None)
                pending = None
    if not pending:
        return web.Response(text="Sesi Connect GitHub tidak valid atau kedaluwarsa. Buka /plugin, tekan Hubungkan GitHub, lalu selesaikan halaman GitHub.", status=400)

    user_id = pending[0]
    try:
        async with request.app["http"].get(
            f"{API}/app/installations/{int(installation_id)}",
            headers=_headers(_jwt()),
            timeout=aiohttp.ClientTimeout(total=15),
        ) as response:
            info = await response.json(content_type=None)
            if response.status != 200 or not isinstance(info, dict):
                log.error("GitHub App installation lookup failed (HTTP %s).", response.status)
                return web.Response(text="Instalasi GitHub tidak dapat diverifikasi.", status=502)
        account = info.get("account") or {}
        record = {
            "installation_id": int(installation_id),
            "account_id": int(account.get("id") or 0),
            "account_login": str(account.get("login") or "")[:100],
            "account_type": str(account.get("type") or "")[:30],
            "connected_at": int(time.time()),
        }
        if not record["account_id"] or not record["account_login"]:
            return web.Response(text="Identitas pemilik instalasi GitHub tidak valid.", status=502)
        async with STORE_LOCK:
            data = await asyncio.to_thread(_load_store)
            data[user_id] = record
            await asyncio.to_thread(_save_store, data)
        _clear_user_token_cache(int(user_id))

        # Consume the pending state only after the installation is verified
        # and durably stored. Re-delivered broker events are then harmless.
        async with PENDING_LOCK:
            pending_store = await asyncio.to_thread(_load_pending_store)
            if state in pending_store:
                pending_store.pop(state, None)
                await asyncio.to_thread(_save_pending_store, pending_store)
            PENDING.pop(state, None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, RuntimeError):
        log.exception("GitHub App installation callback failed.")
        return web.Response(text="Clouzer gagal memverifikasi instalasi GitHub. Coba ulangi dari Discord.", status=502)
    return web.Response(
        text="GitHub berhasil terhubung ke Clouzer. Kamu bisa kembali ke Discord.",
        content_type="text/plain",
    )


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Clouzer-Discord-Bot",
    }


def _github_request_id(response: Any) -> str:
    headers = getattr(response, "headers", {}) or {}
    return str(headers.get("X-GitHub-Request-Id") or headers.get("x-github-request-id") or "unavailable")[:80]


def _parse_github_json(raw: bytes, response: Any, operation: str) -> Any:
    headers = getattr(response, "headers", {}) or {}
    content_type = str(headers.get("Content-Type", "unknown"))[:100]
    try:
        # GitHub/proxies occasionally prepend a UTF-8 BOM to otherwise valid JSON.
        # utf-8-sig removes only that marker; it does not hide malformed/truncated JSON.
        decoded = raw.decode("utf-8-sig", errors="strict")
        return json.loads(decoded)
    except UnicodeDecodeError as exc:
        raise RuntimeError(
            f"GitHub mengirim body dengan encoding bukan UTF-8 untuk {operation} "
            f"(HTTP {getattr(response, 'status', 'unknown')}; content-type={content_type}; "
            f"request_id={_github_request_id(response)}; bytes={len(raw)}; byte_offset={exc.start})."
        ) from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"GitHub mengirim JSON tidak valid atau tidak lengkap untuk {operation} "
            f"(HTTP {getattr(response, 'status', 'unknown')}; content-type={content_type}; "
            f"request_id={_github_request_id(response)}; bytes={len(raw)}; "
            f"line={exc.lineno}; column={exc.colno}; char_offset={exc.pos}; reason={exc.msg[:100]})."
        ) from exc


def _require_github_shape(data: Any, expected: type, response: Any, operation: str) -> Any:
    if not isinstance(data, expected):
        actual = type(data).__name__
        raise RuntimeError(
            f"Struktur respons GitHub tidak sesuai untuk {operation} "
            f"(expected={expected.__name__}; actual={actual}; "
            f"HTTP={getattr(response, 'status', 'unknown')}; "
            f"request_id={_github_request_id(response)})."
        )
    return data


async def _read_complete_response_body(response: Any, limit: int, operation: str) -> bytes:
    """Consume a bounded HTTP response through EOF; one stream read is not completeness."""
    headers = getattr(response, "headers", {}) or {}
    declared_length = headers.get("Content-Length") or headers.get("content-length")
    content_encoding = str(headers.get("Content-Encoding") or headers.get("content-encoding") or "identity").strip().lower()
    expected_length = None
    if declared_length is not None and content_encoding in {"", "identity"}:
        try:
            expected_length = int(declared_length)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"GitHub mengirim Content-Length tidak valid untuk {operation}.") from exc
        if expected_length < 0 or expected_length > limit:
            raise RuntimeError(f"Respons GitHub {operation} melewati batas {limit} byte (content_length={expected_length}; request_id={_github_request_id(response)}).")
    stream = getattr(response, "content", None)
    iterator = getattr(stream, "iter_chunked", None)
    chunks: list[bytes] = []
    received = 0
    if callable(iterator):
        async for chunk in iterator(64 * 1024):
            if not chunk:
                continue
            received += len(chunk)
            if received > limit:
                raise RuntimeError(f"Respons GitHub {operation} melewati batas {limit} byte (request_id={_github_request_id(response)}).")
            chunks.append(bytes(chunk))
        raw = b"".join(chunks)
    else:
        reader = getattr(stream, "read", None)
        if callable(reader):
            raw = await reader(limit + 1)
        else:
            reader = getattr(response, "read", None)
            if not callable(reader):
                raise RuntimeError(f"HTTP response tidak mendukung pembacaan body untuk {operation}.")
            raw = await reader()
        if not isinstance(raw, (bytes, bytearray)):
            raise RuntimeError(f"HTTP response menghasilkan body non-biner untuk {operation}.")
        raw = bytes(raw)
        received = len(raw)
        if received > limit:
            raise RuntimeError(f"Respons GitHub {operation} melewati batas {limit} byte (request_id={_github_request_id(response)}).")
    if expected_length is not None and received != expected_length:
        raise RuntimeError(f"Respons GitHub {operation} tidak lengkap (content_length={expected_length}; received_bytes={received}; request_id={_github_request_id(response)}).")
    return raw


def _decode_github_base64_content(value: Any) -> bytes:
    """Decode GitHub Base64 while allowing transport whitespace, not invalid symbols."""
    encoded = str(value or "")
    encoded = encoded.replace("\\r\\n", "").replace("\\n", "").replace("\\r", "").replace("\\t", "")
    encoded = encoded.translate(str.maketrans("", "", " \t\r\n"))
    try:
        return base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise RuntimeError("Konten Base64 file GitHub tidak valid.") from exc


async def _mint_installation_token(
    installation_id: int, session: aiohttp.ClientSession, contents_permission: str = "read",
    extra_permissions: dict[str, str] | None = None,
) -> str:
    if contents_permission not in {"read", "write"}:
        raise ValueError("Permission Contents GitHub tidak valid.")
    requested = {"contents": contents_permission, "metadata": "read"}
    allowed_permissions = {"actions", "checks", "contents", "deployments", "issues", "pull_requests",
                           "workflows", "administration", "statuses", "metadata"}
    for key, value in (extra_permissions or {}).items():
        if key not in allowed_permissions or value not in {"read", "write"}:
            raise ValueError("Profil permission GitHub tidak valid.")
        requested[key] = value
    jwt = _jwt()
    async with session.post(
        f"{API}/app/installations/{int(installation_id)}/access_tokens",
        headers={**_headers(jwt), "Content-Type": "application/json"},
        json={"permissions": requested},
        timeout=aiohttp.ClientTimeout(total=15),
    ) as response:
        data = await response.json(content_type=None)
        granted = data.get("permissions") if isinstance(data, dict) else {}
        if response.status != 201 or not isinstance(data, dict) or not data.get("token"):
            raise RuntimeError(
                "GitHub gagal menerbitkan token. Pastikan GitHub App memiliki permission "
                + ", ".join(f"{k}: {v}" for k, v in requested.items()) + " dan instalasi sudah diperbarui."
            )
        missing = [f"{k}: {v}" for k, v in requested.items()
                   if not isinstance(granted, dict) or granted.get(k) not in ({"read", "write"} if v == "read" else {"write"})]
        if missing:
            raise RuntimeError("GitHub App belum memberikan permission instalasi: " + ", ".join(missing))
        return str(data["token"])


async def verify_github_connection(discord_user_id: int) -> dict[str, Any]:
    """Verify whichever per-user GitHub authentication method is configured."""
    info = await github_installation_info(discord_user_id)
    if not info:
        return await _verify_github_pat(discord_user_id)
    try:
        async with aiohttp.ClientSession() as session:
            # Verify the complete capability profile exposed by the GitHub workspace,
            # not merely Contents:read. Otherwise Discord can show "Connected" while
            # Actions dispatch, workflow edits, PRs, or issue writes fail at runtime.
            token = await _installation_token_with_permissions(
                discord_user_id,
                session,
                {
                    "contents": "write",
                    "actions": "write",
                    "workflows": "write",
                    "issues": "write",
                    "pull_requests": "write",
                    "checks": "read",
                    "statuses": "read",
                    "administration": "read",
                },
            )
            async with session.get(
                f"{API}/installation/repositories?per_page=1&page=1",
                headers=_headers(token),
                timeout=aiohttp.ClientTimeout(total=15),
                allow_redirects=False,
            ) as response:
                raw = await _read_complete_response_body(response, 64 * 1024, "verify_github_connection")
                if len(raw) > 64 * 1024:
                    raise RuntimeError("Respons verifikasi GitHub melewati batas ukuran.")
                if response.status != 200:
                    _clear_user_token_cache(discord_user_id)
                    return {
                        "status": "verification_failed",
                        "connected": False,
                        "reason": f"GitHub API HTTP {response.status}",
                        "request_id": _github_request_id(response),
                    }
                data = _parse_github_json(raw, response, "verifikasi koneksi")
                _require_github_shape(data, dict, response, "verifikasi koneksi")
                repositories = data.get("repositories")
                if not isinstance(repositories, list):
                    raise RuntimeError(
                        "Struktur verifikasi GitHub tidak sesuai "
                        f"(request_id={_github_request_id(response)})."
                    )
        return {
            "status": "connected",
            "connected": True,
            "account_login": str(info.get("account_login") or ""),
            "repository_count": data.get("total_count") if isinstance(data.get("total_count"), int) else None,
        }
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, RuntimeError) as exc:
        return {
            "status": "verification_failed",
            "connected": False,
            "reason": str(exc)[:240],
        }


async def _installation_token(
    discord_user_id: int, session: aiohttp.ClientSession, contents_permission: str = "read"
) -> str:
    user_key = str(int(discord_user_id))
    cache_key = user_key + ":" + contents_permission
    cached = _TOKEN_CACHE.get(cache_key)
    if cached and cached[1] > time.monotonic() + 60:
        return cached[0]
    info = await github_installation_info(discord_user_id)
    if not info:
        pat = await _get_github_pat(discord_user_id)
        if pat:
            return pat
        raise RuntimeError("GitHub belum terhubung untuk akun Discord ini.")
    token = await _mint_installation_token(
        int(info["installation_id"]), session, contents_permission=contents_permission
    )
    _TOKEN_CACHE[cache_key] = (token, time.monotonic() + 50 * 60)
    return token



async def _installation_token_with_permissions(
    discord_user_id: int, session: aiohttp.ClientSession, permissions: dict[str, str]
) -> str:
    profile = {"contents": "read", "metadata": "read", **permissions}
    key = str(int(discord_user_id)) + ":profile:" + json.dumps(profile, sort_keys=True, separators=(",", ":"))
    cached = _TOKEN_CACHE.get(key)
    if cached and cached[1] > time.monotonic() + 60:
        return cached[0]
    info = await github_installation_info(discord_user_id)
    if not info:
        pat = await _get_github_pat(discord_user_id)
        if pat:
            return pat
        raise RuntimeError("GitHub belum terhubung untuk akun Discord ini.")
    token = await _mint_installation_token(
        int(info["installation_id"]), session,
        contents_permission=profile.pop("contents"),
        extra_permissions=profile,
    )
    _TOKEN_CACHE[key] = (token, time.monotonic() + 50 * 60)
    return token


class GitHubApprovalView(discord.ui.View):
    """One-shot, Discord-user-bound confirmation for a specific read operation."""

    def __init__(self, owner_id: int):
        super().__init__(timeout=90)
        self.owner_id = int(owner_id)
        self.approved = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if int(interaction.user.id) != self.owner_id:
            await interaction.response.send_message("Persetujuan ini bukan milik akun Discord kamu.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Izinkan sekali", style=discord.ButtonStyle.success)
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.approved = True
        self.stop()
        await interaction.response.edit_message(content="Izin diberikan untuk tindakan ini saja.", embed=None, view=None)

    @discord.ui.button(label="Tolak", style=discord.ButtonStyle.danger)
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.approved = False
        self.stop()
        await interaction.response.edit_message(content="Permintaan akses ditolak.", embed=None, view=None)


async def request_github_approval(
    user: discord.abc.User,
    tool_name: str,
    arguments: dict[str, Any],
    fallback_channel: Any = None,
) -> bool:
    """Ask the owning user in DM, with a visible channel fallback if DMs are closed."""
    view = GitHubApprovalView(int(user.id))
    preview = dict(arguments)
    if isinstance(preview.get("content"), str):
        body = preview["content"]
        preview["content"] = (
            body[:700] + ("…" if len(body) > 700 else "")
            + f" [total={len(body)} chars; sha256={hashlib.sha256(body.encode('utf-8')).hexdigest()}]"
        )
    safe_args = json.dumps(preview, ensure_ascii=False, indent=2)
    if len(safe_args) > 1400:
        safe_args = safe_args[:1390] + "…"
    embed = discord.Embed(
        title="Clouzer meminta izin GitHub",
        description=(
            f"**Aksi:** `{tool_name}`\n"
            f"**Argumen:**\n```json\n{safe_args}\n```\n"
            "Izin ini hanya berlaku untuk tindakan dan argumen yang ditampilkan. Permintaan kedaluwarsa dalam 90 detik; perubahan tidak berjalan tanpa persetujuan."
        ),
        color=discord.Color.orange(),
    )
    try:
        message = await user.send(embed=embed, view=view)
    except (discord.Forbidden, discord.HTTPException):
        # DM delivery can be disabled by Discord privacy settings. Do not silently
        # fail: show a minimal, non-sensitive approval prompt in the invoking
        # channel. The view still accepts clicks only from the owning Discord ID.
        if fallback_channel is None:
            log.warning("GitHub approval prompt could not be delivered to user %s: DMs unavailable and no fallback channel.", user.id)
            return False
        try:
            message = await fallback_channel.send(
                content=f"<@{int(user.id)}> Clouzer membutuhkan persetujuan GitHub untuk aksi `{tool_name}`. Detail dikirim lewat DM jika tersedia; tekan tombol di bawah untuk menyetujui atau menolak.",
                view=view,
                allowed_mentions=discord.AllowedMentions(users=[user]),
            )
        except (discord.Forbidden, discord.HTTPException):
            log.warning("GitHub approval prompt could not be delivered to user %s via DM or channel.", user.id)
            return False
    timed_out = await view.wait()
    if timed_out:
        try:
            await message.edit(content="Permintaan izin kedaluwarsa. Tidak ada akses GitHub yang dilakukan.", embed=None, view=None)
        except discord.HTTPException:
            pass
    return bool(view.approved)


def _base_github_tools() -> list[dict[str, Any]]:
    def text_arg(description: str, maximum: int = 500) -> dict[str, Any]:
        return {"type": "string", "minLength": 1, "maxLength": maximum, "description": description}
    return [
        {"type": "function", "name": "github_get_user_login",
         "description": "Return the GitHub account login bound to this Discord user's active GitHub connection (GitHub App or PAT).",
         "parameters": {"type": "object", "properties": {}, "required": []}},
        {"type": "function", "name": "github_list_repositories",
         "description": "List repositories available to the connected GitHub account (GitHub App installation or PAT).",
         "parameters": {"type": "object", "properties": {
             "page": {"type": "integer", "minimum": 1},
             "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
             "page_offset": {"type": "integer", "minimum": 0},
             "owner": text_arg("Filter repository by owner login.", 100)
         }, "required": []}},
        {"type": "function", "name": "github_get_repository",
         "description": "Baca metadata repository yang diizinkan.",
         "parameters": {"type": "object", "properties": {"repository": text_arg("Format owner/repository.", 201)}, "required": ["repository"]}},
        {"type": "function", "name": "github_list_branches",
         "description": "List branch pada repository yang diizinkan.",
         "parameters": {"type": "object", "properties": {"repository": text_arg("Format owner/repository.", 201)}, "required": ["repository"]}},
        {"type": "function", "name": "github_read_file",
         "description": "Baca isi file GitHub. Orkestrator Clouzer akan mengambil semua potongan secara otomatis, mengikuti next_offset secara internal, lalu memverifikasi offset, blob SHA, total karakter, dan complete=true sebelum hasil dianggap lengkap. Jangan mengarang status selesai dari metadata. Mengembalikan blob SHA untuk update yang aman.",
         "parameters": {"type": "object", "properties": {"repository": text_arg("Format owner/repository.", 201), "path": text_arg("Path file.", 500), "ref": text_arg("Branch, tag, atau commit.", 100), "offset": {"type": "integer", "minimum": 0, "maximum": 20971520}, "max_chars": {"type": "integer", "minimum": 1000, "maximum": 300000}}, "required": ["repository", "path"]}},
        {"type": "function", "name": "github_read_file_segment",
         "description": "Baca satu rentang file GitHub berdasarkan offset untuk file yang terlalu besar untuk dimasukkan utuh ke konteks. Ini hanya satu segmen, bukan bukti seluruh file sudah terbaca. Gunakan offset dan next_offset berurutan; jangan klaim complete untuk seluruh file.",
         "parameters": {"type": "object", "properties": {"repository": text_arg("Format owner/repository.", 201), "path": text_arg("Path file.", 500), "ref": text_arg("Branch, tag, atau commit.", 100), "offset": {"type": "integer", "minimum": 0, "maximum": 20971520}, "max_chars": {"type": "integer", "minimum": 1000, "maximum": 25000}}, "required": ["repository", "path", "offset"]}},
        {"type": "function", "name": "github_create_branch",
         "description": "Buat branch kerja dari base_branch. Jangan menulis langsung ke branch produksi.",
         "parameters": {"type": "object", "properties": {"repository": text_arg("Format owner/repository.", 201), "branch": text_arg("Nama branch baru.", 200), "base_branch": text_arg("Branch sumber.", 100)}, "required": ["repository", "branch", "base_branch"]}},
        {"type": "function", "name": "github_create_file",
         "description": "Buat file baru pada branch kerja yang sudah ada. Perlu persetujuan sebelum commit.",
         "parameters": {"type": "object", "properties": {"repository": text_arg("Format owner/repository.", 201), "path": text_arg("Path file baru.", 500), "content": text_arg("Isi lengkap UTF-8.", 262144), "message": text_arg("Pesan commit.", 200), "branch": text_arg("Branch kerja target.", 200)}, "required": ["repository", "path", "content", "message", "branch"]}},
        {"type": "function", "name": "github_update_file",
         "description": "Perbarui file pada branch kerja memakai blob SHA terbaru dari github_read_file. Perlu persetujuan sebelum commit.",
         "parameters": {"type": "object", "properties": {"repository": text_arg("Format owner/repository.", 201), "path": text_arg("Path file.", 500), "content": text_arg("Isi lengkap UTF-8.", 262144), "message": text_arg("Pesan commit.", 200), "branch": text_arg("Branch kerja target.", 200), "sha": {"type": "string", "minLength": 40, "maxLength": 40, "description": "Blob SHA terbaru."}}, "required": ["repository", "path", "content", "message", "branch", "sha"]}},
    ]


def github_tools() -> list[dict[str, Any]]:
    from clouzer_github_extended import extended_github_tools
    return _base_github_tools() + extended_github_tools()

# These operations query the GitHub App installation itself rather than a
# repository/account endpoint. They cannot be executed with a user PAT.
_GITHUB_APP_ONLY_TOOLS = {
    "github_list_repositories_by_installation",
    "github_search_installed_repositories_v2",
    "github_search_installed_repositories_streaming",
}


async def github_tools_for_user(discord_user_id: int) -> list[dict[str, Any]]:
    """Return one shared GitHub tool catalog, excluding only App-installation operations for PAT."""
    if await github_installation_info(discord_user_id):
        return github_tools()
    if await github_pat_info(discord_user_id):
        return [
            tool for tool in github_tools()
            if tool.get("name") not in _GITHUB_APP_ONLY_TOOLS
        ]
    return []


async def execute_github_tool(
    discord_user_id: int, tool_name: str, arguments: dict[str, Any], session: aiohttp.ClientSession
) -> dict[str, Any]:
    from clouzer_github_extended import is_extended_github_tool, execute_extended_github_tool
    cache_continuation = False
    if isinstance(arguments, dict):
        arguments = dict(arguments)
        cache_continuation = arguments.pop("_cache_continuation", False)
        if not isinstance(cache_continuation, bool):
            raise ValueError("Penanda cache continuation GitHub tidak valid.")
    if tool_name == "github_read_file_segment":
        if not isinstance(arguments, dict):
            raise ValueError("Argumen segmen GitHub harus berupa objek.")
        segment_args = dict(arguments)
        max_chars = segment_args.get("max_chars", 25000)
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 1000 <= max_chars <= 25000:
            raise ValueError("Ukuran segmen GitHub harus 1.000–25.000 karakter.")
        result = await execute_github_tool(
            discord_user_id, "github_read_file", segment_args, session
        )
        if not isinstance(result, dict):
            raise RuntimeError("GitHub tidak mengembalikan segmen file yang valid.")
        result["segment_only"] = True
        return result
    if tool_name == "github_get_user_login":
        info = await github_installation_info(discord_user_id)
        if info and info.get("account_login"):
            return {"login": str(info["account_login"]), "account_type": info.get("account_type"),
                    "account_id": info.get("account_id"), "auth_method": "github_app"}
        pat_info = await github_pat_info(discord_user_id)
        if not pat_info or not pat_info.get("account_login"):
            raise RuntimeError("GitHub belum terhubung untuk akun Discord ini.")
        return {"login": str(pat_info["account_login"]), "account_id": pat_info.get("account_id"),
                "auth_method": "pat"}
    if is_extended_github_tool(tool_name):
        if tool_name == "github_search_installed_repositories_streaming":
            if not isinstance(arguments, dict):
                raise ValueError("Argumen pencarian repository streaming harus berupa objek.")
            base_args = dict(arguments)
            requested_limit = base_args.get("limit", 10)
            # Keep model-visible pagination bounded: automatically follow one exact
            # cursor when the caller asks for a small page, avoiding another model
            # round-trip for the common two-page search without unbounded API work.
            max_auto_pages = 2 if (
                isinstance(requested_limit, int)
                and not isinstance(requested_limit, bool)
                and 1 <= requested_limit <= 10
            ) else 1
            repositories = []
            seen_repositories = set()
            seen_tokens = set()
            scanned = 0
            next_token = base_args.get("next_token")
            first_page = None
            pages_fetched = 0
            for _ in range(max_auto_pages):
                page_args = dict(base_args)
                if next_token is None:
                    page_args.pop("next_token", None)
                else:
                    page_args["next_token"] = next_token
                page_result = await execute_extended_github_tool(
                    discord_user_id, tool_name, page_args, session
                )
                if not isinstance(page_result, dict) or not isinstance(page_result.get("repositories"), list):
                    raise RuntimeError("Hasil pencarian repository streaming tidak valid.")
                if first_page is None:
                    first_page = page_result
                pages_fetched += 1
                page_scanned = page_result.get("scanned", 0)
                if isinstance(page_scanned, int) and not isinstance(page_scanned, bool):
                    scanned += max(0, page_scanned)
                for item in page_result["repositories"]:
                    if not isinstance(item, dict):
                        continue
                    identity = str(item.get("full_name") or "").casefold()
                    if not identity or identity in seen_repositories:
                        continue
                    seen_repositories.add(identity)
                    repositories.append(item)
                returned_token = page_result.get("next_token")
                if returned_token is None:
                    next_token = None
                    break
                if not isinstance(returned_token, str) or not returned_token or len(returned_token) > 64:
                    raise RuntimeError("Cursor repository streaming dari GitHub tidak valid.")
                if returned_token in seen_tokens or returned_token == next_token:
                    raise RuntimeError("Cursor repository streaming berulang; pagination dihentikan.")
                seen_tokens.add(returned_token)
                next_token = returned_token
            result = dict(first_page or {})
            result.update({
                "repositories": repositories,
                "count": len(repositories),
                "scanned": scanned,
                "next_token": next_token,
                "has_more": next_token is not None,
                "pages_fetched": pages_fetched,
                "continuation_mode": "deterministic_orchestrator",
            })
            return result
        return await execute_extended_github_tool(discord_user_id, tool_name, arguments, session)
    read_args = {
        "github_list_repositories": {"page","page_size","page_offset","owner"}, "github_get_repository": {"repository"},
        "github_list_branches": {"repository"}, "github_read_file": {"repository", "path", "ref", "offset", "max_chars"},
        "github_read_file_segment": {"repository", "path", "ref", "offset", "max_chars"},
    }
    write_args = {
        "github_create_branch": {"repository", "branch", "base_branch"},
        "github_create_file": {"repository", "path", "content", "message", "branch"},
        "github_update_file": {"repository", "path", "content", "message", "branch", "sha"},
    }
    allowed = {**read_args, **write_args}
    if tool_name not in allowed:
        raise ValueError("Tool GitHub tidak dikenal.")
    if not isinstance(arguments, dict) or set(arguments) - allowed[tool_name]:
        raise ValueError("Argumen GitHub memuat field yang tidak diizinkan.")
    is_write = tool_name in write_args
    target_path = arguments.get("path") if isinstance(arguments, dict) else None
    normalized_target_path = target_path.strip("/") if isinstance(target_path, str) else ""
    if is_write and normalized_target_path.startswith(".github/workflows/"):
        token = await _installation_token_with_permissions(
            discord_user_id, session, {"contents": "write", "workflows": "write"}
        )
    else:
        token = await _installation_token(discord_user_id, session, "write" if is_write else "read")
    headers = _headers(token)
    timeout = aiohttp.ClientTimeout(total=25)

    def repo_base(value: Any) -> str:
        if not isinstance(value, str) or not _REPO_NAME.fullmatch(value) or ".." in value or value.startswith("."):
            raise ValueError("Nama repository tidak valid.")
        owner, repo = value.split("/", 1)
        return f"{API}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"

    def clean_path(value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("Path file harus berupa teks.")
        path = value.strip("/")
        if not path or len(path) > 500 or any(part in {"", ".", ".."} for part in path.split("/")):
            raise ValueError("Path file tidak valid.")
        if any(ord(ch) < 32 for ch in path):
            raise ValueError("Path file memuat karakter kontrol.")
        return path

    def clean_branch(value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("Nama branch harus berupa teks.")
        branch = value.strip()
        forbidden = " ~^:?*[\\\\"
        if (not branch or len(branch) > 200 or branch.startswith(("-", "/")) or branch.endswith(("/", "."))
                or "//" in branch or ".." in branch or "@{" in branch
                or any(ch in branch for ch in forbidden) or any(ord(ch) < 32 for ch in branch)):
            raise ValueError("Nama branch tidak valid.")
        return branch

    # Listing installation repositories is account-scoped and does not take a repository.
    # Validate owner/repository only for operations that address one specific repository.
    base = None if tool_name == "github_list_repositories" else repo_base(arguments.get("repository"))
    method, url, payload = "GET", "", None
    if tool_name == "github_list_repositories":
        page_size = arguments.get("page_size", 100)
        page_offset = arguments.get("page_offset")
        if isinstance(page_size, bool) or not isinstance(page_size, int) or not 1 <= page_size <= 100:
            raise ValueError("page_size harus integer 1–100.")
        if page_offset is not None:
            if isinstance(page_offset, bool) or not isinstance(page_offset, int) or page_offset < 0:
                raise ValueError("page_offset harus integer non-negatif.")
            page = page_offset // page_size + 1
            trim = page_offset % page_size
        else:
            page = arguments.get("page", 1)
            trim = 0
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("Nomor halaman repository harus integer positif.")
        if await github_installation_info(discord_user_id):
            url = f"{API}/installation/repositories?per_page={page_size}&page={page}"
        else:
            url = f"{API}/user/repos?per_page={page_size}&page={page}&sort=updated&affiliation=owner,collaborator,organization_member"
    elif tool_name == "github_get_repository":
        url = base
    elif tool_name == "github_list_branches":
        url = base + "/branches?per_page=100"
    elif tool_name == "github_read_file":
        path = clean_path(arguments.get("path"))
        ref = arguments.get("ref", "")
        if not isinstance(ref, str) or len(ref) > 100 or any(ord(ch) < 32 for ch in ref):
            raise ValueError("Ref Git tidak valid.")
        offset = arguments.get("offset", 0)
        max_chars = arguments.get("max_chars", 12000)
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("Offset pembacaan file tidak valid.")
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 1000 <= max_chars <= 300000:
            raise ValueError("Ukuran potongan file harus 1.000–300.000 karakter.")
        cache_key = (
            str(int(discord_user_id)), str(arguments["repository"]).casefold(),
            path, ref.strip(),
        )
        # Revalidate the current GitHub blob SHA on every chunk request before
        # serving cached bytes; branch names can move between separate reads.
        cached = _github_file_cache_get(cache_key)
        url = base + "/contents/" + quote(path, safe="/")
        if ref.strip():
            url += "?ref=" + quote(ref.strip(), safe="")
        # The first chunk fetches and caches a fresh immutable blob snapshot.
        # Subsequent chunks in that same verified read use the snapshot directly;
        # read_complete_github_file checks that SHA and total size stay identical.
        if cache_continuation and cached is not None:
            cached_decoded, cached_sha, cached_size = cached
            if offset > len(cached_decoded):
                raise ValueError("Offset pembacaan file melampaui ukuran file.")
            end_offset = min(len(cached_decoded), offset + max_chars)
            return {
                "repository": arguments["repository"], "path": path,
                "content": cached_decoded[offset:end_offset], "sha": cached_sha,
                "size_bytes": cached_size, "total_chars": len(cached_decoded),
                "offset": offset,
                "next_offset": end_offset if end_offset < len(cached_decoded) else None,
                "complete": end_offset >= len(cached_decoded),
                "truncated": end_offset < len(cached_decoded),
                "cache_hit": True, "cache_snapshot": True,
            }
    elif tool_name == "github_create_branch":
        branch = clean_branch(arguments.get("branch"))
        base_branch = clean_branch(arguments.get("base_branch"))
        if branch == base_branch:
            raise ValueError("Branch kerja harus berbeda dari base branch.")
        async with session.get(base + "/branches/" + quote(base_branch, safe=""), headers=headers,
                               timeout=timeout, allow_redirects=False) as response:
            raw = await _read_complete_response_body(response, MAX_RESPONSE_BYTES, tool_name)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise RuntimeError("Respons GitHub melewati batas ukuran.")
            if response.status != 200:
                raise RuntimeError(f"GitHub gagal membaca base branch (HTTP {response.status}).")
            base_data = json.loads(raw.decode("utf-8"))
        commit_sha = ((base_data.get("commit") or {}).get("sha")) if isinstance(base_data, dict) else None
        if not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
            raise RuntimeError("GitHub tidak mengembalikan SHA base branch yang valid.")
        method, url = "POST", base + "/git/refs"
        payload = {"ref": "refs/heads/" + branch, "sha": commit_sha}
    else:
        path = clean_path(arguments.get("path"))
        branch = clean_branch(arguments.get("branch"))
        if tool_name == "github_create_branch" and branch == clean_branch(arguments.get("base_branch")):
            raise ValueError("Branch kerja harus berbeda dari base branch.")
        async with session.get(base, headers=headers, timeout=timeout, allow_redirects=False) as repo_response:
            repo_raw = await _read_complete_response_body(repo_response, MAX_RESPONSE_BYTES, "github_get_repository")
            if repo_response.status != 200:
                raise RuntimeError(f"GitHub gagal memeriksa default branch (HTTP {repo_response.status}).")
            repo_info = json.loads(repo_raw.decode("utf-8"))
        default_branch = repo_info.get("default_branch") if isinstance(repo_info, dict) else None
        if not isinstance(default_branch, str) or branch == default_branch:
            raise ValueError("Clouzer hanya boleh menulis ke branch kerja, bukan default branch repository.")
        content, message = arguments.get("content"), arguments.get("message")
        if not isinstance(content, str) or not content or len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise ValueError("Isi file wajib berupa teks UTF-8 maksimal 20 MB.")
        if not isinstance(message, str) or not message.strip() or len(message) > 200 or any(ord(ch) < 32 for ch in message):
            raise ValueError("Pesan commit wajib diisi dan maksimal 200 karakter.")
        payload = {"message": message.strip(), "content": base64.b64encode(content.encode("utf-8")).decode("ascii"), "branch": branch}
        if tool_name == "github_update_file":
            sha = arguments.get("sha")
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
                raise ValueError("Update file wajib memakai blob SHA terbaru.")
            payload["sha"] = sha
        method, url = "PUT", base + "/contents/" + quote(path, safe="/")

    request_method = getattr(session, method.lower())
    async with request_method(url, headers={**headers, **({"Content-Type": "application/json"} if payload is not None else {})},
                              json=payload, timeout=timeout, allow_redirects=False) as response:
        response_limit = (MAX_FILE_BYTES * 2) if tool_name == "github_read_file" else MAX_RESPONSE_BYTES
        raw = await _read_complete_response_body(response, response_limit, tool_name)
        if len(raw) > response_limit:
            raise RuntimeError("Respons GitHub melewati batas ukuran yang didukung API.")
        expected = {200} if method == "GET" or tool_name == "github_update_file" else {201}
        if response.status not in expected:
            try:
                err = json.loads(raw.decode("utf-8"))
                detail = str(err.get("message") or "")[:160]
            except Exception:
                detail = ""
            if response.status == 409:
                raise RuntimeError("Konflik GitHub. Baca ulang branch/file sebelum mencoba lagi.")
            if response.status == 422:
                raise RuntimeError("GitHub menolak perubahan. Periksa branch/file atau SHA yang digunakan.")
            raise RuntimeError(
                f"GitHub API gagal untuk {tool_name} (HTTP {response.status}; "
                f"content-type={str(response.headers.get('Content-Type', 'unknown'))[:100]}; "
                f"request_id={_github_request_id(response)})"
                + (f": {detail}" if detail else "")
            )
        data = _parse_github_json(raw, response, tool_name)

    if tool_name == "github_list_repositories":
        if await github_installation_info(discord_user_id):
            _require_github_shape(data, dict, response, tool_name)
            repositories = data.get("repositories")
            total_count = data.get("total_count")
        else:
            _require_github_shape(data, list, response, tool_name)
            repositories = data
            total_count = None
        if not isinstance(repositories, list):
            raise RuntimeError(
                "Struktur daftar repository GitHub tidak sesuai "
                f"(field=repositories; request_id={_github_request_id(response)})."
            )
        owner_filter = arguments.get("owner")
        if owner_filter:
            repositories = [item for item in repositories
                            if isinstance(item, dict)
                            and str((item.get("owner") or {}).get("login", "")).casefold()
                            == str(owner_filter).casefold()]
        data = {"repositories": repositories, "total_count": total_count}
    elif tool_name == "github_list_branches":
        _require_github_shape(data, list, response, tool_name)
    elif tool_name in {"github_get_repository", "github_read_file", "github_create_branch",
                       "github_create_file", "github_update_file"}:
        try:
            _require_github_shape(data, dict, response, tool_name)
        except RuntimeError as exc:
            if tool_name == "github_read_file":
                raise RuntimeError(
                    f"{exc} repository={arguments.get('repository')!s}; "
                    f"path={path!s}; ref={arguments.get('ref') or '(default)'}."
                ) from exc
            raise

    if tool_name in {"github_create_file", "github_update_file"}:
        commit_data = data.get("commit")
        content_data = data.get("content")
        if not isinstance(commit_data, dict) or not isinstance(commit_data.get("sha"), str):
            raise RuntimeError(
                f"Respons commit GitHub tidak lengkap untuk {tool_name} "
                f"(request_id={_github_request_id(response)})."
            )
        if not isinstance(content_data, dict) or not isinstance(content_data.get("sha"), str):
            raise RuntimeError(
                f"Respons file GitHub tidak lengkap untuk {tool_name} "
                f"(request_id={_github_request_id(response)})."
            )

    if tool_name == "github_read_file":
        if not isinstance(data, dict) or data.get("type") != "file":
            raise RuntimeError("Path tidak menunjuk ke file biasa.")
        if cached is not None and data.get("sha") == cached[1]:
            cached_decoded, cached_sha, cached_size = cached
            if offset > len(cached_decoded):
                raise ValueError("Offset pembacaan file melampaui ukuran file.")
            end_offset = min(len(cached_decoded), offset + max_chars)
            return {
                "repository": arguments["repository"], "path": path,
                "content": cached_decoded[offset:end_offset], "sha": cached_sha,
                "size_bytes": cached_size, "total_chars": len(cached_decoded),
                "offset": offset,
                "next_offset": end_offset if end_offset < len(cached_decoded) else None,
                "complete": end_offset >= len(cached_decoded),
                "truncated": end_offset < len(cached_decoded),
                "cache_hit": True,
            }
        blob_data = data
        if data.get("encoding") != "base64" or not data.get("content"):
            blob_sha = data.get("sha")
            if not isinstance(blob_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", blob_sha):
                raise RuntimeError("GitHub tidak memberikan blob SHA untuk membaca file besar.")
            async with session.get(base + "/git/blobs/" + blob_sha, headers=headers,
                                   timeout=aiohttp.ClientTimeout(total=60), allow_redirects=False) as blob_response:
                blob_raw = await _read_complete_response_body(blob_response, MAX_FILE_BYTES * 2, "github_read_file_blob")
                if len(blob_raw) > MAX_FILE_BYTES * 2:
                    raise RuntimeError("Blob GitHub terlalu besar untuk diproses dalam satu sesi.")
                if blob_response.status != 200:
                    raise RuntimeError(f"GitHub gagal mengambil blob file (HTTP {blob_response.status}).")
                blob_data = _parse_github_json(blob_raw, blob_response, "github_read_file_blob")
        if blob_data.get("encoding") != "base64":
            raise RuntimeError("Encoding blob GitHub tidak didukung untuk file teks.")
        content = _decode_github_base64_content(blob_data.get("content"))
        if len(content) > MAX_FILE_BYTES:
            raise RuntimeError("File melampaui kapasitas pembacaan 20 MB.")
        try:
            decoded = content.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise RuntimeError("File GitHub bukan teks UTF-8 yang valid; konten tidak akan diganti karakter pengganti.") from exc
        expected_blob_sha = data.get("sha")
        if not isinstance(expected_blob_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", expected_blob_sha):
            raise RuntimeError("GitHub tidak memberikan blob SHA kanonis untuk file.")
        blob_response_sha = blob_data.get("sha")
        if blob_response_sha is not None and str(blob_response_sha).casefold() != expected_blob_sha.casefold():
            raise RuntimeError("SHA pada respons Git Blob API berbeda dari Contents API.")
        git_blob_header = b"blob " + str(len(content)).encode("ascii") + b"\0"
        computed_blob_sha = hashlib.sha1(git_blob_header + content, usedforsecurity=False).hexdigest()
        if computed_blob_sha.casefold() != expected_blob_sha.casefold():
            raise RuntimeError("Git blob SHA-1 hasil hitung ulang tidak cocok dengan SHA kanonis GitHub.")
        if offset > len(decoded):
            raise ValueError("Offset pembacaan file melampaui ukuran file.")
        _github_file_cache_set(cache_key, decoded, str(data.get("sha") or ""), len(content))
        end_offset = min(len(decoded), offset + max_chars)
        return {"repository": arguments["repository"], "path": path,
                "content": decoded[offset:end_offset], "sha": data.get("sha"),
                "size_bytes": len(content), "total_chars": len(decoded),
                "offset": offset, "next_offset": end_offset if end_offset < len(decoded) else None,
                "complete": end_offset >= len(decoded), "truncated": end_offset < len(decoded),
                "cache_hit": False}
    if tool_name == "github_list_repositories":
        items = data.get("repositories", []) if isinstance(data, dict) else []
        items = items[trim:]
        owner_filter = str(arguments.get("owner") or "").casefold()
        if owner_filter:
            items = [item for item in items if str((item.get("owner") or {}).get("login") or "").casefold() == owner_filter]
        return {"repositories": [{"full_name": item.get("full_name"), "private": item.get("private"),
                                  "default_branch": item.get("default_branch"), "description": item.get("description"),
                                  "owner": (item.get("owner") or {}).get("login")} for item in items[:page_size] if isinstance(item, dict)],
                "page": page, "page_size": page_size, "total_count": data.get("total_count") if isinstance(data, dict) else None,
                "has_more": len(items) >= page_size}
    if tool_name == "github_list_branches":
        return {"branches": [{"name": x.get("name"), "protected": x.get("protected")}
                             for x in data[:100] if isinstance(x, dict)]}
    if tool_name == "github_get_repository":
        return {k: data.get(k) for k in ("full_name", "description", "private", "default_branch",
                                          "html_url", "language", "updated_at") if k in data}
    if tool_name == "github_create_branch":
        return {"branch": arguments["branch"], "base_branch": arguments["base_branch"],
                "ref": data.get("ref") if isinstance(data, dict) else None}
    commit = data.get("commit") if isinstance(data, dict) else {}
    file_info = data.get("content") if isinstance(data, dict) else {}
    return {"repository": arguments["repository"], "path": arguments["path"], "branch": arguments["branch"],
            "commit_sha": (commit or {}).get("sha"), "content_sha": (file_info or {}).get("sha"),
            "html_url": (file_info or {}).get("html_url"),
            "operation": "updated" if tool_name == "github_update_file" else "created"}


def register_github_app_routes(app: web.Application) -> bool:
    # Route registration is local and must happen before Cloudflare Tunnel startup.
    # create_github_install_url separately requires the verified stable public URL.
    if not (_env("GITHUB_APP_ID") and _env("GITHUB_APP_SLUG")):
        return False
    app.router.add_get("/github/callback", _github_callback)
    return True
