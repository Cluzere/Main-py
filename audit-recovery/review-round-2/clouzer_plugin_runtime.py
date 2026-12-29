"""Unified, in-process provider runtime for CLOUZER.

Only reviewed built-in adapters are executable. User-published manifest plugins
remain declarative until a separately sandboxed executor is implemented.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from clouzer_plugin_permissions import (
    PluginPolicyError,
    evaluate_plugin_call,
    is_plugin_enabled,
)

log = logging.getLogger("clouzer.plugin_runtime")
MAX_PROVIDER_RESPONSE_BYTES = 256 * 1024
DEFAULT_TIMEOUT_SECONDS = 35
MAX_CONCURRENT_OPERATIONS = 4


class PluginRuntimeError(RuntimeError):
    """Base class for safe, user-visible plugin runtime errors."""


class PluginApprovalRequired(PluginRuntimeError):
    def __init__(self, provider: str, tool_name: str, arguments: dict[str, Any], permissions: list[str]):
        super().__init__("Operasi plugin memerlukan persetujuan eksplisit.")
        self.provider = provider
        self.tool_name = tool_name
        self.arguments = dict(arguments)
        self.permissions = list(permissions)


def _box_tools() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": "box_search_files",
            "description": "Cari file dan folder pada akun Box milik pengguna Discord yang sedang aktif. Operasi hanya membaca.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 500},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "box_list_folder_items",
            "description": "Daftar isi folder Box. folder_id default 0 adalah root. Operasi hanya membaca.",
            "parameters": {
                "type": "object",
                "properties": {
                    "folder_id": {"type": "string", "minLength": 1, "maxLength": 100},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "required": [],
                "additionalProperties": False,
            },
        },
        {
            "type": "function",
            "name": "box_get_file_metadata",
            "description": "Ambil metadata file Box berdasarkan ID. Tidak mengunduh atau mengubah file.",
            "parameters": {
                "type": "object",
                "properties": {"file_id": {"type": "string", "minLength": 1, "maxLength": 100}},
                "required": ["file_id"],
                "additionalProperties": False,
            },
        },
    ]


def _is_github_read_tool(name: str) -> bool:
    return name.startswith((
        "github_get_", "github_list_", "github_read_", "github_search_",
        "github_compare_", "github_fetch_", "github_find_", "github_download_",
    ))


def _decode_box_json(status: int, body: bytes, operation: str) -> dict[str, Any]:
    if len(body) > MAX_PROVIDER_RESPONSE_BYTES:
        raise PluginRuntimeError(f"Respons Box untuk {operation} melewati batas ukuran.")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PluginRuntimeError(f"Respons Box untuk {operation} bukan JSON yang valid.") from exc
    if status < 200 or status >= 300:
        message = payload.get("message") if isinstance(payload, dict) else None
        safe_message = str(message or f"HTTP {status}")[:180]
        raise PluginRuntimeError(f"Box {operation} gagal: {safe_message}")
    if not isinstance(payload, dict):
        raise PluginRuntimeError(f"Struktur respons Box untuk {operation} tidak valid.")
    return payload


class PluginRuntime:
    """Routes allowlisted provider tools with per-user identity and policy checks."""

    def __init__(self, *, max_concurrency: int = MAX_CONCURRENT_OPERATIONS,
                 timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS):
        self._semaphore = asyncio.Semaphore(max(1, min(int(max_concurrency), 16)))
        self.timeout_seconds = max(5, min(int(timeout_seconds), 90))

    async def tools_for_user(self, discord_user_id: int) -> list[dict[str, Any]]:
        user_id = int(discord_user_id)
        tools: list[dict[str, Any]] = []
        if await is_plugin_enabled(user_id, "github"):
            from clouzer_github_app import github_is_connected, github_tools
            if await github_is_connected(user_id):
                tools.extend(github_tools())
        if await is_plugin_enabled(user_id, "box"):
            from clouzer_box_oauth import box_is_connected
            if box_is_connected(user_id):
                tools.extend(_box_tools())
        return tools

    async def execute(
        self,
        discord_user_id: int,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        session: Any = None,
        approved: bool = False,
    ) -> dict[str, Any]:
        user_id = int(discord_user_id)
        if user_id <= 0 or not isinstance(arguments, dict):
            raise PluginRuntimeError("Identitas pengguna atau argumen tool tidak valid.")
        if not isinstance(tool_name, str) or len(tool_name) > 64:
            raise PluginRuntimeError("Nama tool tidak valid.")
        if tool_name.startswith("github_"):
            provider = "github"
            permissions = ["read"] if _is_github_read_tool(tool_name) else ["write"]
        elif tool_name in {"box_search_files", "box_list_folder_items", "box_get_file_metadata"}:
            provider = "box"
            permissions = ["read"]
        else:
            raise PluginRuntimeError("Tool tidak terdaftar pada runtime CLOUZER.")

        if not await is_plugin_enabled(user_id, provider):
            raise PluginRuntimeError("Plugin dinonaktifkan untuk akun Discord ini.")
        if provider == "github":
            from clouzer_github_app import github_is_connected
            if not await github_is_connected(user_id):
                raise PluginRuntimeError("GitHub belum terhubung untuk akun Discord ini.")
        else:
            from clouzer_box_oauth import box_is_connected
            if not box_is_connected(user_id):
                raise PluginRuntimeError("Box belum terhubung untuk akun Discord ini.")

        try:
            policy = await evaluate_plugin_call(
                user_id, provider, permissions,
                requires_approval=(permissions != ["read"]),
            )
        except PluginPolicyError as exc:
            raise PluginRuntimeError(str(exc)) from exc
        if policy.get("requires_approval") and not approved:
            raise PluginApprovalRequired(provider, tool_name, arguments, permissions)

        async with self._semaphore:
            try:
                result = await asyncio.wait_for(
                    self._execute_provider(provider, user_id, tool_name, arguments, session),
                    timeout=self.timeout_seconds,
                )
            except asyncio.TimeoutError as exc:
                raise PluginRuntimeError(f"Operasi {provider} melewati batas waktu.") from exc
            except PluginRuntimeError:
                raise
            except Exception as exc:
                log.exception("Plugin operation failed provider=%s tool=%s user_id=%s",
                              provider, tool_name, user_id)
                raise PluginRuntimeError(f"Operasi {provider} gagal ({type(exc).__name__}).") from exc
        if not isinstance(result, dict):
            raise PluginRuntimeError("Provider mengembalikan hasil dengan format tidak valid.")
        return {"ok": True, "provider": provider, "tool": tool_name, "data": result}

    async def _execute_provider(self, provider: str, user_id: int, tool_name: str,
                                arguments: dict[str, Any], session: Any) -> dict[str, Any]:
        if provider == "github":
            if session is None:
                raise PluginRuntimeError("Sesi HTTP runtime belum tersedia.")
            from clouzer_github_app import execute_github_tool
            return await execute_github_tool(user_id, tool_name, dict(arguments), session)
        from clouzer_box_oauth import box_api_request
        if tool_name == "box_search_files":
            query = str(arguments.get("query") or "").strip()
            if not query:
                raise PluginRuntimeError("Query pencarian Box wajib diisi.")
            limit = max(1, min(int(arguments.get("limit", 20)), 50))
            status, _, body = await box_api_request(
                "GET", "https://api.box.com/2.0/search", user_id=user_id,
                params={"query": query, "limit": limit,
                        "fields": "id,name,type,size,modified_at,created_at"},
            )
            payload = _decode_box_json(status, body, "search")
            entries = payload.get("entries")
            if not isinstance(entries, list):
                raise PluginRuntimeError("Box search tidak mengembalikan daftar entries.")
            return {"total_count": payload.get("total_count"), "entries": entries[:limit]}
        if tool_name == "box_list_folder_items":
            folder_id = str(arguments.get("folder_id", "0")).strip()
            if not folder_id or len(folder_id) > 100 or not folder_id.isdigit():
                raise PluginRuntimeError("folder_id Box tidak valid.")
            limit = max(1, min(int(arguments.get("limit", 50)), 100))
            status, _, body = await box_api_request(
                "GET", f"https://api.box.com/2.0/folders/{folder_id}/items", user_id=user_id,
                params={"limit": limit, "fields": "id,name,type,size,modified_at,created_at"},
            )
            payload = _decode_box_json(status, body, "list_folder_items")
            entries = payload.get("entries")
            if not isinstance(entries, list):
                raise PluginRuntimeError("Box folder tidak mengembalikan daftar entries.")
            return {"total_count": payload.get("total_count"), "entries": entries[:limit]}
        if tool_name == "box_get_file_metadata":
            file_id = str(arguments.get("file_id") or "").strip()
            if not file_id or not file_id.isdigit() or len(file_id) > 100:
                raise PluginRuntimeError("file_id Box tidak valid.")
            status, _, body = await box_api_request(
                "GET", f"https://api.box.com/2.0/files/{file_id}", user_id=user_id,
                params={"fields": "id,name,type,size,modified_at,created_at,description"},
            )
            return _decode_box_json(status, body, "get_file_metadata")
        raise PluginRuntimeError("Operasi provider tidak didukung.")


plugin_runtime = PluginRuntime()
