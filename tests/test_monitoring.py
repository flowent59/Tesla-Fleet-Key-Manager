"""Automatic monitoring (monitoring.py): schedule, outages, history, storage."""
from __future__ import annotations

import asyncio
import json
import re
import stat
from datetime import UTC, datetime, timedelta

import pytest
import yaml

import diagnostic
import i18n
import keys as keys_module
import main
import monitoring
from conftest import ADDON_DIR

START = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)
HOST = "ha.example.com"


def run(coro):
    return asyncio.run(coro)


class World:
    """Fake clock, domain and diagnostic around a real Monitor."""

    def __init__(self, hours=6):
        self.now = START
        self.domain = HOST
        self.fail: tuple[str, str] | None = None
        self.expires = "2027-04-01"
        self.cert_code = "tls_ok"
        self.busy = False
        self.inconclusive = False
        self.checks: list[datetime] = []
        self.monitor = monitoring.Monitor(lambda: self.domain, hours, lambda: self.now)

    async def diagnostic(self, domain, info, public_pem, dns_server):
        if self.busy:
            raise diagnostic.DiagnosticBusy
        self.checks.append(self.now)
        steps = [diagnostic.Step(i, "ok", "x") for i in diagnostic.STEP_IDS]
        by_id = {s.id: s for s in steps}
        by_id["tls"].set("ok", self.cert_code, expires=self.expires, days_left=80)
        key_ok = info.state == keys_module.STATE_OK
        if not key_ok:
            by_id["local_key"].set("fail", f"key_{info.state}")
        elif self.fail:
            by_id[self.fail[0]].set("fail", self.fail[1], status=502)
        elif self.inconclusive:
            by_id["tls"].set("warn", "split_unreachable")
        failed = self.fail or not key_ok or self.inconclusive
        return {
            "ok": not failed, "public_ok": not failed, "inconclusive": self.inconclusive,
            "verdict": "published_from_ha" if not failed
            else "failed" if key_ok else "local_problem",
            "domain": domain, "fingerprint": info.fingerprint,
            "checked_at": self.now.isoformat(timespec="seconds"),
            "steps": [vars(s) for s in steps],
        }

    def advance(self, **delta):
        """Let time pass, one tick a minute."""
        end = self.now + timedelta(**delta)

        async def ticks():
            while self.now < end:
                self.now += timedelta(minutes=1)
                await self.monitor.tick()
        run(ticks())

    def snapshot(self):
        return run(self.monitor.snapshot())

    def events(self):
        return [e["type"] for e in self.monitor.state.events]


@pytest.fixture
def world(monkeypatch, key_dir):
    instance = World()
    monkeypatch.setattr(diagnostic, "run", instance.diagnostic)
    return instance


# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------
def test_checks_at_once_then_at_the_interval(world, generated_key):
    world.advance(hours=13)
    first = START + timedelta(minutes=1)
    assert world.checks == [first, first + timedelta(hours=6), first + timedelta(hours=12)]
    assert world.events() == ["published"]
    snap = world.snapshot()
    assert snap["status"] == "ok" and snap["since"] == first.isoformat(timespec="seconds")
    assert snap["next_check_at"] == (first + timedelta(hours=18)).isoformat(timespec="seconds")


def test_restart_does_not_check_again_before_the_interval(world, generated_key):
    world.advance(hours=1)
    world.monitor = monitoring.Monitor(lambda: HOST, 6, lambda: world.now)
    world.monitor.load()
    world.advance(hours=1)
    assert len(world.checks) == 1
    assert world.snapshot()["status"] == "ok"


def test_clock_set_back_does_not_block_the_checks(world, generated_key):
    world.advance(minutes=1)
    world.now -= timedelta(days=30)
    world.advance(minutes=2)
    assert len(world.checks) == 2


@pytest.mark.parametrize("missing", ["domain", "key"])
def test_nothing_is_checked_before_the_setup(world, missing, request):
    if missing == "domain":
        request.getfixturevalue("generated_key")
        world.domain = ""
    world.advance(hours=7)
    assert world.checks == []
    snap = world.snapshot()
    assert snap["reason"] == "no_" + missing and snap["next_check_at"] == ""
    assert run(world.monitor.check_now()) == "no_" + missing


def test_interval_zero_runs_nothing_but_records_manual_checks(monkeypatch, world, generated_key):
    monkeypatch.setattr(monitoring, "STARTUP_DELAY", 0)
    world.monitor.interval = timedelta(0)
    run(asyncio.wait_for(world.monitor.run_forever(), 1))
    assert world.checks == []
    assert run(world.monitor.check_now()) == ""
    snap = world.snapshot()
    assert not snap["enabled"] and snap["next_check_at"] == "" and snap["status"] == "ok"


def test_loop_survives_an_unexpected_error(monkeypatch, world, generated_key):
    monkeypatch.setattr(monitoring, "STARTUP_DELAY", 0)
    monkeypatch.setattr(monitoring, "TICK", 0)
    calls = []

    async def scenario():
        done = asyncio.Event()

        async def tick():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            done.set()
        world.monitor.tick = tick
        task = asyncio.create_task(world.monitor.run_forever())
        await asyncio.wait_for(done.wait(), 5)
        task.cancel()
    run(scenario())
    assert len(calls) >= 2


def test_busy_diagnostic_is_retried_at_the_next_tick(world, generated_key):
    world.busy = True
    world.advance(minutes=3)
    assert run(world.monitor.check_now()) == "busy"
    world.busy = False
    world.advance(minutes=1)
    assert len(world.checks) == 1


# ---------------------------------------------------------------------------
# Outages
# ---------------------------------------------------------------------------
def test_single_failure_is_not_an_outage(world, generated_key):
    world.advance(minutes=1)
    world.fail = ("http", "http_bad_gateway")
    world.advance(hours=6)
    snap = world.snapshot()
    assert (snap["status"], snap["failures"]) == ("ok", 1)
    assert snap["problem"]["code"] == "http_bad_gateway"
    world.fail = None
    world.advance(minutes=10)
    assert len(world.checks) == 3  # confirmed after 10 minutes, not 6 hours
    assert world.snapshot()["failures"] == 0
    assert world.events() == ["published"]


def test_outage_and_recovery(world, generated_key):
    world.advance(minutes=1)
    world.fail = ("http", "http_bad_gateway")
    world.advance(hours=6)
    began = world.now
    world.advance(minutes=10)
    snap = world.snapshot()
    assert snap["status"] == "down"
    assert snap["since"] == began.isoformat(timespec="seconds")  # first failure
    assert snap["events"][0]["params"] == {
        "step": "http", "code": "http_bad_gateway", "status": 502}
    world.advance(hours=3)
    assert len(world.checks) == 6  # hourly during the outage
    world.fail = None
    world.advance(hours=1)
    snap = world.snapshot()
    assert snap["status"] == "ok" and snap["problem"] is None
    assert snap["events"][0]["params"] == {"since": began.isoformat(timespec="seconds")}
    assert world.events() == ["published", "outage", "recovery"]


def test_repeated_manual_tests_do_not_confirm_an_outage(world, generated_key):
    world.advance(minutes=1)
    world.fail = ("dns", "dns_error")
    for _ in range(5):
        assert run(world.monitor.check_now()) == ""
    assert world.snapshot()["status"] == "ok"


def test_failures_during_the_setup_are_not_an_outage_in_the_history(world, generated_key):
    world.fail = ("dns", "dns_error")
    world.advance(minutes=15)
    assert world.snapshot()["status"] == "down"
    world.fail = None
    world.advance(hours=1)
    assert world.events() == ["published"]


def test_key_lost_after_publication_is_an_outage(world, generated_key, key_dir):
    world.advance(minutes=1)
    for name in ("private.pem", "public.pem"):
        (key_dir / name).unlink()
    world.advance(hours=7)
    snap = world.snapshot()
    assert snap["status"] == "down" and snap["reason"] == ""
    assert snap["problem"]["id"] == "local_key"


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------
def test_new_key_is_recorded_and_checked_at_once(world, generated_key):
    world.advance(minutes=5)
    new, _backup = keys_module.rotate_keypair(generated_key.fingerprint)
    assert world.snapshot()["last_result"] is None  # describes the former key
    world.advance(minutes=1)
    assert len(world.checks) == 2
    event = world.snapshot()["events"][0]
    assert event["type"] == "key_changed"
    assert event["params"] == {"old": generated_key.fingerprint, "new": new.fingerprint}


def test_new_domain_starts_afresh_but_keeps_the_history(world, generated_key):
    world.advance(minutes=5)
    world.domain = "other.example.com"
    snap = world.snapshot()
    assert snap["status"] == "unknown" and snap["certificate"] is None
    world.advance(minutes=1)
    assert len(world.checks) == 2
    assert world.events() == ["published", "domain_changed", "published"]


def test_result_for_another_domain_is_ignored(world, generated_key):
    result = run(world.diagnostic("typed.example.com", generated_key, b"", ""))
    run(world.monitor.record("typed.example.com", result))
    assert world.monitor.state == monitoring.State()
    run(world.monitor.record("https://HA.example.com/", result))
    assert world.monitor.state.status == "ok"


def test_certificate_is_reported_once_then_its_renewal(world, generated_key):
    world.expires, world.cert_code = "2027-01-20", "tls_expiring_soon"
    world.advance(hours=13)
    assert world.events() == ["published", "cert_expiring"] or \
        world.events() == ["cert_expiring", "published"]
    assert world.snapshot()["certificate"] == {
        "expires": "2027-01-20", "days_left": 9, "warning": True}
    world.expires, world.cert_code = "2027-04-20", "tls_ok"
    world.advance(hours=6)
    assert world.events()[-1] == "cert_renewed"
    # Two servers with their own certificate: no renewal at each alternation.
    count = len(world.events())
    for expires in ("2027-04-10", "2027-04-20", "2027-04-10"):
        world.expires = expires
        world.advance(hours=6)
    assert len(world.events()) == count


def test_history_is_bounded(world, generated_key):
    for i in range(monitoring.MAX_EVENTS + 5):
        world.domain = f"d{i}.example.com"
        world.advance(minutes=1)
    assert len(world.events()) == monitoring.MAX_EVENTS


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def test_state_is_private_and_holds_no_key_material(world, generated_key, key_dir):
    world.advance(minutes=1)
    path = monitoring.path()
    assert path == key_dir.parent / "monitoring.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "KEY-----" not in path.read_text()
    assert monitoring.load() == world.monitor.state


@pytest.mark.parametrize("content", [
    b"", b"{", b"[]", b"null", b"\xff\xfe", b"[" * 100000,
    json.dumps({"status": "great", "failures": "2", "since": "yesterday", "events": 3,
                "cert_expires": "soon", "last_check_at": "2027-01-01",
                "last_result": {"steps": [{"id": 1}]}}).encode(),
    json.dumps({"events": [1, {"type": "x"}, {"type": "outage", "at": "no", "params": {}},
                           {"type": "outage", "at": START.isoformat(), "params": 1}]}).encode(),
])
def test_invalid_file_is_ignored(content, key_dir):
    monitoring.path().write_bytes(content)
    assert monitoring.load() == monitoring.State()


def test_unwritable_state_is_not_fatal(monkeypatch, world, generated_key):
    def refuse(target, data):
        raise PermissionError
    monkeypatch.setattr(monitoring.storage, "write_json", refuse)
    world.advance(minutes=1)
    assert world.snapshot()["status"] == "ok"


# ---------------------------------------------------------------------------
# Option, API, texts
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("value", "hours"), [
    (None, 6), ("", 6), ("x", 6), ("0", 0), ("12", 12), ("-3", 0), ("9999", 168),
])
def test_parse_interval(value, hours):
    assert monitoring.parse_interval(value) == hours


def test_option_matches_the_module():
    config = yaml.safe_load((ADDON_DIR / "config.yaml").read_text())
    assert config["options"]["monitoring_interval"] == monitoring.DEFAULT_INTERVAL_HOURS
    assert config["schema"]["monitoring_interval"] == f"int(0,{monitoring.MAX_INTERVAL_HOURS})?"


def test_api_reports_and_checks(admin_client, monkeypatch, world):
    assert admin_client.get("/api/monitoring").json()["reason"] == "no_domain"
    resp = admin_client.post("/api/monitoring/check")
    assert resp.status_code == 409 and resp.json() == {"ok": False, "reason": "no_domain"}
    admin_client.put("/api/preferences", json={"domain": HOST})
    assert admin_client.get("/api/monitoring").json()["reason"] == "no_key"
    keys_module.generate_keypair()
    data = admin_client.post("/api/monitoring/check").json()
    assert data["ok"] and data["status"] == "ok" and data["last_result"]["public_ok"]
    assert "PRIVATE" not in json.dumps(data)


def test_dashboard_test_feeds_the_monitoring(admin_client, world, generated_key):
    admin_client.put("/api/preferences", json={"domain": HOST})
    admin_client.post("/api/diagnostic", json={"domain": "typed.example.com"})
    assert main.monitor.state.status == "unknown"
    admin_client.post("/api/diagnostic", json={"domain": HOST})
    assert admin_client.get("/api/monitoring").json()["status"] == "ok"


def test_monitoring_is_not_public(public_client):
    assert public_client.get("/api/monitoring").status_code == 404


@pytest.mark.parametrize("lang", i18n.SUPPORTED_LANGS)
def test_every_event_and_reason_is_translated(lang):
    texts = i18n.load_language(lang)
    for event_type in monitoring.EVENT_TYPES:
        assert f"mon_event_{event_type}" in texts
    source = (ADDON_DIR / "app" / "monitoring.py").read_text(encoding="utf-8")
    assert set(re.findall(r'_event\("(\w+)"', source)) == monitoring.EVENT_TYPES
    for reason in ("no_domain", "no_key"):
        assert f"mon_status_{reason}" in texts


# ---------------------------------------------------------------------------
# Checks that cannot conclude (split DNS without NAT loopback)
# ---------------------------------------------------------------------------
def test_inconclusive_checks_are_not_an_outage(world, generated_key):
    world.inconclusive = True
    world.advance(hours=13)
    snap = world.snapshot()
    assert (snap["status"], snap["failures"], snap["problem"]) == ("unknown", 0, None)
    assert snap["inconclusive"] and world.events() == []
    assert len(world.checks) == 3  # normal interval


def test_false_outage_of_an_older_version_is_cleared(world, generated_key):
    world.fail = ("dns", "dns_non_public")
    world.advance(minutes=15)
    assert world.snapshot()["status"] == "down"
    world.fail, world.inconclusive = None, True
    world.advance(hours=1)
    assert world.snapshot()["status"] == "unknown"


def test_inconclusive_after_a_success_is_an_outage(world, generated_key):
    """The public address could be reached before: now it cannot."""
    world.advance(minutes=1)
    world.inconclusive = True
    world.advance(hours=7)
    snap = world.snapshot()
    assert snap["status"] == "down" and not snap["inconclusive"]
    assert snap["problem"]["code"] == "split_unreachable"
    assert world.events() == ["published", "outage"]
