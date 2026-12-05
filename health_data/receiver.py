"""
health_data/receiver.py

Owner, 2026-12-01 (Tailscale): the endpoint his phone's Health Auto Export posts to. One route, POST /health, a bearer token compared in
constant time, a body size limit, JSON only. It binds to this PC's Tailscale address only (100.64.0.0/10), so it is reachable from his own
devices on his tailnet and never from the internet or the home network; with no Tailscale address it does not start.

Owner, 2026-12-05 ("if the export only home would mean no need for tailscale, then let's do that"): with no Tailscale address it binds to
this PC's home-network address instead (a private IPv4: 192.168/16, 10/8, 172.16/12), so the phone's export arrives only while it is on the
same Wi-Fi. Never 0.0.0.0, never a public address. The token still guards it; on the home network it travels unencrypted (plain HTTP).

The token lives in data/health_token.txt (gitignored), made on first start; `cli health-token` shows it to the owner to paste into the app.
Never logged.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import secrets
import subprocess
from pathlib import Path
from typing import Awaitable, Callable

from aiohttp import web

from chaster.access_log import SAFE_HANDLER_ARGS

logger = logging.getLogger("ai_coach_keyholder.health_data")

__all__ = ["HealthReceiver", "tailscale_ipv4", "lan_ipv4", "health_host", "ensure_token", "PATH", "PORT", "MAX_BODY"]

PATH = "/health"
PORT = 8790
MAX_BODY = 8 * 1024 * 1024
TAILNET = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_EXE = (r"C:\Program Files\Tailscale\tailscale.exe", "tailscale")


def tailscale_ipv4(run=subprocess.run) -> str | None:
    """This PC's Tailscale IPv4, or None (not installed, not logged in, or not a tailnet address)."""
    for exe in TAILSCALE_EXE:
        try:
            out = run([exe, "ip", "-4"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in (out.stdout or "").split():
            try:
                if ipaddress.ip_address(line.strip()) in TAILNET:
                    return line.strip()
            except ValueError:
                continue
    return None


HOME_NETWORKS = tuple(ipaddress.ip_network(n) for n in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12"))


def _home(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in n for n in HOME_NETWORKS)


def lan_ipv4(probe=None) -> str | None:
    """This PC's home-network IPv4 (the address its default route leaves from), or None when it is not a private address. A UDP
    "connect" sends nothing; it only picks the interface."""
    import socket
    try:
        if probe is not None:
            address = probe()
        else:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))          # TEST-NET-1: never reached, nothing is sent
                address = s.getsockname()[0]
    except OSError:
        return None
    return address if _home(address) else None


def health_host(run=subprocess.run, probe=None) -> tuple[str, str] | None:
    """(address, "tailnet" | "home network"): Tailscale first, else the home network; None when neither exists."""
    tail = tailscale_ipv4(run=run)
    if tail is not None:
        return tail, "tailnet"
    home = lan_ipv4(probe)
    return (home, "home network") if home is not None else None


def ensure_token(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
    token = secrets.token_urlsafe(32)
    path.write_text(token, encoding="utf-8")
    return token


class HealthReceiver:
    def __init__(self, *, bind_host: str, token: str, on_payload: Callable[[dict], Awaitable[dict]], port: int = PORT) -> None:
        if ipaddress.ip_address(bind_host) not in TAILNET and not _home(bind_host) and bind_host != "127.0.0.1":
            raise ValueError("the health receiver binds to a Tailscale or home-network address (or localhost in tests) only")
        self._host, self._port, self._token, self._on_payload = bind_host, port, token, on_payload
        self._runner: web.AppRunner | None = None

    def build_app(self) -> web.Application:
        app = web.Application(handler_args=SAFE_HANDLER_ARGS, client_max_size=MAX_BODY)
        app.router.add_post(PATH, self._handle)
        return app

    async def start(self) -> None:
        runner = web.AppRunner(self.build_app())
        await runner.setup()
        await web.TCPSite(runner, self._host, self._port).start()
        self._runner = runner
        where = "tailnet only" if ipaddress.ip_address(self._host) in TAILNET else "home network only"
        logger.info("Health receiver listening on %s:%s%s (%s).", self._host, self._port, PATH, where)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def _authorized(self, request: web.Request) -> bool:
        header = request.headers.get("Authorization", "")
        given = header[7:].strip() if header.lower().startswith("bearer ") else ""
        return bool(given) and hmac.compare_digest(given.encode("utf-8"), self._token.encode("utf-8"))

    async def _handle(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            logger.warning("A health post was refused: missing or wrong token.")
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            body = await request.read()
        except web.HTTPRequestEntityTooLarge:
            # Live, 2026-12-05: unsummarized exports with every metric selected went over MAX_BODY and were answered "not JSON".
            logger.warning("A health post was too large (over %d MB): select only Sleep Analysis, or keep Summarize Data on.", MAX_BODY // 2**20)
            return web.json_response({"error": "too large: export only Sleep Analysis"}, status=413)
        except Exception:
            return web.json_response({"error": "unreadable body"}, status=400)
        try:
            import json
            payload = json.loads(body.decode("utf-8-sig"))
        except Exception:
            # Live, 2026-12-05 10:14: posts refused as "not JSON" with nothing to go on. The shape only, never the content.
            first = body[:1]
            kind = ("empty" if not body else "gzip" if body[:2] == b"\x1f\x8b" else "zip" if body[:2] == b"PK" else
                    "text starting with a letter" if first.isalpha() else f"starting with {first!r}")
            logger.warning("A health post was not JSON: content type %s, %d bytes, %s.",
                           (request.content_type or "none")[:60], len(body), kind)
            return web.json_response({"error": "not JSON"}, status=400)
        try:
            counts = await self._on_payload(payload)
        except Exception:
            logger.exception("A health post could not be stored.")
            return web.json_response({"error": "not stored"}, status=500)
        return web.json_response(counts)
