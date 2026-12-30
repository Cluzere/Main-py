"""Discord guild-role authorization helpers for channel administration.

Discord permission flags are additive: one assigned role granting Manage Channels
is sufficient. Unrelated roles must never act as a veto.
"""

from collections.abc import Mapping

ADMINISTRATOR_BIT = 1 << 3
MANAGE_CHANNELS_BIT = 1 << 4
_REQUIRED_PERMISSION_BITS = ADMINISTRATOR_BIT | MANAGE_CHANNELS_BIT


def permission_grants_channel_admin(permission: object) -> bool:
    """Read discord.Permissions, a raw bitfield, or a serialized permission map."""
    if permission is None or isinstance(permission, bool):
        return False

    if isinstance(permission, Mapping):
        if permission.get("administrator") is True or permission.get("manage_channels") is True:
            return True
        raw_value = permission.get("value", permission.get("permissions"))
    else:
        if (
            getattr(permission, "administrator", False)
            or getattr(permission, "manage_channels", False)
        ):
            return True
        raw_value = getattr(permission, "value", permission)

    try:
        return bool(int(str(raw_value).strip()) & _REQUIRED_PERMISSION_BITS)
    except (TypeError, ValueError, OverflowError):
        return False


def member_role_ids(member: object) -> set[int]:
    """Collect role snowflakes from discord.py's raw and resolved member fields."""
    if member is None:
        return set()

    result: set[int] = set()
    raw_roles = getattr(member, "_roles", ()) or ()
    for role_id in raw_roles:
        try:
            parsed = int(role_id)
            if parsed > 0:
                result.add(parsed)
        except (TypeError, ValueError, OverflowError):
            continue

    for role in getattr(member, "roles", ()) or ():
        try:
            parsed = int(getattr(role, "id"))
            if parsed > 0:
                result.add(parsed)
        except (TypeError, ValueError, AttributeError, OverflowError):
            continue
    return result


def member_grants_channel_admin(member: object, roles_by_id: Mapping[int, object]) -> bool:
    """Grant when aggregate permissions or ANY assigned role grants access."""
    if member is None:
        return False

    if permission_grants_channel_admin(getattr(member, "guild_permissions", None)):
        return True

    # Direct role objects are authoritative when present.
    for role in getattr(member, "roles", ()) or ():
        if permission_grants_channel_admin(getattr(role, "permissions", None)):
            return True

    # Resolve every raw role ID independently. No role is a negative/veto rule.
    for role_id in member_role_ids(member):
        role = roles_by_id.get(role_id)
        if role is not None and permission_grants_channel_admin(
            getattr(role, "permissions", None)
        ):
            return True
    return False


def interaction_grants_channel_admin(interaction: object) -> bool:
    """Use Discord's resolved invoking-user permissions when supplied."""
    return permission_grants_channel_admin(getattr(interaction, "permissions", None))
