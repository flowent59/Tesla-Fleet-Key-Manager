"""Optional Home Assistant entities, through MQTT discovery.

Off by default (``mqtt_enabled`` option). When on, the state of the monitoring
(``monitoring.py``) is published to the MQTT broker, where Home Assistant's MQTT
integration finds one device with a few entities and a *Check now* button.

* Broker: the ``mqtt_host`` option, else the broker that the Supervisor announces
  to apps (``services: mqtt:want``, e.g. the Mosquitto app). No Home Assistant API
  access is needed.
* Published: what the monitoring knows, i.e. states, dates and the public
  fingerprint. Never a private key, a token, or the domain.
* The only command accepted runs a check. It changes nothing.
* Turning the option off removes the device from Home Assistant at the next start.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import ssl
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

import aiomqtt
import httpx

import i18n
import keys as keys_module
from constants import VERSION
from monitoring import STATUS_DOWN, STATUS_OK, Monitor

logger = logging.getLogger(__name__)

OBJECT_ID = "tesla_fleet_key_manager"
DISCOVERY_TOPIC = f"homeassistant/device/{OBJECT_ID}/config"
STATE_TOPIC = f"{OBJECT_ID}/state"
AVAILABILITY_TOPIC = f"{OBJECT_ID}/availability"
COMMAND_TOPIC = f"{OBJECT_ID}/check"
COMMAND_PAYLOAD = "PRESS"
# Remembers that entities were created, to remove them once the option is off.
MARKER = "mqtt-entities"

SUPERVISOR_URL = "http://supervisor/services/mqtt"
TIMEOUT = 10.0
RETRY_DELAY = 30.0
# "Certificate expiring" depends on the date: refreshed even without a check.
REFRESH = 900.0

OFF, CONNECTING, CONNECTED = "off", "connecting", "connected"
NO_BROKER, REFUSED, UNREACHABLE = "no_broker", "refused", "unreachable"
STATUSES = (OFF, CONNECTING, CONNECTED, NO_BROKER, REFUSED, UNREACHABLE)

# Overridable in tests (Supervisor API).
_supervisor_transport: httpx.AsyncBaseTransport | None = None


@dataclass
class Broker:
    host: str
    port: int = 1883
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    tls: bool = False


@dataclass
class Options:
    enabled: bool = False
    broker: Broker | None = None  # None: ask the Supervisor


def options_path() -> Path:
    return Path(os.environ.get("TFKM_CONFIG_PATH", "/data/options.json"))


def load_options() -> Options:
    """Read here, not through run.sh: the password stays out of the environment."""
    try:
        data = json.loads(options_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Options()
    if not isinstance(data, dict):
        return Options()
    host = str(data.get("mqtt_host") or "").strip()
    broker = None
    if host:
        tls = data.get("mqtt_tls") is True
        broker = Broker(
            host=host, port=int(data.get("mqtt_port") or (8883 if tls else 1883)),
            username=data.get("mqtt_username") or None,
            password=data.get("mqtt_password") or None, tls=tls)
    return Options(enabled=data.get("mqtt_enabled") is True, broker=broker)


async def supervisor_broker() -> Broker | None:
    """Broker announced by the Supervisor, or None."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    try:
        async with httpx.AsyncClient(
            transport=_supervisor_transport, trust_env=False, timeout=TIMEOUT
        ) as client:
            response = await client.get(
                SUPERVISOR_URL, headers={"Authorization": f"Bearer {token}"})
        data = response.json()["data"] if response.status_code == 200 else {}
        if not data.get("host"):
            return None
        return Broker(host=data["host"], port=int(data["port"]),
                      username=data.get("username") or None,
                      password=data.get("password") or None, tls=bool(data.get("ssl")))
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.debug("Supervisor MQTT service not available (%s)", type(exc).__name__)
        return None


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------
def discovery(texts: dict[str, str]) -> dict:
    """One device with its entities (Home Assistant's MQTT *device discovery*)."""
    def entity(platform: str, key: str, **config: object) -> dict:
        return {
            "platform": platform,
            "unique_id": f"{OBJECT_ID}_{key}",
            # Entity id independent of the language: the blueprint relies on it.
            "default_entity_id": f"{platform}.{OBJECT_ID}_{key}",
            "name": texts[f"entity_{key}"],
            **config,
        }

    def value(key: str) -> dict:
        return {"state_topic": STATE_TOPIC, "value_template": f"{{{{ value_json.{key} }}}}"}

    return {
        "device": {
            "identifiers": [OBJECT_ID],
            "name": "Tesla Fleet Key Manager",
            "sw_version": VERSION,
        },
        "origin": {
            "name": "Tesla Fleet Key Manager",
            "sw_version": VERSION,
            "support_url": "https://github.com/flowent59/Tesla-Fleet-Key-Manager",
        },
        "availability_topic": AVAILABILITY_TOPIC,
        "components": {
            "published": entity(
                "binary_sensor", "published", device_class="connectivity",
                json_attributes_topic=STATE_TOPIC,
                json_attributes_template="{{ value_json.details | tojson }}",
                **value("published")),
            "certificate_expiring": entity(
                "binary_sensor", "certificate_expiring", device_class="problem",
                **value("certificate_expiring")),
            "certificate_expiry": entity(
                "sensor", "certificate_expiry", device_class="date",
                entity_category="diagnostic", **value("certificate_expiry")),
            "key_fingerprint": entity(
                "sensor", "key_fingerprint", icon="mdi:key-variant",
                entity_category="diagnostic", **value("key_fingerprint")),
            "last_check": entity(
                "sensor", "last_check", device_class="timestamp",
                entity_category="diagnostic", **value("last_check")),
            "check": entity(
                "button", "check", icon="mdi:refresh", entity_category="diagnostic",
                command_topic=COMMAND_TOPIC, payload_press=COMMAND_PAYLOAD),
        },
    }


def state(snapshot: dict, texts: dict[str, str]) -> dict:
    """State of the entities. None is rendered as "None": unknown in Home Assistant."""
    def on_off(value: bool | None) -> str | None:
        return None if value is None else "ON" if value else "OFF"

    published = None
    if not snapshot["reason"]:
        published = {STATUS_OK: True, STATUS_DOWN: False}.get(snapshot["status"])
    certificate = snapshot["certificate"]
    problem = snapshot["problem"]
    cause = None
    if problem:
        # Neither host names nor addresses: only the step and its short explanation.
        cause = texts.get(f"diag_step_{problem['id']}", problem["id"])
        status = problem["params"].get("status")
        if status:
            cause += f" (HTTP {status})"
    return {
        "published": on_off(published),
        "certificate_expiring": on_off(certificate["warning"] if certificate else None),
        "certificate_expiry": certificate["expires"] if certificate else None,
        "key_fingerprint": snapshot["fingerprint"],
        "last_check": snapshot["last_check_at"] or None,
        "details": {
            "since": snapshot["since"] or None,
            "failed_checks": snapshot["failures"],
            "failed_step": problem["id"] if problem else None,
            "error": problem["code"] if problem else None,
            "cause": cause,
        },
    }


# ---------------------------------------------------------------------------
# Connection
# ---------------------------------------------------------------------------
class Bridge:
    """Keeps the entities up to date for as long as the dashboard runs."""

    def __init__(self, monitor: Monitor, language: Callable[[], str]):
        self._monitor = monitor
        self._language = language
        self._changed = asyncio.Event()
        self.options = Options()
        self.status = OFF

    def load(self) -> None:
        self.options = load_options()
        self.status = CONNECTING if self.options.enabled else OFF
        self._changed = asyncio.Event()

    def notify(self) -> None:
        """The monitoring or the language changed."""
        self._changed.set()

    async def run_forever(self) -> None:
        if not self.options.enabled and not _marker().exists():
            return
        while True:
            try:
                broker = self.options.broker or await supervisor_broker()
                if broker is None:
                    self._set_status(NO_BROKER)
                elif self.options.enabled:
                    await self._session(broker)
                else:
                    await self._remove_entities(broker)
                    return
            except aiomqtt.MqttError as exc:
                self._set_status(_failure(exc))
            except Exception as exc:  # noqa: BLE001 - never ends the dashboard
                logger.debug("MQTT session ended (%s)", type(exc).__name__)
                self._set_status(UNREACHABLE)
            await asyncio.sleep(RETRY_DELAY)

    def _set_status(self, status: str) -> None:
        if not self.options.enabled or status == self.status:
            return
        self.status = status
        if status == CONNECTED:
            logger.info("MQTT: connected, Home Assistant entities are published")
        else:
            logger.warning("MQTT: %s, retrying every %d s", {
                NO_BROKER: "no broker (install the Mosquitto app or set mqtt_host)",
                REFUSED: "the broker refused the user name or password",
            }.get(status, "the broker cannot be reached"), RETRY_DELAY)

    def _client(self, broker: Broker) -> aiomqtt.Client:
        return aiomqtt.Client(
            broker.host, broker.port, username=broker.username, password=broker.password,
            identifier=OBJECT_ID, timeout=TIMEOUT,
            tls_context=ssl.create_default_context() if broker.tls else None,
            will=aiomqtt.Will(AVAILABILITY_TOPIC, "offline", qos=1, retain=True),
        )

    async def _session(self, broker: Broker) -> None:
        async with self._client(broker) as client:
            await client.subscribe(COMMAND_TOPIC, qos=1)
            # Before anything is retained by the broker: it can always be removed.
            await asyncio.to_thread(_marker().touch)
            sent: dict[str, str] = {}
            await self._publish(client, sent)
            await client.publish(AVAILABILITY_TOPIC, "online", qos=1, retain=True)
            self._set_status(CONNECTED)
            tasks = [asyncio.create_task(self._publish_changes(client, sent)),
                     asyncio.create_task(self._listen(client))]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()  # raises MqttError when the connection is lost
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                # A clean disconnection does not send the will.
                with suppress(aiomqtt.MqttError, TimeoutError):
                    await asyncio.wait_for(client.publish(
                        AVAILABILITY_TOPIC, "offline", qos=1, retain=True), 2)

    async def _publish_changes(self, client: aiomqtt.Client, sent: dict[str, str]) -> None:
        while True:
            with suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), REFRESH)
            self._changed.clear()
            await self._publish(client, sent)

    async def _publish(self, client: aiomqtt.Client, sent: dict[str, str]) -> None:
        texts = await asyncio.to_thread(lambda: i18n.load_language(self._language()))
        messages = {
            DISCOVERY_TOPIC: discovery(texts),
            STATE_TOPIC: state(await self._monitor.snapshot(), texts),
        }
        for topic, message in messages.items():
            payload = json.dumps(message, ensure_ascii=False)
            if sent.get(topic) != payload:
                await client.publish(topic, payload, qos=1, retain=True)
                sent[topic] = payload

    async def _listen(self, client: aiomqtt.Client) -> None:
        async for message in client.messages:
            # A retained command would run again at every connection.
            if message.payload == COMMAND_PAYLOAD.encode() and not message.retain:
                await self._monitor.check_now()

    async def _remove_entities(self, broker: Broker) -> None:
        async with self._client(broker) as client:
            for topic in (DISCOVERY_TOPIC, STATE_TOPIC, AVAILABILITY_TOPIC):
                await client.publish(topic, b"", qos=1, retain=True)
        await asyncio.to_thread(_marker().unlink, missing_ok=True)
        logger.info("MQTT: Home Assistant entities removed (mqtt_enabled is off)")


def _marker() -> Path:
    return keys_module.DATA_DIR.parent / MARKER


def _failure(exc: aiomqtt.MqttError) -> str:
    # MQTT 3.1.1: 4 = bad user name or password, 5 = not authorised
    # (paho reports them as 134 and 135).
    code = getattr(exc, "rc", None)
    return REFUSED if getattr(code, "value", code) in (4, 5, 134, 135) else UNREACHABLE
