"""HTTPS front door for the existing CLOUZER OAuth listener.

The website does not store OAuth state, tokens, or installation records.
It forwards a small allowlist of routes to the bot's existing aiohttp listener.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit, urlunsplit

import requests
from flask import Flask, Response, jsonify, request

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

_ALLOWED_METHODS = {"GET", "POST", "HEAD", "OPTIONS"}
_RESPONSE_HEADERS = {
    "Cache-Control",
    "Content-Type",
    "Content-Security-Policy",
    "Location",
    "Pragma",
    "Referrer-Policy",
    "Set-Cookie",
    "X-Content-Type-Options",
    "Allow",
}
_SESSION = requests.Session()


def _upstream_base() -> str:
    raw = (os.getenv("CLOUZER_UPSTREAM_URL") or "").strip()
    if not raw:
        raise RuntimeError("CLOUZER_UPSTREAM_URL is not configured.")
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError("CLOUZER_UPSTREAM_URL must be an HTTP(S) origin only.")
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", "")).rstrip("/")


def _allowed_path(path: str) -> bool:
    return (
        path in {"/health", "/login", "/callback", "/github/callback"}
        or path.startswith("/clipboard/")
    )


@app.get("/")
def index():
    return jsonify({
        "service": "clouzer-oauth-https-front",
        "status": "online",
        "upstream_configured": bool((os.getenv("CLOUZER_UPSTREAM_URL") or "").strip()),
    })


@app.route("/<path:path>", methods=sorted(_ALLOWED_METHODS))
def forward(path: str):
    target_path = "/" + path
    if not _allowed_path(target_path):
        return Response("Not found.", status=404, content_type="text/plain")
    try:
        upstream = _upstream_base()
    except RuntimeError:
        return Response("OAuth front door is not configured.", status=503,
                        content_type="text/plain")

    target = upstream + target_path
    if request.query_string:
        target += "?" + request.query_string.decode("latin-1")

    headers = {}
    for name in ("Accept", "Content-Type", "User-Agent"):
        value = request.headers.get(name)
        if value:
            headers[name] = value

    try:
        upstream_response = _SESSION.request(
            method=request.method,
            url=target,
            headers=headers,
            data=request.get_data(cache=False) if request.method not in {"GET", "HEAD"} else None,
            timeout=(4, 25),
            allow_redirects=False,
        )
    except requests.Timeout:
        return Response("OAuth backend timed out. Retry the action from Discord.",
                        status=504, content_type="text/plain")
    except requests.RequestException:
        app.logger.warning("OAuth backend is unreachable.", exc_info=True)
        return Response("OAuth backend is temporarily unreachable.",
                        status=502, content_type="text/plain")

    response_headers = {
        key: value for key, value in upstream_response.headers.items()
        if key in _RESPONSE_HEADERS
    }
    return Response(
        upstream_response.content,
        status=upstream_response.status_code,
        headers=response_headers,
    )
