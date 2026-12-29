"""Entities and blueprint in a real Home Assistant Core, with a real MQTT broker.

  python mqtt_entities.py HASS_EXECUTABLE

Run with the Python of the app (requirements.txt, plus aiohttp). HASS_EXECUTABLE is the ``hass``
command of another environment; ``mosquitto`` must be on the PATH. Everything is
local and temporary: throw-away key, a domain that does not exist, random passwords.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiohttp
import httpx
import paho.mqtt.publish

ROOT = Path(__file__).resolve().parents[2]
APP_DIR = ROOT / "tesla_fleet_key_manager" / "app"
BLUEPRINT = Path("tesla_fleet_key_manager/key_alerts.yaml")
PREFIX = "tesla_fleet_key_manager"
PUBLISHED = f"binary_sensor.{PREFIX}_published"
EXPIRING = f"binary_sensor.{PREFIX}_certificate_expiring"
FINGERPRINT = f"sensor.{PREFIX}_key_fingerprint"
EXPECTED = {PUBLISHED, EXPIRING, FINGERPRINT, f"sensor.{PREFIX}_certificate_expiry",
            f"sensor.{PREFIX}_last_check", f"button.{PREFIX}_check"}
CLIENT_ID = "http://127.0.0.1/"


def fail(message: str) -> None:
    print(f"::error::{message}")
    sys.exit(1)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(what: str, check, timeout: float = 60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = check()
        except httpx.TransportError:
            result = None
        if result:
            print(f"ok: {what}")
            return result
        time.sleep(0.3)
    fail(f"timed out: {what}")


class Lab:
    def __init__(self, tmp: Path, hass: str):
        self.tmp, self.hass = tmp, hass
        self.processes: list[subprocess.Popen] = []
        self.mqtt_port, self.http_port, self.ui_port = free_port(), free_port(), free_port()
        self.password = secrets.token_hex(12)
        self.api = httpx.Client(base_url=f"http://127.0.0.1:{self.http_port}", trust_env=False,
                                timeout=30)

    def spawn(self, name: str, command: list[str], **kwargs) -> subprocess.Popen:
        log = (self.tmp / f"{name}.log").open("ab")
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, **kwargs)
        self.processes.append(process)
        return process

    def broker(self) -> None:
        passwords = self.tmp / "passwords"
        passwords.touch(mode=0o600)
        subprocess.run(["mosquitto_passwd", "-b", str(passwords), "test", self.password],
                       check=True)
        config = self.tmp / "mosquitto.conf"
        user = "user root\n" if os.getuid() == 0 else ""
        config.write_text(f"listener {self.mqtt_port} 127.0.0.1\nallow_anonymous false\n"
                          f"password_file {passwords}\n{user}")
        self.spawn("mosquitto", ["mosquitto", "-c", str(config)])

    def publish(self, topic: str, payload: dict) -> None:
        paho.mqtt.publish.single(
            topic, json.dumps(payload), hostname="127.0.0.1", port=self.mqtt_port,
            auth={"username": "test", "password": self.password})

    def home_assistant(self) -> None:
        config = self.tmp / "ha"
        target = config / "blueprints" / "automation" / BLUEPRINT
        target.parent.mkdir(parents=True)
        shutil.copy(ROOT / "blueprints" / "automation" / BLUEPRINT, target)
        (config / "configuration.yaml").write_text(
            f"http:\n  server_host: 127.0.0.1\n  server_port: {self.http_port}\n"
            "api:\nconfig:\n"
            "automation:\n  - alias: Alerts\n    use_blueprint:\n"
            f"      path: {BLUEPRINT}\n      input:\n        language: fr\n")
        # Not the onboarding API: it needs translations, which the source code of the
        # development version does not have.
        subprocess.run([self.hass, "--script", "auth", "-c", str(config), "add", "test",
                        self.password], check=True)
        self.spawn("hass", [self.hass, "-c", str(config)])
        login = wait("Home Assistant started", self._login_flow, 300)
        code = self.api.post(f"/auth/login_flow/{login['flow_id']}", json={
            "client_id": CLIENT_ID, "username": "test", "password": self.password,
        }).json()["result"]
        token = self.api.post("/auth/token", data={
            "client_id": CLIENT_ID, "grant_type": "authorization_code", "code": code}).json()
        self.api.headers["Authorization"] = f"Bearer {token['access_token']}"
        flow = self.api.post("/api/config/config_entries/flow",
                             json={"handler": "mqtt"}, timeout=180).json()
        if flow["type"] == "menu":  # broker or Unix socket (Home Assistant 2027.1)
            flow = self.api.post(f"/api/config/config_entries/flow/{flow['flow_id']}",
                                 json={"next_step_id": "broker"}).json()
        step = {"broker": "127.0.0.1", "port": self.mqtt_port, "username": "test",
                "password": self.password}
        no_tls = {"set_client_cert": False, "set_ca_cert": "off"}
        for section in flow["data_schema"]:
            if section.get("type") == "expandable":
                step[section["name"]] = {f["name"]: no_tls[f["name"]] for f in section["schema"]
                                         if f["name"] in no_tls}
        result = self.api.post(f"/api/config/config_entries/flow/{flow['flow_id']}",
                               json=step).json()
        if result.get("type") != "create_entry":
            fail(f"MQTT integration not configured: {result}")

    def _login_flow(self) -> dict | None:
        response = self.api.post("/auth/login_flow", json={
            "client_id": CLIENT_ID, "handler": ["homeassistant", None],
            "redirect_uri": CLIENT_ID})
        return response.json() if response.status_code == 200 else None

    def app(self, enabled: bool = True) -> subprocess.Popen:
        options = self.tmp / "options.json"
        options.write_text(json.dumps({
            "mqtt_enabled": enabled, "mqtt_host": "127.0.0.1", "mqtt_port": self.mqtt_port,
            "mqtt_username": "test", "mqtt_password": self.password}))
        env = {**os.environ, "TFKM_CONFIG_PATH": str(options), "LANGUAGE": "fr",
               "DATA_DIR": str(self.tmp / "config" / "keys"), "PUBLIC_DOMAIN": "key.invalid",
               "HOME_ASSISTANT_KEY_PATH": str(self.tmp / "none")}
        return self.spawn("app", [sys.executable, "-m", "uvicorn", "main:app", "--host",
                                  "127.0.0.1", "--port", str(self.ui_port)],
                          cwd=APP_DIR, env=env)

    def entities(self) -> dict[str, dict]:
        response = self.api.get("/api/states")
        response.raise_for_status()
        return {s["entity_id"]: s for s in response.json()}

    def state(self, entity_id: str) -> str | None:
        return self.entities().get(entity_id, {}).get("state")


def seed(tmp: Path) -> str:
    """A key, and a monitoring that has already seen it published."""
    os.environ["DATA_DIR"] = str(tmp / "config" / "keys")
    os.environ["HOME_ASSISTANT_KEY_PATH"] = str(tmp / "none")
    sys.path.insert(0, str(APP_DIR))
    import keys
    import monitoring
    import storage

    info = keys.generate_keypair()
    now = datetime.now(UTC)
    stamp = now.isoformat(timespec="seconds")
    storage.write_json(monitoring.path(), {
        "domain": "key.invalid", "fingerprint": info.fingerprint, "status": "ok",
        "since": stamp, "last_check_at": stamp, "last_ok_at": stamp,
        "cert_expires": (now + timedelta(days=60)).date().isoformat()})
    return info.fingerprint


def scenario(lab: Lab) -> None:
    fingerprint = seed(lab.tmp)
    lab.broker()
    lab.home_assistant()
    process = lab.app()
    wait("entities created and available",
         lambda: EXPECTED <= set(lab.entities()) and lab.state(PUBLISHED) == "on")
    entities = lab.entities()
    if entities[FINGERPRINT]["state"] != fingerprint:
        fail("wrong fingerprint")
    if entities[EXPIRING]["state"] != "off":
        fail(f"unexpected certificate state: {entities[EXPIRING]}")
    name = entities[PUBLISHED]["attributes"]["friendly_name"]
    if "Clé publiée" not in name:
        fail(f"entity name not translated: {name}")
    if "key.invalid" in json.dumps(entities):
        fail("the domain is visible in Home Assistant")

    # The button runs a real check, which fails: this domain does not exist.
    last = entities[f"sensor.{PREFIX}_last_check"]["state"]
    time.sleep(1.1)
    lab.api.post("/api/services/button/press",
                 json={"entity_id": f"button.{PREFIX}_check"}).raise_for_status()
    wait("check run by the button", lambda: lab.state(f"sensor.{PREFIX}_last_check") != last)
    wait("cause in the attributes",
         lambda: lab.entities()[PUBLISHED]["attributes"].get("failed_step") == "dns")
    if lab.state(PUBLISHED) != "on":
        fail("one failure must not be an outage")

    # Automations only listen once Home Assistant has finished starting.
    wait("startup finished", lambda: lab.api.get("/api/config").json()["state"] == "RUNNING", 300)
    wait("automation on", lambda: lab.state("automation.alerts") == "on")
    # Blueprint: play an outage, a recovery, an expiring certificate, a new key.
    details = {"cause": "Résolution DNS"}
    base = {"published": "ON", "certificate_expiring": "OFF", "key_fingerprint": fingerprint,
            "certificate_expiry": None, "last_check": None, "details": details}
    for name, change, text in (
        ("outage", {"published": "OFF"}, "n'est plus servie correctement. Résolution DNS"),
        ("recovery", {}, "de nouveau servie"),
        ("certificate", {"certificate_expiring": "ON"}, "expire bientôt"),
        ("key", {"key_fingerprint": "0011223344556677"}, "a changé"),
    ):
        lab.publish(f"{PREFIX}/state", {**base, **change})
        wait(f"blueprint: {name}", lambda text=text: any(
            text in n["message"] for n in notifications(lab)), 20)

    process.terminate()
    process.wait(20)
    wait("unavailable once the app is stopped", lambda: lab.state(PUBLISHED) == "unavailable")
    lab.app(enabled=False)
    wait("removed once the option is off", lambda: not EXPECTED & set(lab.entities()))


def notifications(lab: Lab) -> list[dict]:
    """Persistent notifications, only available over the WebSocket API."""
    async def read() -> list[dict]:
        url = f"http://127.0.0.1:{lab.http_port}/api/websocket"
        async with aiohttp.ClientSession() as session, session.ws_connect(url) as ws:
            await ws.receive_json()
            token = lab.api.headers["Authorization"].removeprefix("Bearer ")
            await ws.send_json({"type": "auth", "access_token": token})
            await ws.receive_json()
            await ws.send_json({"id": 1, "type": "persistent_notification/get"})
            return (await ws.receive_json())["result"]
    return asyncio.run(read())


def main() -> None:
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    with tempfile.TemporaryDirectory(prefix="tfkm-mqtt-") as directory:
        lab = Lab(Path(directory), sys.argv[1])
        try:
            scenario(lab)
        except BaseException:
            for log in sorted(lab.tmp.glob("*.log")):
                print(f"--- {log.name}\n{log.read_text(errors='replace')[-6000:]}")
            raise
        finally:
            for process in lab.processes:
                process.terminate()
            for process in lab.processes:
                try:
                    process.wait(15)
                except subprocess.TimeoutExpired:
                    process.kill()
    print("Entities, button and blueprint work in Home Assistant")


if __name__ == "__main__":
    main()
