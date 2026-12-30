"""Shared, cache-independent Discord channel allowlist helpers."""

from collections.abc import Iterable


def normalize_channel_ids(values: object) -> list[int]:
    """Return unique positive Discord snowflakes as integers, preserving order."""
    if not isinstance(values, Iterable) or isinstance(values, (str, bytes, dict)):
        return []
    result: list[int] = []
    seen: set[int] = set()
    for value in values:
        if isinstance(value, bool):
            continue
        try:
            channel_id = int(str(value).strip())
        except (TypeError, ValueError, OverflowError):
            continue
        if channel_id > 0 and channel_id not in seen:
            seen.add(channel_id)
            result.append(channel_id)
    return result


def channel_id_is_allowed(channel_id: object, allowed_channels: object) -> bool:
    """Compare IDs independent of JSON's int/string representation."""
    if isinstance(channel_id, bool):
        return False
    try:
        normalized_id = int(str(channel_id).strip())
    except (TypeError, ValueError, OverflowError):
        return False
    return normalized_id > 0 and normalized_id in set(normalize_channel_ids(allowed_channels))
