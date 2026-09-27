"""Server-side check of the public key URL, hardened against SSRF.

The dashboard asks the add-on to fetch ``https://<domain><WELL_KNOWN_PATH>``
and compare it with the local public key. Because the request is made from
inside the Home Assistant network, the domain is treated as hostile input:

* it must be a plain public DNS name (IDNA-normalised): no scheme other than
  HTTPS, no user-info, no port other than 443, no path, query or fragment and
  no IP literal;
* every address it resolves to must be globally routable (no loopback,
  private, link-local, CGNAT, multicast, reserved, NAT64/6to4/Teredo wrapping a
  non-public IPv4...);
* the connection is pinned to the address that was validated (the TLS
  certificate is still verified against the domain via SNI), so a second DNS
  answer cannot redirect it (DNS rebinding);
* no redirects, no environment proxies, bounded time and response size;
* callers only get a short reason code, never exception details.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
import idna

from constants import WELL_KNOWN_PATH

logger = logging.getLogger(__name__)

HTTPS_PORT = 443
MAX_INPUT_LENGTH = 300
MAX_BODY_BYTES = 16 * 1024
DNS_TIMEOUT = 5.0
HTTP_TIMEOUT = httpx.Timeout(8.0, connect=5.0)
TOTAL_TIMEOUT = 15.0
USER_AGENT = "TeslaFleetKeyManager-selfcheck"

_LABEL_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".arpa", ".home", ".lan", ".test")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")

Resolver = Callable[[str, int], Awaitable[list[str]]]


class DomainCheckError(Exception):
    """A check that stopped early; ``reason`` is safe to return to the UI."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class CheckResult:
    ok: bool
    reason: str
    url: str
    status_code: int | None = None

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "url": self.url,
            "status_code": self.status_code,
        }


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------
def normalize_domain(raw: object) -> str:
    """Return the ASCII (IDNA) host name, or raise ``DomainCheckError('invalid_domain')``."""
    if not isinstance(raw, str):
        raise DomainCheckError("invalid_domain")
    value = raw.strip()
    if not value or len(value) > MAX_INPUT_LENGTH:
        raise DomainCheckError("invalid_domain")
    if any(ch.isspace() or ord(ch) < 0x20 or ch in "\\%" for ch in value):
        raise DomainCheckError("invalid_domain")

    if "://" in value:
        parts = urlsplit(value)
        if parts.scheme.lower() != "https":
            raise DomainCheckError("invalid_domain")
        if "@" in parts.netloc or parts.query or parts.fragment or "?" in value or "#" in value:
            raise DomainCheckError("invalid_domain")
        if parts.path not in ("", "/"):
            raise DomainCheckError("invalid_domain")
        try:
            port = parts.port
        except ValueError:
            raise DomainCheckError("invalid_domain") from None
        if port not in (None, HTTPS_PORT):
            raise DomainCheckError("invalid_domain")
        host = parts.hostname or ""
        if parts.netloc.startswith("["):
            raise DomainCheckError("invalid_domain")
    else:
        host = value[:-1] if value.endswith("/") else value
        if any(ch in host for ch in "/?#@:[]"):
            raise DomainCheckError("invalid_domain")

    host = host.rstrip(".").lower()
    if not host:
        raise DomainCheckError("invalid_domain")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise DomainCheckError("invalid_domain")  # IP literals are never accepted

    try:
        ascii_host = idna.encode(host, uts46=True).decode("ascii")
    except (idna.IDNAError, UnicodeError):
        raise DomainCheckError("invalid_domain") from None

    if ascii_host == "localhost" or ascii_host.endswith(_BLOCKED_SUFFIXES):
        raise DomainCheckError("forbidden_address")
    labels = ascii_host.split(".")
    if len(ascii_host) > 253 or len(labels) < 2:
        raise DomainCheckError("invalid_domain")
    if not all(_LABEL_RE.match(label) for label in labels) or labels[-1].isdigit():
        raise DomainCheckError("invalid_domain")
    return ascii_host


def is_public_ip(value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for globally routable unicast addresses."""
    try:
        ip = ipaddress.ip_address(value) if isinstance(value, str) else value
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.scope_id:
            return False
        embedded = ip.ipv4_mapped or ip.sixtofour
        if ip.teredo:
            return False
        if ip in _NAT64 or ip in _NAT64_LOCAL:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public_ip(embedded)
    return bool(
        ip.is_global
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_unspecified
        and not ip.is_private
    )


# ---------------------------------------------------------------------------
# DNS
# ---------------------------------------------------------------------------
async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await asyncio.wait_for(
        loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP),
        timeout=DNS_TIMEOUT,
    )
    return [info[4][0] for info in infos]


# Overridable in tests; production always uses the system resolver.
_resolve: Resolver = system_resolver
_transport: httpx.AsyncBaseTransport | None = None


async def resolve_public_addresses(host: str) -> list[str]:
    """Resolve ``host`` once; fail unless *every* answer is a public address."""
    try:
        answers = await _resolve(host, HTTPS_PORT)
    except (TimeoutError, OSError, UnicodeError):
        raise DomainCheckError("dns_error") from None
    addresses = list(dict.fromkeys(a.split("%", 1)[0] for a in answers))
    if not addresses:
        raise DomainCheckError("dns_error")
    if not all(is_public_ip(a) for a in addresses):
        raise DomainCheckError("forbidden_address")
    return addresses


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=_transport,
        trust_env=False,  # never go through HTTP(S)_PROXY from the environment
        follow_redirects=False,
        timeout=HTTP_TIMEOUT,
        verify=True,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
    )


async def _fetch(host: str, address: str) -> tuple[int, bytes | None]:
    """GET the well-known path on the *validated* address, with SNI/Host = ``host``."""
    url = httpx.URL(scheme="https", host=address, port=HTTPS_PORT, path=WELL_KNOWN_PATH)
    async with make_client() as client:
        async with client.stream(
            "GET",
            url,
            headers={"Host": host},
            extensions={"sni_hostname": host},
        ) as resp:
            if resp.status_code != 200:
                return resp.status_code, None
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_BODY_BYTES:
                    raise DomainCheckError("too_large")
            return resp.status_code, bytes(body)


async def check_public_key(raw_domain: object, expected_pem: bytes) -> CheckResult:
    """Fetch the public URL for ``raw_domain`` and compare it with ``expected_pem``."""
    try:
        host = normalize_domain(raw_domain)
    except DomainCheckError as err:
        return CheckResult(ok=False, reason=err.reason, url="")

    url = f"https://{host}{WELL_KNOWN_PATH}"
    status: int | None = None
    try:
        addresses = await resolve_public_addresses(host)
        status, body = await asyncio.wait_for(_fetch(host, addresses[0]), TOTAL_TIMEOUT)
    except DomainCheckError as err:
        logger.warning("Public URL check for %s stopped: %s", host, err.reason)
        return CheckResult(ok=False, reason=err.reason, url=url, status_code=status)
    except (TimeoutError, httpx.TimeoutException):
        logger.warning("Public URL check for %s timed out", host)
        return CheckResult(ok=False, reason="timeout", url=url)
    except httpx.HTTPError as exc:
        logger.warning("Public URL check for %s failed: %s", host, type(exc).__name__)
        return CheckResult(ok=False, reason="unreachable", url=url)

    if 300 <= status < 400:
        return CheckResult(ok=False, reason="redirect", url=url, status_code=status)
    if status != 200 or body is None:
        return CheckResult(ok=False, reason="unreachable", url=url, status_code=status)
    if body.strip() == expected_pem.strip():
        return CheckResult(ok=True, reason="match", url=url, status_code=status)
    return CheckResult(ok=False, reason="wrong_content", url=url, status_code=status)
