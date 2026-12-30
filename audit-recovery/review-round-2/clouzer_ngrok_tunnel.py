"""Stable ngrok tunnel for Clouzer's local OAuth callback listener.

Requires the optional pyngrok dependency and a reserved static domain from ngrok.
The domain is assigned by ngrok; users do not need to own or configure DNS.
"""
from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

log = logging.getLogger("clouzer.ngrok_tunnel")


def _validate_local_url(url: str) -> str:
    parsed = urlsplit(str(url or "").strip())
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username or parsed.password or parsed.query or parsed.fragment
        or parsed.path not in {"", "/"}
        or parsed.port is None or not 1 <= parsed.port <= 65535
    ):
        raise ValueError("ngrok target must be an HTTP loopback origin with a valid port.")
    return f"http://127.0.0.1:{parsed.port}"


def _validate_domain(domain: str) -> str:
    value = str(domain or "").strip().lower().rstrip(".")
    parsed = urlsplit("//" + value)
    if (
        not value or parsed.hostname != value or parsed.port is not None
        or not value or "." not in value or any(ch in value for ch in "/?#@")
    ):
        raise ValueError("NGROK_DOMAIN must be the exact reserved hostname from the ngrok dashboard.")
    return value


def _connect(local_url: str, token: str, domain: str) -> dict:
    try:
        from pyngrok import conf, ngrok
    except ImportError as exc:
        raise RuntimeError("pyngrok is not installed; add pyngrok to the bot requirements.") from exc
    configuration = conf.get_default()
    configuration.auth_token = token
    tunnel = ngrok.connect(
        addr=local_url,
        proto="http",
        domain=domain,
    )
    public_url = str(getattr(tunnel, "public_url", "") or "").rstrip("/")
    parsed = urlsplit(public_url)
    if parsed.scheme != "https" or parsed.hostname != domain:
        try:
            ngrok.disconnect(public_url)
        except Exception:
            pass
        raise RuntimeError("ngrok did not return the configured stable HTTPS domain.")
    log.warning("ngrok stable tunnel started at %s.", public_url)
    return {"url": public_url, "public_ready": True, "domain": domain}


async def start_ngrok_tunnel(local_url: str, token: str, domain: str) -> dict:
    """Start ngrok using the account's reserved static domain."""
    target = _validate_local_url(local_url)
    secret = str(token or "").strip()
    if len(secret) < 20:
        raise ValueError("NGROK_AUTHTOKEN is missing or invalid.")
    hostname = _validate_domain(domain)
    handle = await asyncio.to_thread(_connect, target, secret, hostname)
    try:
        from clouzer_cloudflare_tunnel import verify_public_health
        await verify_public_health(handle["url"])
    except Exception:
        await stop_ngrok_tunnel(handle)
        raise
    return handle


async def stop_ngrok_tunnel(handle: dict | None) -> None:
    if not isinstance(handle, dict):
        return
    public_url = str(handle.get("url") or "").strip()
    if not public_url:
        return

    def _disconnect() -> None:
        try:
            from pyngrok import ngrok
            ngrok.disconnect(public_url)
        except Exception:
            log.exception("Could not disconnect ngrok tunnel cleanly.")

    await asyncio.to_thread(_disconnect)
