"""Least-privilege manifest and AppArmor profile (#9)."""
from __future__ import annotations

import re
import shutil
import subprocess

import pytest
import yaml

from conftest import ADDON_DIR

CONFIG = yaml.safe_load((ADDON_DIR / "config.yaml").read_text(encoding="utf-8"))
PROFILE = (ADDON_DIR / "apparmor.txt").read_text(encoding="utf-8")
RUN_SH = (ADDON_DIR / "rootfs" / "run.sh").read_text(encoding="utf-8")


def _child_profile() -> str:
    match = re.search(r"profile tesla_fleet_key_manager_app [^{]*\{(.*?)\n  \}", PROFILE, re.S)
    assert match, "child profile not found"
    return match.group(1)


def _rules(block: str) -> list[str]:
    lines = (line.strip() for line in block.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def test_no_global_home_assistant_config_write_access():
    maps = CONFIG["map"]
    assert all(isinstance(m, dict) for m in maps), "use the typed map syntax"
    by_type = {m["type"]: m for m in maps}
    assert set(by_type) == {"app_config", "homeassistant_config"}
    assert by_type["app_config"]["read_only"] is False
    assert by_type["homeassistant_config"]["read_only"] is True


def test_unused_privileges_are_not_requested():
    for key in ("hassio_api", "homeassistant_api", "auth_api", "host_network", "privileged",
                "full_access", "docker_api", "host_pid", "devices", "gpio", "usb", "uart"):
        assert not CONFIG.get(key), key
    assert CONFIG.get("apparmor", True) is True


def test_no_deprecated_map_type():
    """Renamed in Supervisor 2026.07; compat.yml checks the current Supervisor."""
    assert not {m["type"] for m in CONFIG["map"]} & {
        "config", "addons", "addon_config", "all_addon_configs"
    }


def test_profile_name_matches_slug():
    assert re.search(rf"^profile {CONFIG['slug']} flags=", PROFILE, re.M)
    assert f"/run.sh cx -> {CONFIG['slug']}_app," in PROFILE


def test_healthcheck_runs_in_the_confined_child_profile():
    """The Docker HEALTHCHECK is exec'd under the outer profile, which has no network (#12)."""
    assert f"/healthcheck.sh cx -> {CONFIG['slug']}_app," in PROFILE
    outer = PROFILE.split("profile tesla_fleet_key_manager_app", 1)[0]
    assert "network" not in " ".join(_rules(outer))


def test_child_profile_cannot_write_home_assistant_config():
    rules = _rules(_child_profile())
    ha_rules = [r for r in rules if r.startswith("/homeassistant")]
    assert ha_rules, "legacy migration path missing"
    for rule in ha_rules:
        path, perms = rule.rstrip(",").rsplit(" ", 1)
        assert set(perms) <= {"r"}, rule
        assert path in ("/homeassistant/", "/homeassistant/tesla_fleet.key",
                        "/homeassistant/tesla_fleet/",
                        "/homeassistant/tesla_fleet/**"), rule
    assert "file," not in rules  # no blanket file access for the add-on itself


def test_child_profile_allows_what_run_sh_executes():
    rules = " ".join(_rules(_child_profile()))
    for binary in ("/usr/bin/env mrix", "/bin/bash mrix", "/bin/busybox mrix",
                   "/usr/bin/jq mrix", "/usr/bin/curl mrix",
                   "/usr/local/bin/python3* mrix", "/healthcheck.sh rix"):
        assert binary in rules, binary
    assert "/config/** rwk" in rules
    assert "/app/** r" in rules


def test_run_sh_paths_are_covered_by_the_profile():
    data_dir = re.search(r'^DATA_DIR="\$\{TFKM_DATA_DIR:-(\S+)\}"$', RUN_SH, re.M).group(1)
    legacy = re.search(
        r'^LEGACY_DATA_DIR="\$\{TFKM_LEGACY_DATA_DIR:-(\S+)\}"$', RUN_SH, re.M
    ).group(1)
    assert data_dir.startswith("/config/")
    assert legacy == "/homeassistant/tesla_fleet"
    assert "python3 -m migration" in RUN_SH
    # The migration runs before the servers start.
    assert RUN_SH.index("python3 -m migration") < RUN_SH.index("uvicorn public_server:app")


@pytest.mark.skipif(not shutil.which("apparmor_parser"), reason="apparmor_parser not installed")
def test_profile_compiles(tmp_path):
    renamed = tmp_path / "profile"
    # The Supervisor prefixes the profile name with the repository hash.
    renamed.write_text(PROFILE.replace(
        "profile tesla_fleet_key_manager flags", "profile 0a1b2c3d_tesla_fleet_key_manager flags"
    ))
    for path in (ADDON_DIR / "apparmor.txt", renamed):
        result = subprocess.run(
            ["apparmor_parser", "-Q", "-K", "--skip-kernel-load", str(path)],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
