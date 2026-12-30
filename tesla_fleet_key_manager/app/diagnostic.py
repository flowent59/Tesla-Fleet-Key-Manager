"""Step-by-step diagnostic of the public key publication (dashboard "Test").

Each step returns a status (``ok``, ``warn``, ``fail`` or ``skipped``), a
stable code translated by the dashboard (``diag_<code>``) and a few safe
parameters (numbers, dates, host names). Never an exception message, a
stack trace or key material.

Steps:

1. ``local_key``: the local pair is healthy (``keys``);
2. ``local_endpoint``: the add-on's own public server (127.0.0.1:8099) serves
   exactly that public key;
3. ``domain``: the domain is a valid public host name (``domain_check``);
4. ``dns``: it resolves, and only to public addresses;
5. ``tls``: HTTPS on 443 with a certificate valid for the domain;
6. ``http``: ``GET`` of the official Tesla path answers 200, without redirect;
7. ``content_type``: a type suitable for a PEM file (warning only);
8. ``key_match``: the body is a P-256 public key equal to the local one;
9. ``exposure``: the proxy does not forward the rest of port 8099 (warning only:
   nothing sensitive is there, but only the Tesla path should be public).

Limits, also shown in the dashboard: the request leaves from Home Assistant,
so it goes through the local DNS and network. With split-horizon DNS, NAT
loopback or a tunnel, it can succeed while Tesla cannot reach the URL, or the
reverse. It never proves visibility from the Internet on its own.

When the local DNS answers a private address (split-horizon DNS), the domain is
looked up again with a public DNS and the check goes to the public address. If the
router does not let Home Assistant reach its own public address (no NAT loopback),
the result is ``inconclusive``: neither a success nor a failure.

Destinations are bounded: 127.0.0.1 on the public port, the two public DNS
resolvers of ``domain_check`` when needed, and the public address validated by
``domain_check`` on port 443 (SSRF protections of #4); time and response
size are bounded, and one diagnostic runs at a time.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import domain_check
import keys as keys_module
from constants import WELL_KNOWN_PATH

logger = logging.getLogger(__name__)

# Words written in the app log for each verdict (translated by journal.py).
VERDICT_WORDS = {
    "published_from_ha": "the public address serves the key",
    "inconclusive": "cannot be checked from your network",
    "local_problem": "the local key is not ready",
    "failed": "FAILED",
}

STEP_IDS = (
    "local_key", "local_endpoint", "domain", "dns", "tls", "http", "content_type", "key_match",
    "exposure",
)
PUBLIC_STEPS = STEP_IDS[2:-1]  # what Tesla needs
# Every code a step can report (translated as diag_<code> by the dashboard).
CODES = frozenset({
    "not_run", "timeout",
    "key_ok", "key_missing", "key_public_missing", "key_invalid_public",
    "key_private_missing", "key_invalid_private", "key_mismatch",
    "local_endpoint_ok", "local_endpoint_unreachable", "local_endpoint_status",
    "local_endpoint_mismatch",
    "domain_ok", "domain_invalid", "domain_blocked",
    "dns_ok", "dns_error", "dns_non_public", "dns_split", "dns_split_unknown",
    "dns_ok_server", "dns_server_unreachable",
    "tls_ok", "tls_valid", "tls_expiring_soon", "tls_expired", "tls_hostname_mismatch",
    "tls_untrusted", "tls_invalid", "tls_error", "connect_failed", "connect_timeout",
    "connect_refused", "split_unreachable",
    "http_ok", "http_timeout", "http_protocol_error", "http_redirect", "http_not_found",
    "http_forbidden", "http_bad_gateway", "http_status",
    "content_type_ok", "content_type_unexpected",
    "key_match", "served_key_mismatch", "content_empty", "content_html", "content_not_pem",
    "content_not_p256", "content_too_large",
    "exposure_ok", "exposure_whole_port",
})
LOCAL_TIMEOUT = httpx.Timeout(3.0)
TOTAL_TIMEOUT = 30.0
EXPOSURE_TIMEOUT = 5.0
CERT_WARNING_DAYS = 14
MAX_ADDRESSES_SHOWN = 4
# Codes of a check that could not reach a conclusion (always with status "warn").
INCONCLUSIVE_CODES = frozenset({
    "dns_split_unknown", "dns_server_unreachable", "split_unreachable"})
# Reaching one's own public address without NAT loopback: no answer, or the router's
# own page with its own certificate.
_NO_LOOPBACK_ERRORS = domain_check.CONNECT_ERRORS | {
    "tls_hostname_mismatch", "tls_untrusted", "tls_invalid", "tls_error"}
PEM_CONTENT_TYPES = (
    "application/x-pem-file",
    "application/x-x509-ca-cert",
    "application/pkix-cert",
    "application/octet-stream",
    "text/plain",
)

# Overridable in tests (the add-on's own public server).
_local_transport: httpx.AsyncBaseTransport | None = None
_lock = asyncio.Lock()


class DiagnosticBusy(Exception):
    """Another diagnostic is already running."""


@dataclass
class Step:
    id: str
    status: str = "skipped"
    code: str = "not_run"
    params: dict[str, str | int] = field(default_factory=dict)

    def set(self, status: str, code: str, /, **params: str | int | None) -> Step:
        self.status, self.code = status, code
        self.params.update({k: v for k, v in params.items() if v is not None})
        return self


def _public_port() -> int:
    try:
        return int(os.environ.get("TFKM_PUBLIC_PORT", "8099"))
    except ValueError:
        return 8099


async def run(raw_domain: str, key_info: keys_module.KeyInfo,
              public_pem: bytes | None, dns_server: str = "") -> dict:
    """Run every step for ``raw_domain`` against the local key; see the module doc.

    ``dns_server``: DNS server to ask instead of Home Assistant's, "" = automatic.
    """
    if _lock.locked():
        raise DiagnosticBusy
    async with _lock:
        steps = {step_id: Step(step_id) for step_id in STEP_IDS}
        url = ""
        host = address = ""
        if _check_local_key(steps["local_key"], key_info, public_pem):
            await _check_local_endpoint(steps["local_endpoint"], public_pem)
            try:
                host, url, address = await asyncio.wait_for(
                    _check_public(steps, raw_domain, public_pem, dns_server), TOTAL_TIMEOUT
                )
            except TimeoutError:
                running = next((s for s in steps.values() if s.code == "running"),
                               steps["http"])
                running.set("fail", "timeout")
            if steps["key_match"].status == "ok":
                await _check_exposure(steps["exposure"], host, address)
        failed = [s for s in steps.values() if s.status == "fail"]
        inconclusive = not failed and any(
            s.code in INCONCLUSIVE_CODES for s in steps.values())
        public_ok = all(steps[s].status in ("ok", "warn") for s in PUBLIC_STEPS)
        result = {
            "ok": not failed and not inconclusive,
            "verdict": "inconclusive" if inconclusive
            else "published_from_ha" if not failed
            else "local_problem" if steps["local_key"].status == "fail" else "failed",
            "public_ok": public_ok,
            "inconclusive": inconclusive,
            "scope": "from_home_assistant",
            "domain": host,
            "url": url,
            "fingerprint": key_info.fingerprint,
            "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "steps": [asdict(s) for s in steps.values()],
        }
        logger.info(
            "Check of %s: %s (%s)", host or "<invalid domain>",
            VERDICT_WORDS[result["verdict"]],
            ", ".join(f"{s.id}={s.code}" for s in failed) or "all steps ok",
        )
        return result


def _check_local_key(step: Step, info: keys_module.KeyInfo, public_pem: bytes | None) -> bool:
    if info.state != keys_module.STATE_OK or not public_pem:
        step.set("fail", f"key_{info.state}")
        return False
    step.set("ok", "key_ok", fingerprint=info.fingerprint)
    return True


async def _check_local_endpoint(step: Step, public_pem: bytes) -> None:
    url = f"http://127.0.0.1:{_public_port()}{WELL_KNOWN_PATH}"
    try:
        async with httpx.AsyncClient(
            transport=_local_transport, trust_env=False, follow_redirects=False,
            timeout=LOCAL_TIMEOUT,
        ) as client:
            resp = await client.get(url)
    except httpx.HTTPError:
        step.set("fail", "local_endpoint_unreachable", port=_public_port())
        return
    if resp.status_code != 200:
        step.set("fail", "local_endpoint_status", status=resp.status_code)
    elif resp.content != public_pem:
        step.set("fail", "local_endpoint_mismatch")
    else:
        step.set("ok", "local_endpoint_ok", port=_public_port())


async def _check_public(steps: dict[str, Step], raw_domain: str,
                        public_pem: bytes, dns_server: str) -> tuple[str, str, str]:
    """Steps 3 to 8. Returns the host, the URL and the address that answered."""
    # 3. Domain
    step = steps["domain"]
    try:
        host = domain_check.normalize_domain(raw_domain)
    except domain_check.DomainCheckError as err:
        step.set("fail", "domain_blocked" if err.reason == "forbidden_address" else
                 "domain_invalid")
        return "", "", ""
    step.set("ok", "domain_ok", host=host)
    url = f"https://{host}{WELL_KNOWN_PATH}"

    # 4. DNS: one lookup, every answer must be public (the connection is pinned).
    step = steps["dns"].set("fail", "running")
    split = False
    try:
        addresses = await domain_check.resolve_public_addresses(host, dns_server)
    except domain_check.DomainCheckError as err:
        if err.reason == "dns_server_unreachable":
            step.set("warn", "dns_server_unreachable", server=dns_server)
            return host, url, ""
        if err.reason != "forbidden_address":
            step.set("fail", "dns_error")
            return host, url, ""
        # Split-horizon DNS: this DNS gives a local address, never contacted.
        # What matters is what the Internet sees.
        split = True
        try:
            addresses = await domain_check.resolve_with_public_dns(host)
        except domain_check.DomainCheckError as public_err:
            if public_err.reason == "dns_unavailable":
                step.set("warn", "dns_split_unknown")
            else:
                step.set("fail", "dns_non_public")
            return host, url, ""
    step.set("ok", "dns_split" if split else "dns_ok_server" if dns_server else "dns_ok",
             server=dns_server or None, count=len(addresses),
             addresses=", ".join(addresses[:MAX_ADDRESSES_SHOWN]))

    # 5-6. TLS and HTTP, on the same connection.
    tls, http = steps["tls"], steps["http"]
    tls.set("fail", "running")
    try:
        fetched, address = await domain_check.fetch_from_any(host, addresses)
    except domain_check.DomainCheckError:  # too_large: TLS and HTTP were fine
        tls.set("ok", "tls_valid")
        http.set("ok", "http_ok", status=200)
        steps["key_match"].set("fail", "content_too_large")
        return host, url, ""
    except (httpx.HTTPError, OSError, TimeoutError) as exc:
        code = domain_check.classify_transport_error(exc)
        if code in _NO_LOOPBACK_ERRORS and (
                split or (dns_server and await domain_check.is_split_horizon(host))):
            tls.set("warn", "split_unreachable")
            return host, url, ""
        logger.info("Check of %s: %s (%s)", host, "FAILED", code)
        target = http if code in ("http_timeout", "http_protocol_error") else tls
        if target is http:
            tls.set("ok", "tls_valid")
        target.set("fail", code)
        return host, url, ""

    _record_tls(tls, fetched.tls)
    via = "cloudflare" if fetched.via_cloudflare else None
    if 300 <= fetched.status < 400:
        http.set("fail", "http_redirect", status=fetched.status, location=fetched.location,
                 via=via)
        return host, url, ""
    if fetched.status != 200:
        http.set("fail", _http_error_code(fetched.status), status=fetched.status, via=via)
        return host, url, ""
    http.set("ok", "http_ok", status=200, via=via)

    # 7. Content type (a warning only: Tesla reads the body).
    ctype = (fetched.content_type or "").split(";", 1)[0].strip().lower()
    if ctype in PEM_CONTENT_TYPES:
        steps["content_type"].set("ok", "content_type_ok", content_type=ctype)
    else:
        steps["content_type"].set("warn", "content_type_unexpected",
                                  content_type=ctype or "(none)")

    # 8. Cryptographic comparison with the local key.
    _compare(steps["key_match"], fetched.body or b"", public_pem)
    return host, url, address


async def _check_exposure(step: Step, host: str, address: str) -> None:
    """Is /health, the other path of port 8099, public too? Unknown: stays "skipped"."""
    try:
        async with asyncio.timeout(EXPOSURE_TIMEOUT):
            fetched = await domain_check.fetch_public_key(host, address, "/health")
    except (domain_check.DomainCheckError, httpx.HTTPError, OSError, TimeoutError):
        return
    if fetched.status == 200 and (fetched.body or b"").strip() == b"ok":
        step.set("warn", "exposure_whole_port")
    else:
        step.set("ok", "exposure_ok")


def _record_tls(step: Step, info: domain_check.TlsInfo | None) -> None:
    if info is None or info.not_after is None or info.days_left is None:
        step.set("ok", "tls_valid")  # verified, but its details are not known
        return
    params = {"expires": info.not_after, "days_left": info.days_left,
              "issuer": info.issuer or "?", "version": info.version}
    if info.days_left < CERT_WARNING_DAYS:
        step.set("warn", "tls_expiring_soon", **params)
    else:
        step.set("ok", "tls_ok", **params)


def _http_error_code(status: int) -> str:
    if status == 404:
        return "http_not_found"
    if status in (401, 403):
        return "http_forbidden"
    if status in (502, 503, 504):
        return "http_bad_gateway"
    return "http_status"


def _compare(step: Step, body: bytes, public_pem: bytes) -> None:
    text = body.strip()
    if not text:
        step.set("fail", "content_empty")
        return
    if text.startswith(b"<"):
        step.set("fail", "content_html")
        return
    try:
        served = serialization.load_pem_public_key(text)
    except (ValueError, TypeError):
        step.set("fail", "content_not_pem")
        return
    if not isinstance(served, ec.EllipticCurvePublicKey) or not isinstance(
        served.curve, ec.SECP256R1
    ):
        step.set("fail", "content_not_p256")
        return
    local = serialization.load_pem_public_key(public_pem)
    if served.public_numbers() != local.public_numbers():
        step.set("fail", "served_key_mismatch")
        return
    step.set("ok", "key_match", reformatted=1 if text != public_pem.strip() else None)
