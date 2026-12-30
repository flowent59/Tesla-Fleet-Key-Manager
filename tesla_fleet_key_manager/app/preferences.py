"""Dashboard preferences saved by the add-on itself (#15).

The public domain typed in the dashboard, the language and the DNS server of the
check picked there are stored in ``preferences.json`` next to the key folder, i.e. in the add-on's
own ``app_config`` folder (``/config/preferences.json``). The add-on options
(``/data/options.json``) are never modified: they belong to the Supervisor.

Precedence:

* domain: the saved domain, else the ``public_domain`` option;
* language: the language picked in the dashboard, else the ``language``
  option when it is not ``auto``, else the browser (``Accept-Language``).

The file is small, written atomically (temporary file + rename, ``0600``) and
validated when read: an invalid or unreadable file is ignored (and logged),
never fatal.
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

import domain_check
import i18n
import keys as keys_module
import storage

logger = logging.getLogger(__name__)

FILENAME = "preferences.json"
# Setup steps that the user may tick, since the app cannot always check them.
# True: the step also depends on the key, not only on the domain.
MANUAL_STEPS = {"proxy": False, "developer": False, "verify": True, "pair": True}
_lock = threading.Lock()


class PreferenceError(ValueError):
    """A value that cannot be saved; ``reason`` is safe to return."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Preferences:
    domain: str = ""  # normalised public host name, or "" (use the option)
    language: str = ""  # "en", "fr"…, or "" (automatic)
    dns_server: str = ""  # IP address of the DNS server of the check, or "" (automatic)
    # Ticked steps, with the domain and the key fingerprint they were ticked for.
    steps: dict[str, dict[str, str]] = field(default_factory=dict)

    def steps_done(self, domain: str, fingerprint: str | None) -> list[str]:
        """Ticked steps that still hold ("" = not known yet when it was ticked)."""
        return [step for step, seen in self.steps.items()
                if seen["domain"] in ("", domain)
                and (not MANUAL_STEPS[step] or seen["fingerprint"] in ("", fingerprint))]


def path() -> Path:
    # Next to the key folder: /config/keys -> /config/preferences.json
    return keys_module.DATA_DIR.parent / FILENAME


def _clean(data: object) -> Preferences:
    prefs = Preferences()
    if not isinstance(data, dict):
        return prefs
    domain = data.get("domain")
    if isinstance(domain, str) and domain:
        try:
            prefs.domain = domain_check.normalize_domain(domain)
        except domain_check.DomainCheckError:
            logger.warning("Ignoring an invalid saved domain in %s", FILENAME)
    language = data.get("language")
    if isinstance(language, str) and language in i18n.SUPPORTED_LANGS:
        prefs.language = language
    try:
        prefs.dns_server = domain_check.normalize_dns_server(data.get("dns_server", ""))
    except domain_check.DomainCheckError:
        logger.warning("Ignoring an invalid saved DNS server in %s", FILENAME)
    steps = data.get("steps")
    if isinstance(steps, dict):
        prefs.steps = {
            step: {"domain": seen["domain"], "fingerprint": seen["fingerprint"]}
            for step, seen in steps.items()
            if step in MANUAL_STEPS and isinstance(seen, dict)
            and isinstance(seen.get("domain"), str) and isinstance(seen.get("fingerprint"), str)}
    return prefs


def load() -> Preferences:
    try:
        raw = path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return Preferences()
    except OSError as exc:
        logger.warning("Cannot read %s (%s): using defaults", FILENAME, type(exc).__name__)
        return Preferences()
    try:
        return _clean(json.loads(raw))
    except ValueError:
        logger.warning("Ignoring an unreadable %s", FILENAME)
        return Preferences()


def update(domain: str | None = None, language: str | None = None,
           dns_server: str | None = None) -> Preferences:
    """Change the given fields (None = unchanged, "" = back to the default)."""
    with _lock:
        prefs = load()
        if domain is not None:
            if domain.strip():
                try:
                    prefs.domain = domain_check.normalize_domain(domain)
                except domain_check.DomainCheckError as err:
                    raise PreferenceError(err.reason) from None
            else:
                prefs.domain = ""
        if language is not None:
            if language in ("", "auto"):
                prefs.language = ""
            elif language in i18n.SUPPORTED_LANGS:
                prefs.language = language
            else:
                raise PreferenceError("invalid_language")
        if dns_server is not None:
            try:
                prefs.dns_server = domain_check.normalize_dns_server(dns_server)
            except domain_check.DomainCheckError as err:
                raise PreferenceError(err.reason) from None
        _write(prefs)
        return prefs


def set_step(step: str, done: bool, domain: str, fingerprint: str | None) -> Preferences:
    """Tick or untick a setup step, for the current domain and key."""
    if step not in MANUAL_STEPS:
        raise PreferenceError("invalid_step")
    with _lock:
        prefs = load()
        prefs.steps.pop(step, None)
        if done:
            prefs.steps[step] = {"domain": domain, "fingerprint": fingerprint or ""}
        _write(prefs)
        return prefs


def _write(prefs: Preferences) -> None:
    storage.write_json(path(), asdict(prefs))
