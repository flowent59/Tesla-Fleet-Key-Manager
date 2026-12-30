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
import json
import logging
import re
import socket
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

import dns.asyncresolver
import dns.exception
import dns.resolver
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


def normalize_dns_server(raw: object) -> str:
    """IP address of a DNS server chosen by the user, possibly on the LAN; "" = automatic."""
    value = raw.strip() if isinstance(raw, str) else None
    if value == "":
        return ""
    try:
        ip = ipaddress.ip_address(value or "invalid")
    except ValueError:
        raise DomainCheckError("invalid_dns_server") from None
    if (ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local
            or ip == ipaddress.IPv4Address("255.255.255.255")):
        raise DomainCheckError("invalid_dns_server")
    return str(ip)


async def query_dns_server(server: str, host: str) -> list[str]:
    """Addresses that ``server`` gives for ``host`` (port 53), IPv4 first.

    ``DomainCheckError('dns_server_unreachable')``: no usable answer from this server.
    """
    resolver = dns.asyncresolver.Resolver(configure=False)  # nothing from resolv.conf
    resolver.nameservers = [server]
    resolver.lifetime = DNS_TIMEOUT
    answers = await asyncio.gather(
        *(resolver.resolve(f"{host}.", record, raise_on_no_answer=False, search=False)
          for record in _DNS_TYPES), return_exceptions=True)
    addresses: list[str] = []
    errors = []
    for answer in answers:
        if isinstance(answer, dns.resolver.NXDOMAIN):
            continue
        if isinstance(answer, (dns.exception.DNSException, OSError)):
            errors.append(answer)
        elif isinstance(answer, BaseException):
            raise answer
        else:
            addresses += [record.address for record in answer.rrset or ()]
    if errors and not addresses:
        logger.info("The chosen DNS server did not answer (%s)", type(errors[0]).__name__)
        raise DomainCheckError("dns_server_unreachable")
    return addresses


# Overridable in tests; production always uses the system resolver, the
# default transport and the system certificate store.
_resolve: Resolver = system_resolver
_query_dns_server: Callable[[str, str], Awaitable[list[str]]] = query_dns_server
_transport: httpx.AsyncBaseTransport | None = None
_verify: ssl.SSLContext | bool = True


async def resolve_public_addresses(host: str, dns_server: str = "") -> list[str]:
    """Resolve ``host`` once; fail unless *every* answer is a public address.

    ``dns_server``: ask this server instead of the system resolver.
    """
    try:
        answers = await (_query_dns_server(dns_server, host) if dns_server
                         else _resolve(host, HTTPS_PORT))
    except (TimeoutError, OSError, UnicodeError):
        raise DomainCheckError("dns_error") from None
    addresses = list(dict.fromkeys(a.split("%", 1)[0] for a in answers))
    if not addresses:
        raise DomainCheckError("dns_error")
    if not all(is_public_ip(a) for a in addresses):
        raise DomainCheckError("forbidden_address")
    return addresses


async def is_split_horizon(host: str) -> bool:
    """Does the system resolver give a private address for ``host``?"""
    try:
        await resolve_public_addresses(host)
    except DomainCheckError as err:
        return err.reason == "forbidden_address"
    return False


# Public resolvers (DNS over HTTPS, JSON), contacted by address. Used only when the
# DNS in use answers a private address: they see the domain, which is public anyway.
PUBLIC_RESOLVERS = ("https://1.1.1.1/dns-query", "https://8.8.8.8/resolve")
PUBLIC_DNS_TIMEOUT = 4.0
_DNS_TYPES = {"A": 1, "AAAA": 28}


async def resolve_with_public_dns(host: str) -> list[str]:
    """Addresses that the Internet sees for ``host``, IPv4 first.

    ``DomainCheckError``: ``dns_unavailable`` (no resolver answered), ``dns_error``
    (no such record) or ``forbidden_address`` (not public there either).
    """
    for url in PUBLIC_RESOLVERS:
        try:
            async with asyncio.timeout(PUBLIC_DNS_TIMEOUT), make_client() as client:
                answers = [a for name in _DNS_TYPES for a in await _query(client, url, host, name)]
        except (httpx.HTTPError, OSError, TimeoutError, ValueError) as exc:
            logger.debug("Public DNS lookup failed (%s)", type(exc).__name__)
            continue
        if not answers:
            raise DomainCheckError("dns_error")
        if not all(is_public_ip(a) for a in answers):
            raise DomainCheckError("forbidden_address")
        return answers
    raise DomainCheckError("dns_unavailable")


async def _query(client: httpx.AsyncClient, url: str, host: str, record: str) -> list[str]:
    async with client.stream("GET", url, params={"name": host, "type": record},
                             headers={"Accept": "application/dns-json"}) as resp:
        body = bytearray()
        async for chunk in resp.aiter_bytes():
            body.extend(chunk)
            if len(body) > MAX_BODY_BYTES:
                raise ValueError("answer too large")
    data = json.loads(bytes(body)) if resp.status_code == 200 else None
    # 0 = NOERROR, 3 = NXDOMAIN; anything else is not an answer about the domain.
    if not isinstance(data, dict) or data.get("Status") not in (0, 3):
        raise ValueError("unexpected answer")
    records = data.get("Answer") or []
    if not isinstance(records, list):
        raise ValueError("unexpected answer")
    return [str(r.get("data")) for r in records
            if isinstance(r, dict) and r.get("type") == _DNS_TYPES[record]]


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=_transport,
        trust_env=False,  # never go through HTTP(S)_PROXY from the environment
        follow_redirects=False,
        timeout=HTTP_TIMEOUT,
        verify=_verify,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
    )


@dataclass
class TlsInfo:
    """Certificate of the TLS connection that served the response (verified)."""

    not_after: str | None = None  # ISO date
    days_left: int | None = None
    issuer: str | None = None
    version: str | None = None  # e.g. TLSv1.3


@dataclass
class FetchResult:
    status: int
    body: bytes | None = None  # read only for a 200 response
    content_type: str | None = None
    location: str | None = None  # scheme://host of a redirect target, nothing more
    via_cloudflare: bool = False
    tls: TlsInfo | None = None


_SAFE_HEADER_RE = re.compile(r"[^A-Za-z0-9!#$%&'*+.^_`|~/=;: -]")


def _safe_header(value: str | None, limit: int = 100) -> str | None:
    """A header value from a remote server, reduced to harmless printable text."""
    if value is None:
        return None
    return _SAFE_HEADER_RE.sub("", value)[:limit].strip() or None


def _safe_location(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parts = urlsplit(value.strip())
        host = parts.hostname
    except ValueError:
        return None
    if not host:
        return "(relative)"
    scheme = parts.scheme.lower() if parts.scheme in ("http", "https") else "?"
    return _safe_header(f"{scheme}://{host}")


def _tls_info(response: httpx.Response) -> TlsInfo | None:
    stream = response.extensions.get("network_stream")
    ssl_object = stream.get_extra_info("ssl_object") if stream is not None else None
    if ssl_object is None:
        return None
    info = TlsInfo(version=ssl_object.version())
    cert = ssl_object.getpeercert() or {}
    if cert.get("notAfter"):
        expires = datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), UTC)
        info.not_after = expires.date().isoformat()
        info.days_left = (expires - datetime.now(UTC)).days
    issuer = dict(item for rdn in cert.get("issuer", ()) for item in rdn)
    info.issuer = _safe_header(issuer.get("organizationName") or issuer.get("commonName"))
    return info


async def fetch_public_key(host: str, address: str,
                           path: str = WELL_KNOWN_PATH) -> FetchResult:
    """GET ``path`` (the well-known one) on the *validated* address, with SNI/Host = ``host``.

    The body is read (at most ``MAX_BODY_BYTES``) only for a 200 response.
    Transport errors propagate; ``classify_transport_error`` names them.
    """
    url = httpx.URL(scheme="https", host=address, port=HTTPS_PORT, path=path)
    async with make_client() as client:
        async with client.stream(
            "GET",
            url,
            headers={"Host": host},
            extensions={"sni_hostname": host},
        ) as resp:
            result = FetchResult(
                status=resp.status_code,
                content_type=_safe_header(resp.headers.get("content-type")),
                location=_safe_location(resp.headers.get("location")),
                via_cloudflare=(
                    "cf-ray" in resp.headers
                    or resp.headers.get("server", "").lower() == "cloudflare"
                ),
                tls=_tls_info(resp),
            )
            if resp.status_code != 200:
                return result
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_BODY_BYTES:
                    raise DomainCheckError("too_large")
            result.body = bytes(body)
            return result


MAX_ADDRESSES_TRIED = 2


def addresses_to_try(addresses: list[str]) -> list[str]:
    """First address, then one of the other family (e.g. IPv6 announced but not routed)."""
    first = addresses[0]
    other = [a for a in addresses[1:] if (":" in a) != (":" in first)]
    return [first, *other, *(a for a in addresses[1:] if a not in other)][:MAX_ADDRESSES_TRIED]


async def fetch_from_any(host: str, addresses: list[str]) -> tuple[FetchResult, str]:
    """``fetch_public_key`` on the first address that accepts a connection."""
    candidates = addresses_to_try(addresses)
    for address in candidates[:-1]:
        try:
            return await fetch_public_key(host, address), address
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            if classify_transport_error(exc) not in CONNECT_ERRORS:
                raise  # a certificate problem: the server did answer
            logger.info("%s does not answer on one of its addresses, trying another", host)
    return await fetch_public_key(host, candidates[-1]), candidates[-1]


async def _fetch(host: str, address: str) -> tuple[int, bytes | None]:
    result = await fetch_public_key(host, address)
    return result.status, result.body


# OpenSSL X509_V_ERR_* codes of the certificate problems users actually meet.
_CERT_EXPIRED = {9, 10}  # not yet valid, expired
_CERT_HOSTNAME = {62}
_CERT_UNTRUSTED = {2, 18, 19, 20, 21}
CONNECT_ERRORS = frozenset({"connect_failed", "connect_timeout", "connect_refused"})


def classify_transport_error(exc: BaseException) -> str:
    """Stable code for a connection failure (never its message)."""
    if isinstance(exc, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout, TimeoutError)):
        return "http_timeout"
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            code = getattr(current, "verify_code", None)
            if code in _CERT_EXPIRED:
                return "tls_expired"
            if code in _CERT_HOSTNAME:
                return "tls_hostname_mismatch"
            if code in _CERT_UNTRUSTED:
                return "tls_untrusted"
            return "tls_invalid"
        if isinstance(current, ssl.SSLError):
            return "tls_error"
        if isinstance(current, ConnectionRefusedError):
            return "connect_refused"
        current = current.__cause__ or current.__context__
    if isinstance(exc, httpx.ConnectError):
        return "connect_failed"
    return "http_protocol_error"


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
