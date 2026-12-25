"""Clouzer's user-scoped plugin registry and manifest validation foundation.

This module deliberately does not execute plugin code or make outbound HTTP calls.
It provides the isolation, publication lifecycle, and tool-contract layer that a
later, separately reviewed executor can consume safely.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from clouzer_plugin_permissions import PluginPolicyError, evaluate_plugin_call, is_plugin_enabled

PLUGIN_STATE_FILE = Path(os.getenv("PLUGIN_STATE_FILE", "plugin_platform.json"))
MAX_STATE_BYTES = 8 * 1024 * 1024
MAX_PLUGINS_PER_USER = 50
MAX_PUBLIC_PLUGINS = 500
MAX_TOOLS_PER_PLUGIN = 20
MAX_SCHEMA_DEPTH = 8
MAX_SCHEMA_PROPERTIES = 64
MAX_MANIFEST_BYTES = 64 * 1024
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,47}$")
TOOL_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")
ALLOWED_SCHEMA_TYPES = {"object", "string", "integer", "number", "boolean", "array", "null"}


class PluginPlatformError(Exception):
    """Base error safe to show to plugin authors."""


class PluginValidationError(PluginPlatformError):
    pass


class PluginPermissionError(PluginPlatformError):
    pass


class PluginNotFoundError(PluginPlatformError):
    pass


def _clean_text(value: Any, field: str, limit: int, *, required: bool = True) -> str:
    if not isinstance(value, str):
        raise PluginValidationError(f"{field} harus berupa teks.")
    value = value.strip()
    if required and not value:
        raise PluginValidationError(f"{field} wajib diisi.")
    if len(value) > limit:
        raise PluginValidationError(f"{field} melewati batas {limit} karakter.")
    return value


def _validate_schema(schema: Any, depth: int = 0) -> dict[str, Any]:
    if depth > MAX_SCHEMA_DEPTH or not isinstance(schema, dict):
        raise PluginValidationError("JSON Schema tidak valid atau terlalu dalam.")
    schema_type = schema.get("type")
    if schema_type not in ALLOWED_SCHEMA_TYPES:
        raise PluginValidationError("Setiap schema wajib memiliki type yang didukung.")
    result: dict[str, Any] = {"type": schema_type}
    if schema_type == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or len(properties) > MAX_SCHEMA_PROPERTIES:
            raise PluginValidationError("properties harus berupa objek dengan maksimal 64 field.")
        if not isinstance(required, list) or any(not isinstance(x, str) for x in required):
            raise PluginValidationError("required harus berupa daftar nama field.")
        if any(name not in properties for name in required):
            raise PluginValidationError("required memuat field yang tidak didefinisikan.")
        result["properties"] = {}
        for name, child in properties.items():
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}", name):
                raise PluginValidationError("Nama properti schema tidak valid.")
            result["properties"][name] = _validate_schema(child, depth + 1)
        result["required"] = sorted(set(required))
        result["additionalProperties"] = False
    elif schema_type == "array":
        result["items"] = _validate_schema(schema.get("items"), depth + 1)
        if "maxItems" in schema:
            maximum = schema["maxItems"]
            if not isinstance(maximum, int) or isinstance(maximum, bool) or not 0 <= maximum <= 1000:
                raise PluginValidationError("maxItems harus berupa integer 0–1000.")
            result["maxItems"] = maximum
    elif schema_type in {"string", "integer", "number"}:
        for key in ("minLength", "maxLength", "minimum", "maximum"):
            if key in schema:
                value = schema[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise PluginValidationError(f"{key} harus berupa angka.")
                if key in {"minLength", "maxLength"} and (not isinstance(value, int) or value < 0 or value > 10000):
                    raise PluginValidationError(f"{key} di luar batas.")
                result[key] = value
    if "description" in schema:
        result["description"] = _clean_text(schema["description"], "description", 500, required=False)
    return result


def validate_arguments(schema: dict[str, Any], value: Any, path: str = "arguments") -> None:
    """Validate the supported JSON Schema subset; reject unknown object keys."""
    kind = schema["type"]
    valid = {
        "object": lambda x: isinstance(x, dict),
        "array": lambda x: isinstance(x, list),
        "string": lambda x: isinstance(x, str),
        "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
        "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
        "boolean": lambda x: isinstance(x, bool),
        "null": lambda x: x is None,
    }[kind]
    if not valid(value):
        raise PluginValidationError(f"{path} harus bertipe {kind}.")
    if kind == "object":
        props = schema.get("properties", {})
        missing = set(schema.get("required", [])) - set(value)
        unknown = set(value) - set(props)
        if missing:
            raise PluginValidationError(f"{path} kurang field wajib: {', '.join(sorted(missing))}.")
        if unknown:
            raise PluginValidationError(f"{path} memiliki field tak dikenal: {', '.join(sorted(unknown))}.")
        for name, child in props.items():
            if name in value:
                validate_arguments(child, value[name], f"{path}.{name}")
    elif kind == "array":
        if len(value) > schema.get("maxItems", 1000):
            raise PluginValidationError(f"{path} terlalu panjang.")
        for index, item in enumerate(value):
            validate_arguments(schema["items"], item, f"{path}[{index}]")
    elif kind == "string":
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 10000):
            raise PluginValidationError(f"{path} memiliki panjang yang tidak diizinkan.")
    elif kind in {"integer", "number"}:
        if "minimum" in schema and value < schema["minimum"]:
            raise PluginValidationError(f"{path} di bawah minimum.")
        if "maximum" in schema and value > schema["maximum"]:
            raise PluginValidationError(f"{path} di atas maksimum.")


def normalize_manifest(raw: dict[str, Any], owner_id: int, *, personal: bool = False) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PluginValidationError("Manifest harus berupa objek JSON.")
    if len(json.dumps(raw, ensure_ascii=False).encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise PluginValidationError("Manifest melebihi 64 KB.")
    plugin_id = _clean_text(raw.get("id"), "id", 48).lower()
    if not PLUGIN_ID_RE.fullmatch(plugin_id):
        raise PluginValidationError("id hanya boleh berisi huruf kecil, angka, titik, garis bawah, dan strip.")
    version = _clean_text(raw.get("version"), "version", 32)
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        raise PluginValidationError("version wajib mengikuti format semver.")
    permissions = raw.get("permissions", [])
    allowed_permissions = {"read", "write", "external_request"}
    if not isinstance(permissions, list) or any(not isinstance(p, str) or p not in allowed_permissions for p in permissions):
        raise PluginValidationError("permissions hanya boleh read, write, external_request.")
    declared_permissions = sorted(set(permissions))
    tools = raw.get("tools")
    if not isinstance(tools, list) or not 1 <= len(tools) <= MAX_TOOLS_PER_PLUGIN:
        raise PluginValidationError(f"Plugin wajib memiliki 1–{MAX_TOOLS_PER_PLUGIN} tools.")
    normalized_tools = []
    seen = set()
    for tool in tools:
        if not isinstance(tool, dict):
            raise PluginValidationError("Definisi tool harus berupa objek.")
        name = _clean_text(tool.get("name"), "tool.name", 40)
        if not TOOL_NAME_RE.fullmatch(name) or name in seen:
            raise PluginValidationError("Nama tool tidak valid atau duplikat.")
        seen.add(name)
        tool_permissions = tool.get("permissions", ["read"] if "read" in declared_permissions else declared_permissions)
        if (
            not isinstance(tool_permissions, list)
            or not tool_permissions
            or any(not isinstance(p, str) or p not in allowed_permissions for p in tool_permissions)
            or not set(tool_permissions).issubset(set(declared_permissions))
        ):
            raise PluginValidationError("Permission tool wajib valid dan termasuk permission plugin.")
        requires_approval = tool.get("requires_approval", False)
        if not isinstance(requires_approval, bool):
            raise PluginValidationError("requires_approval harus berupa boolean.")
        normalized_tools.append({
            "name": name,
            "description": _clean_text(tool.get("description"), "tool.description", 500),
            "parameters": _validate_schema(tool.get("parameters")),
            "permissions": sorted(set(tool_permissions)),
            "requires_approval": requires_approval,
        })
    return {
        "id": plugin_id,
        "name": _clean_text(raw.get("name"), "name", 80),
        "description": _clean_text(raw.get("description"), "description", 1000),
        "version": version,
        "owner_id": str(int(owner_id)),
        "visibility": "private" if personal else "public",
        "review_status": "private" if personal else "pending",
        "permissions": sorted(set(permissions)),
        "tools": normalized_tools,
        "created_at": int(time.time()),
        "updated_at": int(time.time()),
    }


class PluginPlatform:
    """Persistent plugin catalog with strict Discord-user installation ownership."""

    def __init__(self, path: str | os.PathLike[str] | None = None):
        self.path = Path(path) if path else PLUGIN_STATE_FILE
        self._lock = asyncio.Lock()
        self._state: dict[str, Any] | None = None

    def _empty_state(self) -> dict[str, Any]:
        return {"schema_version": 1, "plugins": {}, "installs": {}}

    def _load_sync(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._empty_state()
        if self.path.stat().st_size > MAX_STATE_BYTES:
            raise PluginPlatformError("File state plugin melewati batas ukuran; operasi dihentikan.")
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                state = json.load(handle)
        except (OSError, ValueError) as exc:
            raise PluginPlatformError("File state plugin rusak atau tidak bisa dibaca.") from exc
        if not isinstance(state, dict) or state.get("schema_version") != 1:
            raise PluginPlatformError("Versi file state plugin tidak didukung.")
        if not isinstance(state.get("plugins"), dict) or not isinstance(state.get("installs"), dict):
            raise PluginPlatformError("Struktur file state plugin tidak valid.")
        return state

    def _save_sync(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._state, handle, ensure_ascii=False, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            except OSError:
                pass

    async def _ensure_loaded(self) -> None:
        if self._state is None:
            self._state = await asyncio.to_thread(self._load_sync)

    async def register(self, owner_id: int, manifest: dict[str, Any], *, personal: bool = False) -> dict[str, Any]:
        normalized = normalize_manifest(manifest, owner_id, personal=personal)
        async with self._lock:
            await self._ensure_loaded()
            key = normalized["id"]
            existing = self._state["plugins"].get(key)
            if existing and int(existing.get("owner_id", -1)) != int(owner_id):
                raise PluginPermissionError("ID plugin sudah dimiliki developer lain.")
            if existing and existing.get("review_status") == "approved" and not personal:
                normalized["review_status"] = "pending"
            if not existing:
                owned = sum(1 for item in self._state["plugins"].values() if int(item.get("owner_id", -1)) == int(owner_id))
                if owned >= MAX_PLUGINS_PER_USER:
                    raise PluginPlatformError(f"Batas {MAX_PLUGINS_PER_USER} plugin per developer tercapai.")
            if normalized["visibility"] == "public" and not existing:
                public_count = sum(1 for item in self._state["plugins"].values() if item.get("visibility") == "public")
                if public_count >= MAX_PUBLIC_PLUGINS:
                    raise PluginPlatformError("Kapasitas katalog publik penuh.")
            self._state["plugins"][key] = normalized
            await asyncio.to_thread(self._save_sync)
            return copy.deepcopy(normalized)

    async def approve_publication(self, plugin_id: str, reviewer_id: int) -> dict[str, Any]:
        configured_reviewers = {
            item.strip()
            for item in os.getenv("PLUGIN_REVIEWER_IDS", "").split(",")
            if item.strip().isdigit()
        }
        if not configured_reviewers or str(int(reviewer_id)) not in configured_reviewers:
            raise PluginPermissionError("Akun ini tidak terdaftar sebagai reviewer marketplace.")
        async with self._lock:
            await self._ensure_loaded()
            plugin = self._state["plugins"].get(plugin_id)
            if not plugin or plugin.get("visibility") != "public":
                raise PluginNotFoundError("Plugin publik tidak ditemukan.")
            plugin["review_status"] = "approved"
            plugin["reviewed_by"] = str(int(reviewer_id))
            plugin["updated_at"] = int(time.time())
            await asyncio.to_thread(self._save_sync)
            return copy.deepcopy(plugin)

    async def install(self, user_id: int, plugin_id: str) -> None:
        async with self._lock:
            await self._ensure_loaded()
            plugin = self._state["plugins"].get(plugin_id)
            if not plugin:
                raise PluginNotFoundError("Plugin tidak ditemukan.")
            owner = int(plugin["owner_id"])
            is_owner = owner == int(user_id)
            is_public = plugin.get("visibility") == "public" and plugin.get("review_status") == "approved"
            if not (is_owner or is_public):
                raise PluginPermissionError("Plugin pribadi atau belum lolos review.")
            key = str(int(user_id))
            installs = self._state["installs"].setdefault(key, [])
            if plugin_id not in installs and len(installs) >= MAX_PLUGINS_PER_USER:
                raise PluginPlatformError(f"Batas pemasangan {MAX_PLUGINS_PER_USER} plugin per pengguna tercapai.")
            if plugin_id not in installs:
                installs.append(plugin_id)
                await asyncio.to_thread(self._save_sync)

    async def uninstall(self, user_id: int, plugin_id: str) -> bool:
        async with self._lock:
            await self._ensure_loaded()
            installs = self._state["installs"].get(str(int(user_id)), [])
            if plugin_id not in installs:
                return False
            installs.remove(plugin_id)
            await asyncio.to_thread(self._save_sync)
            return True

    async def list_installed(self, user_id: int) -> list[dict[str, Any]]:
        async with self._lock:
            await self._ensure_loaded()
            ids = self._state["installs"].get(str(int(user_id)), [])
            return [copy.deepcopy(self._state["plugins"][pid]) for pid in ids if pid in self._state["plugins"]]

    async def list_public(self, *, limit: int = 50) -> list[dict[str, Any]]:
        async with self._lock:
            await self._ensure_loaded()
            safe_limit = max(1, min(int(limit), 100))
            public = [
                plugin for plugin in self._state["plugins"].values()
                if plugin.get("visibility") == "public" and plugin.get("review_status") == "approved"
            ]
            public.sort(key=lambda item: (item.get("name", "").casefold(), item.get("id", "")))
            return [copy.deepcopy(item) for item in public[:safe_limit]]

    async def tools_for_user(self, user_id: int) -> list[dict[str, Any]]:
        plugins = await self.list_installed(user_id)
        tools = []
        for plugin in plugins:
            if not await is_plugin_enabled(user_id, plugin["id"]):
                continue
            for definition in plugin["tools"]:
                # Namespaced names prevent collisions between unrelated publishers.
                namespace = hashlib.sha256(plugin["id"].encode("utf-8")).hexdigest()[:10]
                name = f"p_{namespace}_{definition['name']}"[:64]
                tools.append({
                    "type": "function",
                    "name": name,
                    "description": f"[Plugin {plugin['name']}] {definition['description']}"[:1000],
                    "parameters": copy.deepcopy(definition["parameters"]),
                })
        return tools

    async def resolve_tool_call(self, user_id: int, tool_name: str, arguments: str | dict[str, Any]) -> dict[str, Any]:
        try:
            parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
        except (TypeError, ValueError) as exc:
            raise PluginValidationError("Argumen tool bukan JSON yang valid.") from exc
        if not isinstance(parsed, dict):
            raise PluginValidationError("Argumen tool harus berupa objek JSON.")
        for plugin in await self.list_installed(user_id):
            for definition in plugin["tools"]:
                namespace = hashlib.sha256(plugin["id"].encode("utf-8")).hexdigest()[:10]
                expected = f"p_{namespace}_{definition['name']}"[:64]
                if expected == tool_name:
                    if not await is_plugin_enabled(user_id, plugin["id"]):
                        raise PluginPermissionError("Plugin sedang dinonaktifkan oleh pengguna.")
                    validate_arguments(definition["parameters"], parsed)
                    try:
                        policy = await evaluate_plugin_call(
                            user_id,
                            plugin["id"],
                            list(definition.get("permissions", plugin.get("permissions", []))),
                            requires_approval=bool(definition.get("requires_approval", False)),
                        )
                    except PluginPolicyError as exc:
                        raise PluginPermissionError(str(exc)) from exc
                    return {
                        "plugin_id": plugin["id"],
                        "plugin_owner_id": plugin["owner_id"],
                        "tool": copy.deepcopy(definition),
                        "arguments": parsed,
                        "requires_approval": policy["requires_approval"],
                        "permission_mode": policy["mode"],
                        "permissions": policy["permissions"],
                        "provider_permissions": list(plugin.get("permissions", [])),
                    }
        raise PluginNotFoundError("Tool tidak ditemukan pada instalasi pengguna ini.")
