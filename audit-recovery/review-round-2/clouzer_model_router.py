"""Safe model selection and pre-output failover helpers for Xingchi Responses."""
from __future__ import annotations

import re


def build_model_candidates(primary: str, fallback: str = "", *additional: str) -> tuple[str, ...]:
    """Return stable model order, de-duplicated; primary is always tried first."""
    candidates: list[str] = []
    for raw in (primary, fallback, *additional):
        model = str(raw or "").strip()
        if model and model not in candidates:
            candidates.append(model)
    if not candidates:
        raise ValueError("At least one Xingchi model must be configured.")
    return tuple(candidates)


def is_model_unavailable_error(error: BaseException) -> bool:
    """Only classify explicit model/access errors as eligible for model failover."""
    message = str(error or "")
    match = re.search(r"Responses HTTP (\d{3}):", message, re.IGNORECASE)
    if not match or int(match.group(1)) not in {400, 403, 404, 422}:
        return False
    body = message[match.end():].lower()
    markers = (
        "model_not_found",
        "model_not_supported",
        "model not found",
        "model is not supported",
        "model not supported",
        "not supported by any configured account",
        "unsupported model",
        "does not have access to model",
        "model access denied",
        "no access to model",
    )
    return any(marker in body for marker in markers)
