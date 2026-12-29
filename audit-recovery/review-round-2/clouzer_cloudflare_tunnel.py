"""Opt-in Cloudflare Quick Tunnel smoke test for the bot's local OAuth listener.

This is a connectivity diagnostic only. Quick Tunnel hostnames are ephemeral and
must not be treated as stable OAuth redirect URLs.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import re
import socket
import subprocess
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("clouzer.cloudflare_tunnel")

_QUICK_TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
_DOWNLOAD_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/"
    "cloudflared-linux-{arch}"
)


def validate_local_http_url(url: str) -> str:
    """Accept only a plain-HTTP loopback origin, never a public upstream."""
    parsed = urlsplit(str(url or "").strip())
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("Cloudflare smoke tunnel target must be an HTTP loopback origin.")
    if parsed.port is None or not 1 <= parsed.port <= 65535:
        raise ValueError("Cloudflare smoke tunnel target must include a valid port.")
    return f"http://127.0.0.1:{parsed.port}"


def _cloudflared_path() -> Path:
    configured = (os.getenv("CLOUDFLARED_BIN") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parent / ".cloudflared" / "cloudflared"


def _ensure_cloudflared() -> Path:
    binary = _cloudflared_path()
    custom_binary = bool((os.getenv("CLOUDFLARED_BIN") or "").strip())
    if not binary.is_file():
        if custom_binary:
            raise FileNotFoundError("CLOUDFLARED_BIN does not point to a file.")
        machine = platform.machine().lower()
        arch = (
            "amd64" if machine in {"x86_64", "amd64"}
            else "arm64" if machine in {"aarch64", "arm64"}
            else None
        )
        if not arch:
            raise RuntimeError(f"Unsupported cloudflared CPU architecture: {machine}")
        binary.parent.mkdir(parents=True, exist_ok=True)
        temporary = binary.with_name(binary.name + ".download")
        try:
            urllib.request.urlretrieve(_DOWNLOAD_URL.format(arch=arch), temporary)
            os.chmod(temporary, 0o755)
            os.replace(temporary, binary)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
    elif not custom_binary:
        try:
            os.chmod(binary, 0o755)
        except OSError:
            pass

    try:
        version = subprocess.run(
            [str(binary), "version"],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("cloudflared binary could not be executed.") from exc
    if "cloudflared version" not in (version.stdout + version.stderr).lower():
        raise RuntimeError("Downloaded executable did not identify itself as cloudflared.")
    return binary


async def _read_tunnel_output(process: asyncio.subprocess.Process, ready: asyncio.Event, state: dict) -> None:
    stream = process.stdout
    if stream is None:
        return
    while True:
        line = await stream.readline()
        if not line:
            return
        message = line.decode("utf-8", errors="replace").strip()
        if message:
            log.info("[CLOUDFLARED] %s", message[:700])
        match = _QUICK_TUNNEL_RE.search(message)
        if match and not ready.is_set():
            state["url"] = match.group(0)
            ready.set()


def _probe_public_health_once(url: str, timeout: float = 5.0) -> tuple[bool, str]:
    """Verify public DNS and the actual OAuth listener health endpoint."""
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    try:
        socket.getaddrinfo(hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        return False, f"DNS lookup failed ({type(exc).__name__})"
    request = urllib.request.Request(url.rstrip("/") + "/health", headers={"Accept": "application/json", "User-Agent": "Clouzer-OAuth-Tunnel-Health/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return False, f"HTTP /health returned {response.status}"
            payload = json.loads(response.read(16 * 1024).decode("utf-8"))
            if not isinstance(payload, dict) or payload.get("service") != "clouzer-box-oauth" or payload.get("status") != "ok":
                return False, "HTTP /health returned an unexpected payload"
            return True, "DNS and HTTP /health verified"
    except Exception as exc:
        return False, f"HTTP /health probe failed ({type(exc).__name__})"


async def verify_public_health(url: str, *, timeout: float = 45.0, interval: float = 2.5) -> None:
    """Wait for public DNS and HTTPS ingress to reach this bot's OAuth listener."""
    origin = validate_public_https_url(url)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(1.0, timeout)
    last_reason = "probe not started"
    while loop.time() < deadline:
        ok, reason = await asyncio.to_thread(_probe_public_health_once, origin)
        if ok:
            log.warning("Cloudflare public readiness verified at %s (/health).", origin)
            return
        last_reason = reason
        await asyncio.sleep(min(interval, max(0.0, deadline - loop.time())))
    raise TimeoutError(f"Cloudflare hostname was created but public readiness failed after {timeout:.0f}s: {last_reason}.")

def validate_public_https_url(url: str) -> str:
    parsed = urlsplit(str(url or "").strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("Named Cloudflare Tunnel URL must be an HTTPS origin.")
    return f"https://{parsed.netloc}"


async def _read_named_tunnel_output(
    process: asyncio.subprocess.Process, ready: asyncio.Event
) -> None:
    stream = process.stdout
    if stream is None:
        return
    while True:
        line = await stream.readline()
        if not line:
            return
        message = line.decode("utf-8", errors="replace").strip()
        if message:
            log.info("[CLOUDFLARED] %s", message[:700])
        lowered = message.lower()
        if "registered tunnel connection" in lowered or "connection registered" in lowered:
            ready.set()


async def start_named_tunnel(local_url: str, public_url: str, token: str) -> dict:
    """Run a persistent named Cloudflare Tunnel with a stable public hostname."""
    target = validate_local_http_url(local_url)
    origin = validate_public_https_url(public_url)
    secret = str(token or "").strip()
    if len(secret) < 20:
        raise ValueError("CLOUDFLARE_TUNNEL_TOKEN is missing or invalid.")
    binary = await asyncio.to_thread(_ensure_cloudflared)
    process = await asyncio.create_subprocess_exec(
        str(binary), "tunnel", "--no-autoupdate", "run", "--token", secret,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    ready = asyncio.Event()
    reader_task = asyncio.create_task(
        _read_named_tunnel_output(process, ready),
        name="clouzer-cloudflared-named-output",
    )
    try:
        deadline = asyncio.get_running_loop().time() + 60
        while not ready.is_set():
            if process.returncode is not None:
                raise RuntimeError(
                    f"cloudflared named tunnel exited before connecting (code {process.returncode})."
                )
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("Named Cloudflare Tunnel did not register a connection within 60 seconds.")
            await asyncio.sleep(0.25)
        await verify_public_health(origin)
        log.warning("Cloudflare named Tunnel connected and publicly healthy at %s.", origin)
        return {"process": process, "reader_task": reader_task, "url": origin}
    except BaseException:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=8)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        reader_task.cancel()
        await asyncio.gather(reader_task, return_exceptions=True)
        raise


async def start_quick_tunnel(local_url: str) -> dict:
    """Start an ephemeral Quick Tunnel and return its process handle and URL."""
    target = validate_local_http_url(local_url)
    binary = await asyncio.to_thread(_ensure_cloudflared)
    process = await asyncio.create_subprocess_exec(
        str(binary),
        "tunnel",
        "--no-autoupdate",
        "--protocol",
        "http2",
        "--url",
        target,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    ready = asyncio.Event()
    state: dict = {}
    reader_task = asyncio.create_task(
        _read_tunnel_output(process, ready, state),
        name="clouzer-cloudflared-output",
    )
    try:
        deadline = asyncio.get_running_loop().time() + 60
        while not ready.is_set():
            if process.returncode is not None:
                raise RuntimeError(
                    f"cloudflared exited before creating a Quick Tunnel (code {process.returncode})."
                )
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("cloudflared did not publish a Quick Tunnel URL within 60 seconds.")
            await asyncio.sleep(0.25)
        url = str(state.get("url") or "")
        log.warning(
            "Cloudflare Quick Tunnel candidate created: %s/health (temporary; public readiness pending).",
            url,
        )
        try:
            await verify_public_health(url)
        except TimeoutError as exc:
            # Keep the candidate alive so it can be tested from an external network.
            # Do not mark OAuth active: the caller checks public_ready before publishing URLs.
            log.error(
                "Cloudflare Quick Tunnel candidate is not publicly verified; keeping it alive for external testing: %s",
                exc,
            )
            return {
                "process": process,
                "reader_task": reader_task,
                "url": url,
                "public_ready": False,
            }
        log.warning(
            "Cloudflare Quick Tunnel is publicly healthy at %s; this hostname is temporary.",
            url,
        )
        return {
            "process": process,
            "reader_task": reader_task,
            "url": url,
            "public_ready": True,
        }
    except BaseException:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=8)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        reader_task.cancel()
        await asyncio.gather(reader_task, return_exceptions=True)
        raise


async def stop_quick_tunnel(handle: dict | None) -> None:
    if not isinstance(handle, dict):
        return
    process = handle.get("process")
    reader_task = handle.get("reader_task")
    if process is not None and process.returncode is None:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=8)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
    if reader_task is not None and not reader_task.done():
        reader_task.cancel()
        await asyncio.gather(reader_task, return_exceptions=True)
