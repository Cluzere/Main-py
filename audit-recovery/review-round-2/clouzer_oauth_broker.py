"""Outbound HTTPS polling bridge for the X Systems OAuth callback website.

The bot initiates every connection to the website. The website never connects to
the bot's container or its public allocation.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
from types import SimpleNamespace

import aiohttp

log = logging.getLogger("clouzer.oauth_broker")


def _config() -> tuple[str, str]:
    base = (os.getenv("OAUTH_PUBLIC_URL") or "").strip().rstrip("/")
    secret = (os.getenv("OAUTH_SHARED_SECRET") or "").strip()
    if not base or not base.startswith("https://"):
        raise RuntimeError("OAUTH_PUBLIC_URL must be an HTTPS origin.")
    if not secret or len(secret) < 32:
        raise RuntimeError("OAUTH_SHARED_SECRET must contain at least 32 characters.")
    return base, secret


async def _process_event(event: dict, oauth_app) -> bool:
    event_type = event.get("provider")
    payload = event.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("OAuth broker event payload is invalid.")

    if event_type == "box":
        from clouzer_box_oauth import process_box_broker_callback
        await process_box_broker_callback(
            str(payload.get("code") or ""),
            str(payload.get("state") or ""),
        )
        return True

    if event_type == "github":
        from clouzer_github_app import _github_callback
        query = {
            "state": str(payload.get("state") or ""),
            "installation_id": str(payload.get("installation_id") or ""),
            "setup_action": str(payload.get("setup_action") or ""),
        }
        # Reuse the exact existing GitHub state validation, App-authenticated
        # installation lookup, and local installation-store write path.
        response = await _github_callback(SimpleNamespace(query=query, app=oauth_app))
        if getattr(response, "status", 500) >= 500:
            raise aiohttp.ClientError("GitHub callback processing failed transiently.")
        if getattr(response, "status", 400) >= 400:
            log.warning("Rejected invalid or expired GitHub OAuth callback event.")
        return True

    raise ValueError("Unsupported OAuth broker provider.")


async def run_oauth_broker(oauth_app) -> None:
    try:
        base, secret = _config()
    except RuntimeError as exc:
        log.warning("OAuth HTTPS broker disabled: %s", exc)
        return

    # Hosted bot and public broker may share a provider/network path with
    # variable cold-start latency. Give connection establishment a realistic
    # window, then back off instead of hammering an unreachable broker.
    timeout = aiohttp.ClientTimeout(total=40, connect=20, sock_connect=20, sock_read=15)
    headers = {"X-Clouzer-OAuth-Secret": secret, "Accept": "application/json"}
    poll_url = base + "/api/oauth/poll"
    ack_url = base + "/api/oauth/ack"
    log.warning("OAuth HTTPS broker polling enabled for %s.", base)
    retry_delay = 5.0
    max_retry_delay = 60.0

    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        while True:
            try:
                async with session.get(poll_url, params={"limit": "10"}) as response:
                    if response.status == 204:
                        retry_delay = 5.0
                        await asyncio.sleep(2)
                        continue
                    if response.status != 200:
                        log.warning(
                            "OAuth broker poll returned HTTP %s; retrying in %.0fs.",
                            response.status, retry_delay,
                        )
                        await asyncio.sleep(retry_delay)
                        retry_delay = min(max_retry_delay, retry_delay * 2)
                        continue
                    data = await response.json(content_type=None)
                    events = data.get("events", []) if isinstance(data, dict) else []
                    if not isinstance(events, list):
                        raise ValueError("OAuth broker returned an invalid event list.")
                    retry_delay = 5.0

                for event in events:
                    if not isinstance(event, dict) or not str(event.get("id", "")).isdigit():
                        continue
                    event_id = str(event["id"])
                    try:
                        processed = await _process_event(event, oauth_app)
                        if not processed:
                            log.error("OAuth event %s was not processed; it will remain queued.", event_id)
                            continue
                    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                        log.exception("Transient OAuth event processing failure; event %s will retry.", event_id)
                        continue
                    except Exception:
                        # The callback page only confirms queueing. Do not delete an
                        # event when token exchange or persistence has failed.
                        log.exception("OAuth event %s processing failed; event retained for retry.", event_id)
                        continue
                    try:
                        async with session.post(ack_url, json={"id": event_id}) as ack:
                            if ack.status not in {200, 204, 404}:
                                log.error("OAuth broker acknowledgement failed (HTTP %s).", ack.status)
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        log.exception("OAuth event %s processed but acknowledgement failed; it may be redelivered.", event_id)
                if not events:
                    await asyncio.sleep(2)
            except asyncio.CancelledError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                log.warning(
                    "OAuth HTTPS broker polling failed (%s); retrying in %.0fs.",
                    type(exc).__name__, retry_delay, exc_info=True,
                )
                await asyncio.sleep(retry_delay)
                retry_delay = min(max_retry_delay, retry_delay * 2)
