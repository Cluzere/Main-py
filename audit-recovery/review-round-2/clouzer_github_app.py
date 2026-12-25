"""GitHub App installation integration for Clouzer.

Uses one Clouzer-owned GitHub App. Installation IDs are mapped to Discord user IDs;
short-lived installation tokens are minted on demand and never persisted.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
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
_REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
MAX_FILE_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _private_key():
    try:
        from cryptography.hazmat.primitives import serialization
    except ImportError as exc:
        raise RuntimeError("Dependency cryptography belum terpasang.") from exc
    raw = _env("GITHUB_APP_PRIVATE_KEY")
    if not raw:
        raw_b64 = _env("GITHUB_APP_PRIVATE_KEY_BASE64")
        if raw_b64:
            try:
                raw = base64.b64decode(raw_b64, validate=True).decode("utf-8")
            except Exception as exc:
                raise RuntimeError("GITHUB_APP_PRIVATE_KEY_BASE64 tidak valid.") from exc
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
        now = time.monotonic()
        for key, (_, created) in list(PENDING.items()):
            if now - created > 600:
                PENDING.pop(key, None)
        if len(PENDING) >= 500:
            raise RuntimeError("Terlalu banyak sesi Connect GitHub yang aktif.")
        PENDING[state] = (str(int(discord_user_id)), now)
    return f"https://github.com/apps/{slug}/installations/new?state={quote(state)}"


async def github_is_connected(discord_user_id: int) -> bool:
    try:
        return str(int(discord_user_id)) in _load_store()
    except Exception:
        log.exception("Unable to read GitHub App installation state.")
        return False


async def github_installation_info(discord_user_id: int) -> dict[str, Any] | None:
    data = await asyncio.to_thread(_load_store)
    value = data.get(str(int(discord_user_id)))
    return dict(value) if isinstance(value, dict) else None


async def disconnect_github(discord_user_id: int) -> bool:
    async with STORE_LOCK:
        data = await asyncio.to_thread(_load_store)
        removed = data.pop(str(int(discord_user_id)), None) is not None
        await asyncio.to_thread(_save_store, data)
        _TOKEN_CACHE.pop(str(int(discord_user_id)), None)
        return removed


async def _github_callback(request: web.Request) -> web.Response:
    state = request.query.get("state", "")
    installation_id = request.query.get("installation_id", "")
    setup_action = request.query.get("setup_action", "")
    if not state or not installation_id.isdigit() or len(installation_id) > 20 or setup_action not in {"install", "update"}:
        return web.Response(text="Callback instalasi GitHub tidak lengkap.", status=400)
    async with PENDING_LOCK:
        pending = PENDING.pop(state, None)
    if not pending or time.monotonic() - pending[1] > 600:
        return web.Response(text="Sesi Connect GitHub tidak valid atau kedaluwarsa. Ulangi dari Discord.", status=400)
    user_id = pending[0]
    try:
        # The App-authenticated installation lookup below verifies the installation.
        # Do not mint an unused installation token during the browser callback.
        async with request.app["http"].get(
            f"{API}/app/installations/{int(installation_id)}",
            headers=_headers(_jwt()),
            timeout=aiohttp.ClientTimeout(total=15),
        ) as response:
            info = await response.json(content_type=None)
            if response.status != 200 or not isinstance(info, dict):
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
        _TOKEN_CACHE.pop(user_id, None)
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


async def _mint_installation_token(installation_id: int, session: aiohttp.ClientSession) -> str:
    jwt = _jwt()
    async with session.post(
        f"{API}/app/installations/{int(installation_id)}/access_tokens",
        headers={**_headers(jwt), "Content-Type": "application/json"},
        json={"permissions": {"contents": "read", "metadata": "read"}},
        timeout=aiohttp.ClientTimeout(total=15),
    ) as response:
        data = await response.json(content_type=None)
        if response.status != 201 or not isinstance(data, dict) or not data.get("token"):
            raise RuntimeError("GitHub tidak memberikan installation token dengan permission read-only.")
        return str(data["token"])


async def _installation_token(discord_user_id: int, session: aiohttp.ClientSession) -> str:
    key = str(int(discord_user_id))
    cached = _TOKEN_CACHE.get(key)
    if cached and cached[1] > time.monotonic() + 60:
        return cached[0]
    info = await github_installation_info(discord_user_id)
    if not info:
        raise RuntimeError("GitHub belum terhubung untuk akun Discord ini.")
    token = await _mint_installation_token(int(info["installation_id"]), session)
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
) -> bool:
    """Ask the owning Discord user in DM; fail closed if DM delivery or response fails."""
    view = GitHubApprovalView(int(user.id))
    safe_args = json.dumps(arguments, ensure_ascii=False, indent=2)
    if len(safe_args) > 1400:
        safe_args = safe_args[:1390] + "…"
    embed = discord.Embed(
        title="Clouzer meminta izin GitHub",
        description=(
            f"**Aksi:** `{tool_name}`\n"
            f"**Argumen:**\n```json\n{safe_args}\n```\n"
            "Izin ini hanya berlaku untuk satu pemanggilan baca. Permintaan akan kedaluwarsa dalam 90 detik."
        ),
        color=discord.Color.orange(),
    )
    try:
        message = await user.send(embed=embed, view=view)
    except (discord.Forbidden, discord.HTTPException):
        return False
    timed_out = await view.wait()
    if timed_out:
        try:
            await message.edit(content="Permintaan izin kedaluwarsa. Tidak ada akses GitHub yang dilakukan.", embed=None, view=None)
        except discord.HTTPException:
            pass
    return bool(view.approved)


def github_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function", "name": "github_list_repositories",
            "description": "List repository yang diberikan akses ke Clouzer melalui instalasi GitHub App.",
            "parameters": {"type": "object", "properties": {"page": {"type": "integer", "minimum": 1, "maximum": 10}}, "required": []},
        },
        {
            "type": "function", "name": "github_get_repository",
            "description": "Baca metadata repository yang diizinkan.",
            "parameters": {"type": "object", "properties": {"repository": {"type": "string", "minLength": 3, "maxLength": 201}}, "required": ["repository"]},
        },
        {
            "type": "function", "name": "github_list_branches",
            "description": "List branch pada repository yang diizinkan.",
            "parameters": {"type": "object", "properties": {"repository": {"type": "string", "minLength": 3, "maxLength": 201}}, "required": ["repository"]},
        },
        {
            "type": "function", "name": "github_read_file",
            "description": "Baca file teks dari repository yang diizinkan. Maksimum 256 KB.",
            "parameters": {"type": "object", "properties": {
                "repository": {"type": "string", "minLength": 3, "maxLength": 201},
                "path": {"type": "string", "minLength": 1, "maxLength": 500},
                "ref": {"type": "string", "minLength": 1, "maxLength": 100},
            }, "required": ["repository", "path"]},
        },
    ]


async def execute_github_tool(
    discord_user_id: int,
    tool_name: str,
    arguments: dict[str, Any],
    session: aiohttp.ClientSession,
) -> dict[str, Any]:
    allowed_arguments = {
        "github_list_repositories": {"page"},
        "github_get_repository": {"repository"},
        "github_list_branches": {"repository"},
        "github_read_file": {"repository", "path", "ref"},
    }
    if tool_name not in allowed_arguments:
        raise ValueError("Tool GitHub tidak dikenal.")
    if not isinstance(arguments, dict) or set(arguments) - allowed_arguments[tool_name]:
        raise ValueError("Argumen GitHub memuat field yang tidak diizinkan.")
    token = await _installation_token(discord_user_id, session)
    headers = _headers(token)
    timeout = aiohttp.ClientTimeout(total=20)
    if tool_name == "github_list_repositories":
        page_value = arguments.get("page", 1)
        if isinstance(page_value, bool) or not isinstance(page_value, int):
            raise ValueError("Nomor halaman repository harus integer.")
        page = max(1, min(page_value, 10))
        url = f"{API}/installation/repositories?per_page=100&page={page}"
    elif tool_name in {"github_get_repository", "github_list_branches", "github_read_file"}:
        repository = arguments.get("repository")
        if not isinstance(repository, str) or not _REPO_NAME.fullmatch(repository) or ".." in repository or repository.startswith("."):
            raise ValueError("Nama repository tidak valid.")
        owner, repo = repository.split("/", 1)
        base = f"{API}/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
        if tool_name == "github_get_repository":
            url = base
        elif tool_name == "github_list_branches":
            url = base + "/branches?per_page=100"
        else:
            path_value = arguments.get("path")
            if not isinstance(path_value, str):
                raise ValueError("Path file harus berupa teks.")
            path = path_value.strip("/")
            if not path or len(path) > 500 or any(part in {".", ".."} for part in path.split("/")):
                raise ValueError("Path file tidak valid.")
            ref_value = arguments.get("ref", "")
            if not isinstance(ref_value, str):
                raise ValueError("Ref Git harus berupa teks.")
            ref = ref_value.strip()
            if ref and (len(ref) > 100 or ref.startswith("-") or any(ord(ch) < 32 for ch in ref)):
                raise ValueError("Ref Git tidak valid.")
            url = base + "/contents/" + quote(path, safe="/")
            if ref:
                url += "?ref=" + quote(ref, safe="")
    else:
        raise ValueError("Tool GitHub tidak dikenal.")
    async with session.get(url, headers=headers, timeout=timeout, allow_redirects=False) as response:
        raw = await response.content.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError("Respons GitHub melewati batas ukuran.")
        if response.status != 200:
            raise RuntimeError(f"GitHub API menolak permintaan (HTTP {response.status}).")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise RuntimeError("GitHub mengirim respons yang tidak valid.") from exc
    if tool_name == "github_read_file":
        if not isinstance(data, dict) or data.get("type") != "file" or data.get("encoding") != "base64":
            raise RuntimeError("Path tidak menunjuk ke file teks biasa.")
        encoded = str(data.get("content") or "").replace("\n", "")
        try:
            content = base64.b64decode(encoded, validate=True)
        except Exception as exc:
            raise RuntimeError("Konten file GitHub tidak valid.") from exc
        if len(content) > MAX_FILE_BYTES:
            raise RuntimeError("File melebihi batas 256 KB.")
        decoded = content.decode("utf-8", errors="replace")
        return {
            "repository": arguments["repository"],
            "path": arguments["path"],
            "content": decoded[:20000],
            "truncated": len(decoded) > 20000,
        }
    if tool_name == "github_list_repositories":
        items = data.get("repositories", []) if isinstance(data, dict) else []
        return {"repositories": [{"full_name": x.get("full_name"), "private": x.get("private"), "default_branch": x.get("default_branch")} for x in items[:100] if isinstance(x, dict)]}
    if tool_name == "github_list_branches":
        return {"branches": [{"name": x.get("name"), "protected": x.get("protected")} for x in data[:100] if isinstance(x, dict)]}
    if tool_name == "github_get_repository":
        return {k: data.get(k) for k in ("full_name", "description", "private", "default_branch", "html_url", "language", "updated_at") if k in data}
    return {"result": data}


def register_github_app_routes(app: web.Application) -> bool:
    if not (_env("GITHUB_APP_ID") and _env("GITHUB_APP_SLUG") and _env("GITHUB_APP_SETUP_URL")):
        return False
    callback = _env("GITHUB_APP_SETUP_URL")
    if not callback.startswith("https://") or not callback.endswith("/github/callback"):
        raise RuntimeError("GITHUB_APP_SETUP_URL harus HTTPS dan berakhir /github/callback.")
    app.router.add_get("/github/callback", _github_callback)
    return True
