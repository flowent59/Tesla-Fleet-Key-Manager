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
    assert 'io.hass.arch="${BUILD_ARCH}"' in dockerfile
    platforms = {"amd64": "linux/amd64", "aarch64": "linux/arm64"}
    for workflow, job in (("build.yml", "docker-build"), ("release.yml", "build")):
        matrix = _workflow(workflow)["jobs"][job]["strategy"]["matrix"]["include"]
        assert {entry["arch"] for entry in matrix} == set(CONFIG["arch"]), workflow
        for entry in matrix:
            assert entry["platform"] == platforms[entry["arch"]], (workflow, entry)
    publish = _workflow("release.yml")["jobs"]["publish"]["strategy"]["matrix"]["arch"]
    assert set(publish) == set(CONFIG["arch"])


def _workflow(name="build.yml"):
    return yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    )


def test_all_arches_use_the_same_base_image_tag():
    tags = {image.rsplit(":", 1)[1] for image in BUILD["build_from"].values()}
    assert len(tags) == 1, BUILD["build_from"]
    for arch, image in BUILD["build_from"].items():
        assert image.startswith(f"ghcr.io/home-assistant/{arch}-base-python:"), image


def test_ci_tests_with_the_image_python_version():
    image_python = re.search(
        r"base-python:(\d+\.\d+)-", next(iter(BUILD["build_from"].values()))
    ).group(1)
    for name, job in _workflow("build.yml")["jobs"].items():
        for step in job.get("steps", []):
            if "setup-python" in str(step.get("uses", "")):
                version = str(step["with"]["python-version"])
                assert version == image_python, f"job {name}: {version} != {image_python}"


def _pins(path):
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            name, _, version = line.partition("==")
            pins[re.sub(r"\[.*\]", "", name).lower().replace("_", "-")] = version
    return pins


def test_lock_file_matches_direct_requirements():
    """requirements.txt must be regenerated whenever requirements.in changes."""
    direct = _pins(APP_DIR / "requirements.in")
    locked = _pins(APP_DIR / "requirements.txt")
    assert direct, "requirements.in is empty"
    for name, version in direct.items():
        assert version, f"{name} must be pinned in requirements.in"
        assert locked.get(name) == version, f"{name}: .in {version} != lock {locked.get(name)}"


def test_unused_dependencies_are_not_installed():
    locked = _pins(APP_DIR / "requirements.txt")
    # No form/file upload in the app; [standard] extras need compilers on some arches.
    for name in ("python-multipart", "watchfiles", "httptools", "uvloop"):
        assert name not in locked, name


def test_versions_are_consistent():
    version = CONFIG["version"]
    dockerfile = (ADDON_DIR / "Dockerfile").read_text(encoding="utf-8")
    # The Supervisor and the workflows pass BUILD_VERSION (= config.yaml version).
    assert 'io.hass.version="${BUILD_VERSION}"' in dockerfile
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
