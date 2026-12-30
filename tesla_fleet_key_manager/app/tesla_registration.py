"""Optional check of the key Tesla has registered for a domain (opt-in).

Calls the official partner endpoint
``GET /api/1/partner_accounts/public_key?domain=<domain>`` of the chosen
Fleet API region with a *partner authentication token* the user pastes in the
dashboard, and compares the returned key with the local one.

Secret handling:

* the token is used for this single request and then dropped: it is never
  stored, logged, returned or put in an error message;
* only the three official regional servers below can be contacted (fixed
  list, no user-supplied URL), over HTTPS with certificate verification,
  without redirects or environment proxies;
* the add-on never sees the application's client secret: the user creates the
  token outside the add-on (see docs/reference.md, "Registering with Tesla").

Tesla returns the registered key as the hexadecimal X9.62 uncompressed point
(``04`` + X + Y); a PEM value is accepted too. The comparison is
cryptographic (same P-256 point).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from dataclasses import dataclass

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import keys as keys_module

logger = logging.getLogger(__name__)

REGION_SERVERS = {
    "na": "https://fleet-api.prd.na.vn.cloud.tesla.com",  # North America, Asia-Pacific
    "eu": "https://fleet-api.prd.eu.vn.cloud.tesla.com",  # Europe, Middle East, Africa
    "cn": "https://fleet-api.prd.cn.vn.cloud.tesla.cn",  # China
}
PUBLIC_KEY_PATH = "/api/1/partner_accounts/public_key"
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_RESPONSE_BYTES = 16 * 1024
MAX_TOKEN_LENGTH = 8192
USER_AGENT = "TeslaFleetKeyManager-registration-check"
# Tesla tokens are JWTs: base64url segments separated by dots.
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+){1,4}$")

# Overridable in tests; production always uses the default transport.
_transport: httpx.AsyncBaseTransport | None = None
_lock = asyncio.Lock()


class RegistrationCheckBusy(Exception):
    """Another registration check is already running."""


@dataclass
class RegistrationResult:
    status: str  # confirmed | mismatch | not_registered | error
    code: str  # stable, translated as tesla_reg_<code>
    region: str
    domain: str
    http_status: int | None = None
    registered_fingerprint: str | None = None
    local_fingerprint: str | None = None

    def as_dict(self) -> dict:
        return {
            "ok": self.status == "confirmed",
            "status": self.status,
            "code": self.code,
            "region": self.region,
            "domain": self.domain,
            "http_status": self.http_status,
            "registered_fingerprint": self.registered_fingerprint,
            "local_fingerprint": self.local_fingerprint,
        }


def token_is_well_formed(token: str) -> bool:
    return 0 < len(token) <= MAX_TOKEN_LENGTH and bool(_TOKEN_RE.match(token))


def _token_audiences(token: str) -> list[str] | None:
    """Audiences of a JWT (payload read without verification), or None."""
    try:
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return None
    aud = data.get("aud") if isinstance(data, dict) else None
    if isinstance(aud, str):
        return [aud]
    if isinstance(aud, list) and all(isinstance(a, str) for a in aud):
        return aud
    return None


def _host(url: str) -> str:
    return url.split("://", 1)[-1].strip("/").lower()


def _issued_for_another_region(token: str, server: str) -> bool:
    """True only when the token's audience names another known region server.

    A partner token is issued for one region (``audience`` of the token
    request). Unknown or unreadable audiences are not judged here: Tesla's
    answer (401/421) decides.
    """
    audiences = {_host(a) for a in _token_audiences(token) or []}
    known = {_host(url) for url in REGION_SERVERS.values()}
    return bool(audiences & known) and _host(server) not in audiences


def _parse_registered_key(value: object) -> ec.EllipticCurvePublicKey | None:
    if not isinstance(value, str) or not value.strip() or len(value) > 4096:
        return None
    text = value.strip()
    try:
        if text.startswith("-----BEGIN"):
            key = serialization.load_pem_public_key(text.encode("ascii"))
        else:
            key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),
                                                               bytes.fromhex(text))
    except (ValueError, TypeError, UnicodeError):
        return None
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve,
                                                                        ec.SECP256R1):
        return None
    return key


def _fingerprint_of(key: ec.EllipticCurvePublicKey) -> str:
    pem = key.public_bytes(serialization.Encoding.PEM,
                           serialization.PublicFormat.SubjectPublicKeyInfo)
    return keys_module._fingerprint(pem.decode("ascii"))


_STATUS_CODES = {
    401: "token_rejected",
    403: "forbidden",
    404: "not_registered",
    412: "precondition_failed",
    421: "wrong_region",
    429: "rate_limited",
}


async def check_registration(domain: str, region: str, token: str,
                             local_public_pem: bytes) -> RegistrationResult:
    """Ask Tesla which key is registered for ``domain``; see the module doc.

    ``domain`` must already be normalised (``domain_check.normalize_domain``).
    """
    if _lock.locked():
        raise RegistrationCheckBusy
    async with _lock:
        result = RegistrationResult("error", "unknown", region, domain)
        local_key = serialization.load_pem_public_key(local_public_pem)
        result.local_fingerprint = keys_module._fingerprint(local_public_pem.decode("ascii"))
        server = REGION_SERVERS.get(region)
        if server is None:
            result.code = "invalid_region"
            return result
        if not token_is_well_formed(token):
            result.code = "token_malformed"
            return result
        if _issued_for_another_region(token, server):
            result.code = "token_other_region"
            return result

        try:
            async with httpx.AsyncClient(
                transport=_transport, trust_env=False, follow_redirects=False,
                timeout=TIMEOUT, verify=True,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            ) as client:
                async with client.stream(
                    "GET", server + PUBLIC_KEY_PATH, params={"domain": domain},
                    headers={"Authorization": f"Bearer {token}"},
                ) as resp:
                    result.http_status = resp.status_code
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_RESPONSE_BYTES:
                            result.code = "invalid_response"
                            return result
        except httpx.TimeoutException:
            result.code = "timeout"
            return result
        except httpx.HTTPError as exc:
            logger.info("Tesla registration check (%s): %s", region, type(exc).__name__)
            result.code = "unreachable"
            return result

        status = result.http_status
        if status in _STATUS_CODES:
            result.code = _STATUS_CODES[status]
            if result.code == "not_registered":
                result.status = "not_registered"
            return result
        if status != 200:
            result.code = "unexpected_status"
            return result
        try:
            data = json.loads(bytes(body))
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("response"), dict):
            result.code = "invalid_response"
            return result
        value = data["response"].get("public_key")
        if value in (None, ""):
            result.status, result.code = "not_registered", "not_registered"
            return result
        registered = _parse_registered_key(value)
        if registered is None:
            result.code = "invalid_response"
            return result
        result.registered_fingerprint = _fingerprint_of(registered)
        if registered.public_numbers() == local_key.public_numbers():
            result.status, result.code = "confirmed", "confirmed"
        else:
            result.status, result.code = "mismatch", "mismatch"
        return result
