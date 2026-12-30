"""Automatic monitoring of the public key publication.

Runs the publication diagnostic (``diagnostic.py``) from time to time and
remembers what changed, so that an outage, a renewed key or a certificate
about to expire is noticed without opening the dashboard.

* The interval is the ``monitoring_interval`` option, in hours; 0 turns the
  automatic checks off (a check asked in the dashboard is still recorded).
* One failure is not an outage: it is confirmed by a second failure, at least
  ``MIN_FAILURE_GAP`` later. The second check comes after ``RETRY_DELAY``.
* During an outage, checks run at least every hour to notice the recovery.
* A new key or domain is noticed within a minute and checked at once.
* A check that cannot conclude (split DNS without NAT loopback, see
  ``diagnostic.py``) is no failure, unless a previous one did succeed.
* Nothing is checked without a domain, or before a first key exists.

The monitoring only observes: it never changes a key, nor what is published.
Its limits are those of the diagnostic: requests leave from Home Assistant,
which does not prove that Tesla can reach the URL.

State and history are kept in ``/config/monitoring.json``, next to
``preferences.json``: public fingerprints, the domain and the last result, no
key material. An invalid file is ignored (and logged), never fatal.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import diagnostic
import domain_check
import keys as keys_module
import preferences
import storage

logger = logging.getLogger(__name__)

FILENAME = "monitoring.json"
DEFAULT_INTERVAL_HOURS = 6
MAX_INTERVAL_HOURS = 168  # keep in sync with the schema of config.yaml
FAILURES_FOR_OUTAGE = 2
RETRY_DELAY = timedelta(minutes=10)
MIN_FAILURE_GAP = timedelta(minutes=5)
OUTAGE_INTERVAL = timedelta(hours=1)
# The reverse proxy, often on the same machine, may start after the app.
STARTUP_DELAY = 60.0
TICK = 60.0
MAX_EVENTS = 50

STATUS_UNKNOWN, STATUS_OK, STATUS_DOWN = "unknown", "ok", "down"
STATUSES = (STATUS_UNKNOWN, STATUS_OK, STATUS_DOWN)
# Translated as mon_event_<type> by the dashboard.
EVENT_TYPES = frozenset({
    "published", "outage", "recovery", "key_changed", "domain_changed",
    "cert_expiring", "cert_renewed",
})


def parse_interval(value: str | None) -> int:
    try:
        hours = int(value or "")
    except ValueError:
        return DEFAULT_INTERVAL_HOURS
    return min(max(hours, 0), MAX_INTERVAL_HOURS)


@dataclass
class State:
    domain: str = ""
    fingerprint: str = ""
    status: str = STATUS_UNKNOWN
    since: str = ""  # when the current status began
    failures: int = 0  # consecutive
    first_failure_at: str = ""
    last_failure_at: str = ""
    last_check_at: str = ""
    last_ok_at: str = ""
    cert_expires: str = ""  # certificate seen by the last check that got one
    cert_newest: str = ""  # latest expiry date seen: several servers may alternate
    cert_warned: str = ""  # expiry date already reported in the history
    last_result: dict | None = None
    events: list[dict] = field(default_factory=list)  # oldest first


def path() -> Path:
    return keys_module.DATA_DIR.parent / FILENAME


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _is_event(event: object) -> bool:
    return (isinstance(event, dict) and event.get("type") in EVENT_TYPES
            and isinstance(event.get("at"), str) and _parse_time(event["at"]) is not None
            and isinstance(event.get("params"), dict))


def _is_result(result: object) -> bool:
    return (isinstance(result, dict) and isinstance(result.get("steps"), list)
            and all(isinstance(s, dict) and isinstance(s.get("params"), dict)
                    and all(isinstance(s.get(k), str) for k in ("id", "status", "code"))
                    for s in result["steps"]))


def _clean(data: object) -> State:
    state = State()
    if not isinstance(data, dict):
        return state
    for item in fields(State):
        value = data.get(item.name)
        if isinstance(getattr(state, item.name), str) and isinstance(value, str):
            if item.name == "since" or item.name.endswith("_at"):
                value = value if _parse_time(value) else ""
            elif item.name.startswith("cert_"):
                value = value if _parse_date(value) else ""
            setattr(state, item.name, value)
    if state.status not in STATUSES:
        state.status = STATUS_UNKNOWN
    failures = data.get("failures")
    if isinstance(failures, int) and failures > 0:
        state.failures = failures
    if _is_result(data.get("last_result")):
        state.last_result = data["last_result"]
    events = data.get("events")
    if isinstance(events, list):
        state.events = [e for e in events if _is_event(e)][-MAX_EVENTS:]
    return state


def load() -> State:
    try:
        return _clean(json.loads(path().read_text(encoding="utf-8")))
    except FileNotFoundError:
        return State()
    except OSError as exc:
        logger.warning("Cannot read %s (%s): starting afresh", FILENAME, type(exc).__name__)
    except (ValueError, RecursionError):
        logger.warning("Ignoring an unreadable %s", FILENAME)
    return State()


def _normalize(domain: str) -> str:
    try:
        return domain_check.normalize_domain(domain)
    except domain_check.DomainCheckError:
        # Still monitored: the diagnostic explains what is wrong with it.
        return domain.strip().lower()


class Monitor:
    """State of the monitoring; every method runs on the dashboard's event loop."""

    def __init__(self, domain: Callable[[], str], interval_hours: int,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self._domain = domain
        self._now = now
        self.interval = timedelta(hours=interval_hours)
        self.state = State()
        self._check_soon = False
        self._write_lock = asyncio.Lock()
        self.on_change: Callable[[], None] = lambda: None  # state updated (mqtt.py)

    @property
    def enabled(self) -> bool:
        return bool(self.interval)

    def load(self) -> None:
        self.state = load()
        self._check_soon = False

    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------
    async def run_forever(self) -> None:
        if not self.enabled:
            logger.info("Automatic monitoring is off")
            return
        await asyncio.sleep(STARTUP_DELAY)
        while True:
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 - one bad check must not end the monitoring
                logger.warning("Monitoring check failed (%s)", type(exc).__name__)
            await asyncio.sleep(TICK)

    async def tick(self) -> None:
        """Notice a new key or domain, and run the check when it is due."""
        domain, info, public_pem = await self._inputs()
        if not domain:
            return
        if self._note_identity(domain, info.fingerprint):
            await self._save()
        if self._never_published(info):
            return
        due = self.next_check_at()
        if due is not None and due <= self._now():
            try:
                await self._check(domain, info, public_pem)
            except diagnostic.DiagnosticBusy:
                pass  # a test is running in the dashboard: next tick

    def next_check_at(self) -> datetime | None:
        if not self.enabled:
            return None
        now = self._now()
        last = _parse_time(self.state.last_check_at)
        # A last check in the future means that the clock was set back.
        if self._check_soon or last is None or last > now:
            return now
        delay = self.interval
        if self.state.status == STATUS_DOWN:
            delay = min(delay, OUTAGE_INTERVAL)
        elif self.state.failures:
            delay = min(delay, RETRY_DELAY)
        return last + delay

    # ------------------------------------------------------------------
    # Checks
    # ------------------------------------------------------------------
    async def check_now(self) -> str:
        """Check asked by the user. Returns "" or the reason why it did not run."""
        domain, info, public_pem = await self._inputs()
        if not domain:
            return "no_domain"
        if self._never_published(info):
            return "no_key"
        try:
            await self._check(domain, info, public_pem)
        except diagnostic.DiagnosticBusy:
            return "busy"
        return ""

    async def record(self, domain: str, result: dict) -> None:
        """Take a diagnostic result into account, if it is about the monitored domain."""
        domain = _normalize(domain)
        if domain != _normalize(self._domain()):
            return
        if result["verdict"] == "local_problem" and not self.state.last_ok_at:
            return  # nothing was ever published: setup in progress, not a failure
        self._note_identity(domain, result["fingerprint"])
        self._apply(result)
        await self._save()

    async def _inputs(self) -> tuple[str, keys_module.KeyInfo, bytes | None]:
        # Reads files and may wait for the key-store lock: not on the event loop.
        domain = await asyncio.to_thread(self._domain)
        info, public_pem = await asyncio.to_thread(keys_module.read_key_snapshot)
        return (_normalize(domain) if domain else ""), info, public_pem

    def _never_published(self, info: keys_module.KeyInfo) -> bool:
        return info.state != keys_module.STATE_OK and not self.state.last_ok_at

    async def _check(self, domain: str, info: keys_module.KeyInfo,
                     public_pem: bytes | None) -> None:
        prefs = await asyncio.to_thread(preferences.load)
        result = await diagnostic.run(domain, info, public_pem, prefs.dns_server)
        await self.record(domain, result)

    # ------------------------------------------------------------------
    # State transitions
    # ------------------------------------------------------------------
    def _event(self, event_type: str, **params: str) -> None:
        self.state.events.append(
            {"at": self._stamp(), "type": event_type, "params": params})
        del self.state.events[:-MAX_EVENTS]

    def _stamp(self) -> str:
        return self._now().isoformat(timespec="seconds")

    def _note_identity(self, domain: str, fingerprint: str | None) -> bool:
        """Record a change of domain or key. Returns whether something changed."""
        state = self.state
        changed = False
        if domain != state.domain:
            if state.domain:
                self._event("domain_changed", old=state.domain, new=domain)
            # Nothing known about the new domain yet.
            self.state = state = State(
                domain=domain, fingerprint=state.fingerprint, events=state.events)
            changed = True
        if fingerprint and fingerprint != state.fingerprint:
            if state.fingerprint:
                self._event("key_changed", old=state.fingerprint, new=fingerprint)
                logger.info("The published key changed: %s", fingerprint)
            state.fingerprint = fingerprint
            changed = True
        self._check_soon = self._check_soon or changed
        return changed

    def _apply(self, result: dict) -> None:
        state, now = self.state, self._stamp()
        self._check_soon = False
        state.last_check_at = now
        state.last_result = result
        self._apply_certificate(result)
        if result["public_ok"]:
            if not state.last_ok_at:
                self._event("published")
            elif state.status == STATUS_DOWN:
                self._event("recovery", since=state.since)
                logger.info("The public key is served correctly again")
            if state.status != STATUS_OK:
                state.status, state.since = STATUS_OK, now
            state.last_ok_at = now
            state.failures, state.first_failure_at, state.last_failure_at = 0, "", ""
            return
        if result.get("inconclusive") and not state.last_ok_at:
            if state.status != STATUS_UNKNOWN:
                state.status, state.since = STATUS_UNKNOWN, now
            state.failures, state.first_failure_at, state.last_failure_at = 0, "", ""
            return
        last_failure = _parse_time(state.last_failure_at)
        if not state.failures or last_failure is None:
            state.failures, state.first_failure_at, state.last_failure_at = 1, now, now
        elif not timedelta(0) <= self._now() - last_failure < MIN_FAILURE_GAP:
            state.failures += 1
            state.last_failure_at = now
        if state.failures >= FAILURES_FOR_OUTAGE and state.status != STATUS_DOWN:
            state.status, state.since = STATUS_DOWN, state.first_failure_at or now
            if not state.last_ok_at:
                return  # setup in progress: nothing was lost
            problem = failed_step(result) or {"id": "http", "code": "timeout", "params": {}}
            self._event("outage", step=problem["id"], code=problem["code"],
                        **{k: v for k, v in problem["params"].items()
                           if k not in ("step", "code")})
            logger.warning("The public key is not served correctly (%s, 2 checks in a row)",
                           problem["code"])

    def _apply_certificate(self, result: dict) -> None:
        state = self.state
        tls = next((s for s in result["steps"] if s["id"] == "tls"), None)
        expires = str((tls or {}).get("params", {}).get("expires") or "")
        if _parse_date(expires) is None:
            return
        if state.cert_newest and expires > state.cert_newest:
            self._event("cert_renewed", expires=expires)
        state.cert_newest = max(state.cert_newest, expires)
        state.cert_expires = expires
        if tls["code"] == "tls_expiring_soon" and state.cert_warned != expires:
            state.cert_warned = expires
            self._event("cert_expiring", expires=expires)
            logger.warning("The HTTPS certificate expires on %s", expires)

    async def _save(self) -> None:
        self.on_change()
        # Copied here, on the event loop, so that the thread sees one consistent state.
        async with self._write_lock:
            data = asdict(self.state)
            try:
                await asyncio.to_thread(storage.write_json, path(), data)
            except OSError as exc:
                logger.warning("Cannot save %s (%s)", FILENAME, type(exc).__name__)

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    async def snapshot(self) -> dict:
        domain, info, _pem = await self._inputs()
        reason = "no_domain" if not domain else "no_key" if self._never_published(info) else ""
        # The saved domain may have changed since the last tick.
        state = self.state if domain == self.state.domain else State(events=self.state.events)
        next_check = None if reason else self.next_check_at()
        if next_check is not None and state is not self.state:
            next_check = self._now()
        result = state.last_result
        current = result is not None and result.get("fingerprint") == info.fingerprint
        return {
            "enabled": self.enabled,
            "interval_hours": int(self.interval.total_seconds() // 3600),
            "reason": reason,
            "domain": domain,
            "fingerprint": info.fingerprint,
            "status": state.status,
            "since": state.since,
            "failures": state.failures,
            "inconclusive": bool(result and result.get("inconclusive")
                                 and state.status == STATUS_UNKNOWN),
            "last_check_at": state.last_check_at,
            "last_ok_at": state.last_ok_at,
            "next_check_at": next_check.isoformat(timespec="seconds") if next_check else "",
            "certificate": self._certificate(state),
            "problem": failed_step(result) if result and state.failures else None,
            "last_result": result if current else None,
            "events": state.events[::-1],
        }

    def _certificate(self, state: State) -> dict | None:
        expires = _parse_date(state.cert_expires)
        if expires is None:
            return None
        days_left = (expires - self._now().date()).days
        return {"expires": state.cert_expires, "days_left": days_left,
                "warning": days_left < diagnostic.CERT_WARNING_DAYS}


def failed_step(result: dict) -> dict | None:
    """First failed step that explains why the key is not served publicly."""
    failed = [s for s in result["steps"] if s["status"] == "fail"]
    public = [s for s in failed if s["id"] != "local_endpoint"]
    if not failed:
        failed = [s for s in result["steps"] if s["code"] in diagnostic.INCONCLUSIVE_CODES]
    return next(iter(public or failed), None)
