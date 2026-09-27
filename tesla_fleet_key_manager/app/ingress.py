"""Restrict the dashboard to Home Assistant Ingress.

The dashboard (port 8100) can generate and rotate the Tesla key, so it must
only be reachable through Ingress, where Home Assistant has already
authenticated the user. Ingress traffic always reaches the add-on from the
Supervisor at ``172.30.32.2``; the Home Assistant developer documentation
states that "only connections from 172.30.32.2 must be allowed" and that all
other addresses must be denied.

The check uses the TCP peer address only. It never trusts ``X-Forwarded-For``
or similar headers (uvicorn is started with ``--no-proxy-headers``), so a
client cannot talk its way in.

One exception: ``GET /api/health`` also answers loopback clients, i.e. the
container itself (``/healthcheck.sh``, used by the Docker HEALTHCHECK and by
``run.sh``). It only returns ``ok`` and reveals nothing about the key.
"""
from __future__ import annotations

import ipaddress
import logging
from collections.abc import Iterable

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

SUPERVISOR_INGRESS_IP = "172.30.32.2"
HEALTH_PATH = "/api/health"


def normalize_ip(value: str | None) -> str | None:
    """Return a canonical IP string (IPv4-mapped IPv6 unwrapped), or None."""
    if not value:
        return None
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def _is_local_health_check(scope: Scope, peer: str | None) -> bool:
    if scope["type"] != "http" or scope.get("path") != HEALTH_PATH:
        return False
    if scope.get("method") not in ("GET", "HEAD"):
        return False
    return peer is not None and ipaddress.ip_address(peer).is_loopback


class IngressOnlyMiddleware:
    """Reject every HTTP/WebSocket connection not coming from the Ingress proxy."""

    def __init__(self, app: ASGIApp, allowed_peers: Iterable[str] = (SUPERVISOR_INGRESS_IP,)):
        self.app = app
        self.allowed_peers = frozenset(normalize_ip(p) for p in allowed_peers) - {None}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            peer = normalize_ip(client[0]) if client else None
            if peer not in self.allowed_peers and not _is_local_health_check(scope, peer):
                logger.warning(
                    "Rejected dashboard request from %s: only Home Assistant Ingress is allowed",
                    peer or "<unknown>",
                )
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                response = PlainTextResponse("Forbidden", status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
