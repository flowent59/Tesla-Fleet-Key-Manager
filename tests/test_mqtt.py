"""Home Assistant entities over MQTT (mqtt.py).

The messages are checked here, and the connection against a real local broker.
tests/compat/mqtt_entities.py checks them with Home Assistant itself (compat.yml).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import time

import aiomqtt
import httpx
import pytest
import yaml

import diagnostic
import i18n
import main
import monitoring
import mqtt
from conftest import ADDON_DIR, REPO_ROOT

BLUEPRINT = REPO_ROOT / "blueprints/automation/tesla_fleet_key_manager/key_alerts.yaml"
EN = i18n.load_language("en")
SNAPSHOT = {
    "reason": "", "status": "ok", "since": "2027-01-10T12:00:00+00:00", "failures": 0,
    "fingerprint": "0011223344556677", "last_check_at": "2027-01-10T18:00:00+00:00",
    "certificate": {"expires": "2027-04-01", "days_left": 80, "warning": False},
    "problem": None, "domain": "secret-domain.example.com",
}


# ---------------------------------------------------------------------------
# Options and broker
# ---------------------------------------------------------------------------
@pytest.fixture
def options(tmp_path, monkeypatch):
    path = tmp_path / "options.json"
    monkeypatch.setenv("TFKM_CONFIG_PATH", str(path))
    return lambda **values: path.write_text(json.dumps(values))


def test_off_by_default(options):
    assert mqtt.load_options() == mqtt.Options()  # no file
    config = yaml.safe_load((ADDON_DIR / "config.yaml").read_text())
    options(**config["options"])
    assert mqtt.load_options().enabled is False
    assert config["services"] == ["mqtt:want"]  # never required


def test_invalid_options_file(tmp_path, monkeypatch):
    monkeypatch.setenv("TFKM_CONFIG_PATH", str(tmp_path / "options.json"))
    for content in ("[]", "{", ""):
        (tmp_path / "options.json").write_text(content)
        assert mqtt.load_options() == mqtt.Options()


def test_custom_broker(options):
    options(mqtt_enabled=True, mqtt_host=" broker.lan ", mqtt_username="u", mqtt_password="pw")
    broker = mqtt.load_options().broker
    assert broker == mqtt.Broker("broker.lan", 1883, "u", "pw")
    assert "pw" not in repr(broker)
    options(mqtt_enabled=True, mqtt_host="broker.lan", mqtt_tls=True)
    assert mqtt.load_options().broker == mqtt.Broker("broker.lan", 8883, tls=True)


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, {"result": "ok", "data": {"host": "core-mosquitto", "port": 1883, "ssl": False,
                                    "username": "addons", "password": "pw", "protocol": "3.1.1"}},
     mqtt.Broker("core-mosquitto", 1883, "addons", "pw")),
    (400, {"result": "error", "message": "Service not enabled"}, None),
    (403, {}, None),
    (200, {"result": "ok", "data": {}}, None),
    (200, [], None),
    (200, {"data": {"host": "h", "port": "x"}}, None),
])
def test_supervisor_broker(monkeypatch, status, body, expected):
    def handler(request):
        assert str(request.url) == "http://supervisor/services/mqtt"
        assert request.headers["authorization"] == "Bearer token"
        return httpx.Response(status, json=body)
    monkeypatch.setattr(mqtt, "_supervisor_transport", httpx.MockTransport(handler))
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert asyncio.run(mqtt.supervisor_broker()) is None
    monkeypatch.setenv("SUPERVISOR_TOKEN", "token")
    assert asyncio.run(mqtt.supervisor_broker()) == expected


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("change", "published"), [
    ({}, "ON"), ({"failures": 1}, "ON"), ({"status": "down"}, "OFF"),
    ({"status": "unknown"}, None), ({"reason": "no_domain"}, None),
])
def test_published_state(change, published):
    assert mqtt.state({**SNAPSHOT, **change}, EN)["published"] == published


def test_state_holds_neither_domain_nor_addresses():
    problem = {"id": "http", "status": "fail", "code": "http_status",
               "params": {"status": 502, "location": "https://secret-domain.example.com/"}}
    data = mqtt.state({**SNAPSHOT, "status": "down", "problem": problem}, EN)
    assert data["details"]["cause"] == "HTTP response (HTTP 502)"
    assert "secret-domain" not in json.dumps(data)


def test_state_without_certificate():
    data = mqtt.state({**SNAPSHOT, "certificate": None, "last_check_at": ""}, EN)
    assert data["certificate_expiring"] is None and data["certificate_expiry"] is None
    assert data["last_check"] is None


def test_discovery_matches_the_state():
    message = mqtt.discovery(EN)
    components = message["components"]
    assert len({c["unique_id"] for c in components.values()}) == len(components)
    state = mqtt.state(SNAPSHOT, EN)
    for component in components.values():
        if "value_template" in component:
            assert re.search(r"value_json\.(\w+)", component["value_template"])[1] in state
    fr = mqtt.discovery(i18n.load_language("fr"))["components"]
    for key, component in components.items():
        assert component["name"] != fr[key]["name"]
        assert component["default_entity_id"] == fr[key]["default_entity_id"]


def test_blueprint_uses_existing_entities():
    class Loader(yaml.SafeLoader):
        pass
    Loader.add_constructor("!input", lambda loader, node: node.value)
    blueprint = yaml.load(BLUEPRINT.read_text(encoding="utf-8"), Loader)  # noqa: S506
    ids = {c["default_entity_id"] for c in mqtt.discovery(EN)["components"].values()}
    inputs = blueprint["blueprint"]["input"]
    defaults = {v["default"] for k, v in inputs.items() if k.endswith("_entity")}
    assert len(defaults) == 3 and defaults <= ids
    triggers = {t["id"] for t in blueprint["triggers"]}
    for lang, messages in blueprint["variables"]["messages"].items():
        assert set(messages) == triggers, lang


@pytest.mark.parametrize("lang", i18n.SUPPORTED_LANGS)
def test_every_status_is_translated(lang):
    texts = i18n.load_language(lang)
    for status in mqtt.STATUSES:
        assert f"mon_mqtt_{status}" in texts


# ---------------------------------------------------------------------------
# Connection, against a real broker
# ---------------------------------------------------------------------------
class RealBroker:
    def __init__(self, tmp):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        passwords = tmp / "passwords"
        passwords.touch(mode=0o600)
        subprocess.run(["mosquitto_passwd", "-b", str(passwords), "test", "right"], check=True)
        self.config = tmp / "mosquitto.conf"
        user = "user root\n" if os.getuid() == 0 else ""
        self.config.write_text(f"listener {self.port} 127.0.0.1\nallow_anonymous false\n"
                               f"password_file {passwords}\n{user}")
        self.start()

    def start(self):
        self.process = subprocess.Popen(["mosquitto", "-c", str(self.config)],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.05)
        pytest.fail("mosquitto did not start")

    def stop(self):
        self.process.terminate()
        self.process.wait(10)

    def client(self):
        return aiomqtt.Client("127.0.0.1", self.port, username="test", password="right")

    async def retained(self) -> dict[str, str]:
        found = {}
        async with self.client() as client:
            await client.subscribe("#")
            try:
                async with asyncio.timeout(0.4):
                    async for message in client.messages:
                        found[str(message.topic)] = message.payload.decode()
            except TimeoutError:
                return found


@pytest.fixture
def broker(tmp_path):
    if not shutil.which("mosquitto"):
        if os.environ.get("TFKM_MQTT_REQUIRED") == "1":
            pytest.fail("mosquitto not installed")
        pytest.skip("mosquitto not installed")
    instance = RealBroker(tmp_path)
    yield instance
    instance.stop()


@pytest.fixture
def bridge(broker, options, monkeypatch, generated_key):
    monkeypatch.setattr(mqtt, "RETRY_DELAY", 0.2)

    async def run(domain, info, pem, dns_server):
        steps = [vars(diagnostic.Step(i, "ok", "x")) for i in diagnostic.STEP_IDS]
        return {"ok": True, "public_ok": True, "verdict": "published_from_ha", "domain": domain,
                "fingerprint": info.fingerprint, "checked_at": "", "steps": steps}
    monkeypatch.setattr(diagnostic, "run", run)
    monitor = monitoring.Monitor(lambda: "secret-domain.example.com", 6)

    def make(enabled=True, password="right"):
        options(mqtt_enabled=enabled, mqtt_host="127.0.0.1", mqtt_port=broker.port,
                mqtt_username="test", mqtt_password=password)
        instance = mqtt.Bridge(monitor, lambda: "en")
        instance.load()
        monitor.on_change = instance.notify
        return instance
    return make


async def _until(check):
    async with asyncio.timeout(10):
        while not check():
            await asyncio.sleep(0.02)


async def _stop(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def test_session_command_and_shutdown(broker, bridge, key_dir):
    async def scenario():
        instance = bridge()
        task = asyncio.create_task(instance.run_forever())
        await _until(lambda: instance.status == mqtt.CONNECTED)
        seen = await broker.retained()
        assert seen[mqtt.AVAILABILITY_TOPIC] == "online"
        assert json.loads(seen[mqtt.STATE_TOPIC])["published"] is None
        async with broker.client() as client:
            await client.publish(mqtt.COMMAND_TOPIC, "ELSE", qos=1)
            await client.publish(mqtt.COMMAND_TOPIC, mqtt.COMMAND_PAYLOAD, qos=1)
        await _until(lambda: instance._monitor.state.status == "ok")
        await asyncio.sleep(0.2)
        seen = await broker.retained()
        assert json.loads(seen[mqtt.STATE_TOPIC])["published"] == "ON"
        everything = json.dumps(seen)
        assert "secret-domain" not in everything and "BEGIN" not in everything
        assert "right" not in everything
        await _stop(task)
        assert (await broker.retained())[mqtt.AVAILABILITY_TOPIC] == "offline"

        # Option turned off: nothing is left behind.
        await asyncio.wait_for(bridge(enabled=False).run_forever(), 10)
        assert await broker.retained() == {}
        assert not (key_dir.parent / mqtt.MARKER).exists()
        await asyncio.wait_for(bridge(enabled=False).run_forever(), 1)  # nothing to do
    asyncio.run(scenario())


def test_wrong_password_then_broker_restart(broker, bridge, caplog):
    async def scenario():
        refused = bridge(password="wrong")
        task = asyncio.create_task(refused.run_forever())
        await _until(lambda: refused.status == mqtt.REFUSED)
        await _stop(task)

        instance = bridge()
        task = asyncio.create_task(instance.run_forever())
        await _until(lambda: instance.status == mqtt.CONNECTED)
        broker.stop()
        await _until(lambda: instance.status == mqtt.UNREACHABLE)
        broker.start()  # empty: nothing was persisted
        await _until(lambda: instance.status == mqtt.CONNECTED)
        assert mqtt.DISCOVERY_TOPIC in await broker.retained()
        await _stop(task)
    asyncio.run(scenario())
    assert "wrong" not in caplog.text


def test_retained_command_is_ignored(broker, bridge):
    async def scenario():
        async with broker.client() as client:
            await client.publish(mqtt.COMMAND_TOPIC, mqtt.COMMAND_PAYLOAD, qos=1, retain=True)
        instance = bridge()
        task = asyncio.create_task(instance.run_forever())
        await _until(lambda: instance.status == mqtt.CONNECTED)
        await asyncio.sleep(0.3)
        assert instance._monitor.state.last_check_at == ""
        await _stop(task)
    asyncio.run(scenario())


def test_no_broker(options, monkeypatch):
    options(mqtt_enabled=True)
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)

    async def scenario():
        instance = mqtt.Bridge(monitoring.Monitor(lambda: "", 6), lambda: "en")
        instance.load()
        task = asyncio.create_task(instance.run_forever())
        await _until(lambda: instance.status == mqtt.NO_BROKER)
        await _stop(task)
    asyncio.run(scenario())


def test_api_reports_the_status(admin_client):
    assert admin_client.get("/api/monitoring").json()["mqtt"] == "off"
    assert main.monitor.on_change == main.bridge.notify
