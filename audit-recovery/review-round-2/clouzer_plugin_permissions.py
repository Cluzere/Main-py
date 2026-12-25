"""Per-Discord-user plugin permission preferences and fail-closed policy checks."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any

POLICY_PATH = Path(os.getenv("PLUGIN_PERMISSION_FILE") or (Path(os.getenv("HOME", str(Path.home()))) / "clouzer_plugin_permissions.json"))
SETTINGS_PATH = Path(os.getenv("PLUGIN_SETTINGS_FILE") or (Path(os.getenv("HOME", str(Path.home()))) / "clouzer_plugin_settings.json"))
MAX_POLICY_BYTES = 2 * 1024 * 1024
MODES = {"ask_first", "allow_all", "manual"}
PERMISSIONS = {"read", "write", "external_request"}
DECISIONS = {"allow", "ask", "deny"}
_lock = asyncio.Lock()
_state: dict[str, Any] | None = None


class PluginPolicyError(Exception):
    """A plugin call is not allowed by the current user's policy."""


def _empty() -> dict[str, Any]:
    return {"schema_version": 1, "users": {}}


def _load() -> dict[str, Any]:
    if not POLICY_PATH.exists():
        return _empty()
    if POLICY_PATH.stat().st_size > MAX_POLICY_BYTES:
        raise PluginPolicyError("File permission plugin melewati batas ukuran.")
    try:
        with POLICY_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise PluginPolicyError("File permission plugin rusak; akses ditolak.") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("users"), dict):
        raise PluginPolicyError("Format permission plugin tidak valid; akses ditolak.")
    return data


def _save() -> None:
    POLICY_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=POLICY_PATH.name + ".", suffix=".tmp", dir=str(POLICY_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_state, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, POLICY_PATH)
    finally:
        try:
            if os.path.exists(temporary):
                os.unlink(temporary)
        except OSError:
            pass


def _is_plugin_enabled_sync(user_id: int, plugin_id: str) -> bool:
    if not SETTINGS_PATH.exists():
        return True
    try:
        if SETTINGS_PATH.stat().st_size > MAX_POLICY_BYTES:
            return False
        with SETTINGS_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("users"), dict):
            return False
        user = data["users"].get(str(int(user_id)), {})
        plugins = user.get("plugins", {}) if isinstance(user, dict) else {}
        setting = plugins.get(str(plugin_id), {}) if isinstance(plugins, dict) else {}
        enabled = setting.get("enabled", True) if isinstance(setting, dict) else False
        return enabled is True
    except (OSError, ValueError, TypeError):
        return False


async def is_plugin_enabled(user_id: int, plugin_id: str) -> bool:
    """Read the existing per-user Enable/Disable setting; malformed state fails closed."""
    return await asyncio.to_thread(_is_plugin_enabled_sync, user_id, plugin_id)


def _default_plugin() -> dict[str, Any]:
    return {
        "mode": "ask_first",
        "permissions": {"read": "ask", "write": "ask", "external_request": "ask"},
    }


async def get_plugin_policy(user_id: int, plugin_id: str) -> dict[str, Any]:
    global _state
    async with _lock:
        if _state is None:
            _state = await asyncio.to_thread(_load)
        user = _state["users"].setdefault(str(int(user_id)), {})
        plugins = user.setdefault("plugins", {})
        current = plugins.setdefault(str(plugin_id), _default_plugin())
        if not isinstance(current, dict):
            raise PluginPolicyError("Konfigurasi permission plugin tidak valid.")
        mode = current.get("mode", "ask_first")
        if mode not in MODES:
            mode = "ask_first"
        permissions = current.get("permissions", {})
        if not isinstance(permissions, dict):
            permissions = {}
        normalized = {
            "mode": mode,
            "permissions": {
                name: (
                    permissions.get(name, "ask")
                    if isinstance(permissions.get(name, "ask"), str)
                    and permissions.get(name, "ask") in DECISIONS
                    else "ask"
                )
                for name in sorted(PERMISSIONS)
            },
        }
        plugins[str(plugin_id)] = normalized
        await asyncio.to_thread(_save)
        return json.loads(json.dumps(normalized))


async def set_plugin_mode(user_id: int, plugin_id: str, mode: str) -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError("Mode permission tidak dikenal.")
    global _state
    async with _lock:
        if _state is None:
            _state = await asyncio.to_thread(_load)
        user = _state["users"].setdefault(str(int(user_id)), {})
        plugins = user.setdefault("plugins", {})
        current = plugins.setdefault(str(plugin_id), _default_plugin())
        current["mode"] = mode
        current.setdefault("permissions", _default_plugin()["permissions"])
        await asyncio.to_thread(_save)
        return json.loads(json.dumps(current))


async def set_plugin_permission(user_id: int, plugin_id: str, permission: str, decision: str) -> dict[str, Any]:
    if permission not in PERMISSIONS or decision not in DECISIONS:
        raise ValueError("Permission atau keputusan tidak dikenal.")
    global _state
    async with _lock:
        if _state is None:
            _state = await asyncio.to_thread(_load)
        user = _state["users"].setdefault(str(int(user_id)), {})
        plugins = user.setdefault("plugins", {})
        current = plugins.setdefault(str(plugin_id), _default_plugin())
        current.setdefault("mode", "ask_first")
        current.setdefault("permissions", _default_plugin()["permissions"])
        current["permissions"][permission] = decision
        await asyncio.to_thread(_save)
        return json.loads(json.dumps(current))


async def evaluate_plugin_call(
    user_id: int,
    plugin_id: str,
    declared_permissions: list[str],
    *,
    requires_approval: bool,
) -> dict[str, Any]:
    """Fail closed if provider scope or user policy does not authorize a call.

    Ask First asks for every invocation. Allow All auto-allows only declared
    read-only calls whose manifest does not require approval. Manual applies
    per-permission allow/ask/deny choices. Writes and external requests always
    retain a confirmation requirement as a global safety override.
    """
    required = set(declared_permissions)
    if not required or not required.issubset(PERMISSIONS):
        raise PluginPolicyError("Plugin tidak memiliki permission yang valid.")
    policy = await get_plugin_policy(user_id, plugin_id)
    mode = policy["mode"]
    choices = policy["permissions"]

    if mode == "ask_first":
        return {"allowed": True, "requires_approval": True, "mode": mode, "permissions": sorted(required)}

    if mode == "manual":
        decisions = {choices.get(name, "ask") for name in required}
        if "deny" in decisions:
            raise PluginPolicyError("Tindakan ditolak oleh pengaturan permission plugin.")
        needs_user_approval = "ask" in decisions
    else:
        needs_user_approval = False

    # Provider scopes are an upper bound; no user preference can expand them.
    # Mutating/external operations always require a separate, exact-action approval.
    if required.intersection({"write", "external_request"}):
        needs_user_approval = True
    if requires_approval:
        needs_user_approval = True

    return {
        "allowed": True,
        "requires_approval": needs_user_approval,
        "mode": mode,
        "permissions": sorted(required),
    }
