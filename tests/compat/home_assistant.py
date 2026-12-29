"""Check the assumptions this app makes about Home Assistant (compat.yml, weekly).

Unlike the pytest suite, this reads the current Home Assistant code, so it can
fail without any change here: that is its purpose. Commands:

  resolve            print the current stable Core and Supervisor versions (key=value)
  requirement REF    print the tesla-fleet-api requirement of Core at REF
  core REF           key file, public URL, and a key created by the installed tesla-fleet-api
  supervisor DIR     validate our manifest and translations with a Supervisor checkout
                     (Python and requirements of that checkout); a deprecation warning fails

No Tesla or Home Assistant instance is contacted; keys are throw-away.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[2] / "tesla_fleet_key_manager"
RAW = "https://raw.githubusercontent.com/home-assistant"
KEY_FILE = "tesla_fleet.key"


def fail(message: str) -> None:
    print(f"::error::{message}")
    sys.exit(1)


def fetch(path: str) -> str:
    """GitHub limits the requests of shared runners: wait, then try again (about 2 minutes)."""
    for delay in (5, 15, 30, 60, None):
        try:
            with urllib.request.urlopen(f"{RAW}/{path}", timeout=30) as response:
                return response.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            if delay is None or (err.code != 429 and err.code < 500):
                raise
            print(f"HTTP {err.code} for {path}: new attempt in {delay} s", file=sys.stderr)
        time.sleep(delay)
    raise AssertionError("unreachable")


def resolve() -> None:
    stable = json.loads(fetch("version/master/stable.json"))
    print(f"core={stable['homeassistant']['default']}")
    print(f"supervisor={stable['supervisor']}")


def integration_file(ref: str, name: str) -> str:
    return fetch(f"core/{ref}/homeassistant/components/tesla_fleet/{name}")


def requirement(ref: str) -> None:
    requirements = json.loads(integration_file(ref, "manifest.json"))["requirements"]
    found = [r for r in requirements if re.fullmatch(r"tesla-fleet-api==[\w.]+", r)]
    if len(found) != 1:
        fail(f"Core {ref}: tesla-fleet-api requirement not found in {requirements}")
    print(found[0])


def core(ref: str) -> None:
    sys.path.insert(0, str(ADDON_DIR / "app"))
    from constants import WELL_KNOWN_PATH

    for name in ("config_flow.py", "__init__.py"):
        paths = set(re.findall(r'config\.path\(\s*"([^"]+)"\s*\)', integration_file(ref, name)))
        if paths != {KEY_FILE}:
            fail(f"Core {ref}: {name} uses key file {sorted(paths)}, expected {KEY_FILE}")
    if f"https://{{self.domain}}{WELL_KNOWN_PATH}" not in integration_file(ref, "config_flow.py"):
        fail(f"Core {ref}: the public key URL no longer ends with {WELL_KNOWN_PATH}")
    run_sh = (ADDON_DIR / "rootfs" / "run.sh").read_text(encoding="utf-8")
    if f"/homeassistant/{KEY_FILE}}}" not in run_sh:
        fail(f"run.sh does not read /homeassistant/{KEY_FILE}")

    # Error messages offered by the help of the dashboard.
    template = (ADDON_DIR / "app" / "templates" / "dashboard.html").read_text(encoding="utf-8")
    offered = set(re.findall(r'<option value="(\w+)" data-i18n="ha_says_', template))
    known = set(json.loads(integration_file(ref, "strings.json"))["config"]["error"])
    if not offered or offered - known:
        fail(f"Core {ref}: error messages no longer in the config flow: {offered - known}")
    if known - offered - {"cannot_connect"}:
        fail(f"Core {ref}: error messages without help: {known - offered}")

    # A key created exactly as Home Assistant does must be read and published as is.
    from tesla_fleet_api import TeslaFleetApi

    with tempfile.TemporaryDirectory() as tmp:
        key_path = Path(tmp) / KEY_FILE
        os.environ["DATA_DIR"] = str(Path(tmp) / "keys")
        os.environ["HOME_ASSISTANT_KEY_PATH"] = str(key_path)

        async def create() -> str:
            # No request is made: get_private_key only writes the file.
            api = TeslaFleetApi(session=None, access_token="", server="https://example.invalid")
            await api.get_private_key(str(key_path))
            await api.session.close()
            return api.public_pem

        expected = asyncio.run(create())
        import keys

        info, published = keys.read_key_snapshot()
        if info.source != "home_assistant" or info.state != "ok" or not published:
            fail(f"Core {ref}: key not usable (source={info.source}, state={info.state})")
        if published.decode().strip() != expected.strip():
            fail(f"Core {ref}: the published PEM differs from Home Assistant's")
    print(f"Core {ref}: key file, public URL and generated key OK")


def supervisor(directory: str) -> None:
    sys.path.insert(0, directory)
    import yaml
    from supervisor.apps import validate

    messages: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            messages.append(record.getMessage())

    logging.getLogger().addHandler(Collect(level=logging.WARNING))
    config = yaml.safe_load((ADDON_DIR / "config.yaml").read_text(encoding="utf-8"))
    validated = validate.SCHEMA_APP_CONFIG(config)
    # Unknown keys and invalid map entries are dropped, not refused.
    dropped = set(config) - set(validated)
    if dropped:
        fail(f"Supervisor ignores these manifest keys: {sorted(dropped)}")
    if {m["type"] for m in validated["map"]} != {m["type"] for m in config["map"]}:
        fail(f"Supervisor changed the folder mappings: {validated['map']}")
    for path in sorted((ADDON_DIR / "translations").glob("*.yaml")):
        validate.SCHEMA_APP_TRANSLATIONS(yaml.safe_load(path.read_text(encoding="utf-8")))
    if messages:
        fail("Supervisor warnings: " + " | ".join(messages))
    print("Supervisor: manifest and translations OK, no warning")


COMMANDS = {"resolve": resolve, "requirement": requirement, "core": core, "supervisor": supervisor}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    COMMANDS[sys.argv[1]](*sys.argv[2:])
