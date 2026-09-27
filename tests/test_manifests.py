"""Home Assistant add-on / repository manifests and cross-file consistency."""
from __future__ import annotations

import json
import re

import yaml

from conftest import ADDON_DIR, APP_DIR, REPO_ROOT

CONFIG = yaml.safe_load((ADDON_DIR / "config.yaml").read_text(encoding="utf-8"))
BUILD = yaml.safe_load((ADDON_DIR / "build.yaml").read_text(encoding="utf-8"))


def test_config_required_keys():
    for key in ("name", "version", "slug", "description", "arch"):
        assert CONFIG.get(key), key
    assert re.fullmatch(r"[a-z0-9_]+", CONFIG["slug"])


def test_options_match_schema():
    assert set(CONFIG["options"]) <= set(CONFIG["schema"])


def test_ingress_port_is_not_published():
    published = {str(p).split("/")[0] for p in CONFIG.get("ports", {})}
    assert str(CONFIG["ingress_port"]) not in published


def test_build_covers_every_declared_arch():
    assert set(BUILD["build_from"]) == set(CONFIG["arch"])


def test_arch_lists_are_consistent():
    """config.yaml, Dockerfile label and the CI build matrix announce the same arches."""
    dockerfile = (ADDON_DIR / "Dockerfile").read_text(encoding="utf-8")
    label = re.search(r'io\.hass\.arch="([^"]+)"', dockerfile).group(1)
    assert set(label.split("|")) == set(CONFIG["arch"])
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    )
    matrix = workflow["jobs"]["docker-build"]["strategy"]["matrix"]["arch"]
    assert set(matrix) == set(CONFIG["arch"])


def test_versions_are_consistent():
    version = CONFIG["version"]
    dockerfile = (ADDON_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert f'io.hass.version="{version}"' in dockerfile
    init = (APP_DIR / "__init__.py").read_text(encoding="utf-8")
    assert f'__version__ = "{version}"' in init
    changelog = (ADDON_DIR / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{version}]" in changelog


def test_repository_manifests():
    repo_yaml = yaml.safe_load((REPO_ROOT / "repository.yaml").read_text(encoding="utf-8"))
    assert repo_yaml["name"] and repo_yaml["url"]
    json.loads((REPO_ROOT / "repository.json").read_text(encoding="utf-8"))
    json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))


def test_requirements_are_pinned():
    for line in (APP_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            assert "==" in line, line
