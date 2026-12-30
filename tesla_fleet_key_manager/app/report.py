"""Anonymous diagnostic report, to paste in a public GitHub issue.

Built from an allow list: versions, states, stable codes, dates and a few numbers.
Never a key, a fingerprint, a token, a VIN, a domain, an address or a user name;
a value that is not expected here is left out rather than cleaned up. In English
whatever the dashboard language, since it is meant for issues.
"""
from __future__ import annotations

import platform
import re

from constants import VERSION
from keys import KeyInfo

# Parameters of the diagnostic steps that cannot identify anyone.
SAFE_PARAMS = ("status", "days_left", "version", "content_type", "via", "count")
_SAFE_VALUE = re.compile(r"[A-Za-z0-9 ._/;=+()-]{1,60}")


def _step(step: dict) -> str:
    params = [f"{name}={step['params'][name]}" for name in SAFE_PARAMS
              if name in step["params"]
              and _SAFE_VALUE.fullmatch(str(step["params"][name]))]
    return f"- {step['id']}: {step['status']} ({', '.join([step['code'], *params])})"


def build(info: KeyInfo, snapshot: dict, *, mqtt: str, domain_source: str,
          language: str, custom_dns: bool = False) -> str:
    result = snapshot["last_result"]
    certificate = snapshot["certificate"]
    lines = [
        "### Tesla Fleet Key Manager report",
        f"- App {VERSION}, {platform.machine()}, Python {platform.python_version()}",
        f"- Domain: {domain_source}; language: {language}; "
        f"DNS of the check: {'chosen server' if custom_dns else 'automatic'}",
        "",
        "**Key**",
        f"- State: {info.state}; source: {info.source or 'none'} (mode: {info.source_mode})",
        f"- Home Assistant key: {info.ha_state}; standalone key: {info.standalone_state}",
        f"- Conflict: {_yes(info.has_source_conflict)}; "
        f"Home Assistant key changed: {_yes(info.ha_changed)}",
        "",
        "**Monitoring**",
        f"- Every {snapshot['interval_hours']} h (0 = off); status: {snapshot['status']}"
        + (f" since {snapshot['since']}" if snapshot["since"] else "")
        + (f"; not running: {snapshot['reason']}" if snapshot["reason"] else ""),
        f"- Failures in a row: {snapshot['failures']}; "
        f"last check: {snapshot['last_check_at'] or 'never'}",
        f"- Certificate: {certificate['days_left']} days left" if certificate
        else "- Certificate: not seen",
        f"- MQTT entities: {mqtt}",
        "",
        "**Last check**",
        *([_step(step) for step in result["steps"]] if result
          else ["- None for the current key and domain"]),
        "",
        "**Last changes**",
        *([f"- {event['at']} {event['type']}"
           + (f" ({event['params'].get('code')})" if event["type"] == "outage" else "")
           for event in snapshot["events"][:10]] or ["- None"]),
    ]
    return "\n".join(lines) + "\n"


def _yes(value: bool) -> str:
    return "yes" if value else "no"
