"""Vehicle pairing link (virtual key) for the Tesla app (#17).

Tesla's key pairing deep link is ``https://tesla.com/_ak/<domain>``, with an
optional ``?vin=<VIN>`` selecting the vehicle when the account has several
(Tesla Fleet API developer guide, "virtual keys"; teslamotors/vehicle-command
README). Opened on the phone that has the Tesla app, it asks an owner or
authorised driver to approve the key the domain publishes.

The link is only ever built here, from a validated public domain
(``domain_check.normalize_domain``) and a validated VIN: no free text can end
up in it (nor in its QR code).
"""
from __future__ import annotations

import re

import domain_check

PAIRING_BASE = "https://tesla.com/_ak/"
# 17 characters, digits and capital letters except I, O and Q (ISO 3779).
_VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


class PairingError(ValueError):
    """The link cannot be built; ``reason`` is safe to return."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def normalize_vin(raw: str | None) -> str:
    """Return the VIN in capitals, "" when none is given, or raise PairingError."""
    if raw is None:
        return ""
    vin = raw.strip().upper()
    if not vin:
        return ""
    if not _VIN_RE.match(vin):
        raise PairingError("invalid_vin")
    return vin


def pairing_link(domain: str, vin: str | None = None) -> str:
    if not domain or not domain.strip():
        raise PairingError("no_domain")
    try:
        host = domain_check.normalize_domain(domain)
    except domain_check.DomainCheckError as err:
        raise PairingError(err.reason) from None
    vin = normalize_vin(vin)
    return PAIRING_BASE + host + (f"?vin={vin}" if vin else "")
