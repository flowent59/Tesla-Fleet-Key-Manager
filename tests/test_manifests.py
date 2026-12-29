"""Home Assistant add-on / repository manifests and cross-file consistency."""
from __future__ import annotations

import re

import yaml

from conftest import ADDON_DIR, APP_DIR, REPO_ROOT

CONFIG = yaml.safe_load((ADDON_DIR / "config.yaml").read_text(encoding="utf-8"))
DOCKERFILE = (ADDON_DIR / "Dockerfile").read_text(encoding="utf-8")
FROM_IMAGE = re.search(r"^FROM\s+(\S+)", DOCKERFILE, re.M).group(1)


def test_config_required_keys():
    for key in ("name", "version", "slug", "description", "arch"):
        assert CONFIG.get(key), key
    assert re.fullmatch(r"[a-z0-9_]+", CONFIG["slug"])


def test_options_match_schema():
    assert set(CONFIG["options"]) <= set(CONFIG["schema"])


def test_option_translations_cover_every_option_and_port():
    """Configuration tab of Home Assistant: same keys in every language."""
    paths = sorted((ADDON_DIR / "translations").glob("*.yaml"))
    assert [p.stem for p in paths] == ["en", "fr"]
    for path in paths:
        translation = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert set(translation) == {"configuration", "network"}, path.name
        assert set(translation["configuration"]) == set(CONFIG["schema"]), path.name
        assert set(translation["network"]) == set(CONFIG["ports"]), path.name
        for option in translation["configuration"].values():
            assert option["name"] and option["description"], path.name


def test_marked_experimental_below_1_0_0():
    assert (CONFIG.get("stage") == "experimental") == CONFIG["version"].startswith("0.")


def test_ingress_port_is_not_published():
    published = {str(p).split("/")[0] for p in CONFIG.get("ports", {})}
    assert str(CONFIG["ingress_port"]) not in published


def test_no_legacy_build_yaml():
    """Supervisor >= 2026.04 ignores build.yaml: the Dockerfile is the only source."""
    assert not (ADDON_DIR / "build.yaml").exists()


def test_base_image_is_pinned_multi_arch_and_literal():
    # Literal FROM: older Supervisors pass a BUILD_FROM (without Python) that
    # must not be able to replace the base image.
    assert "$" not in FROM_IMAGE
    assert FROM_IMAGE.startswith("ghcr.io/home-assistant/base-python:"), FROM_IMAGE
    assert not FROM_IMAGE.endswith(":latest")
    assert re.fullmatch(
        r"ghcr\.io/home-assistant/base-python:\d+\.\d+-alpine\d+\.\d+@sha256:[0-9a-f]{64}",
        FROM_IMAGE,
    )
    assert len(re.findall(r"^FROM\s", DOCKERFILE, re.M)) == 1


def test_arch_lists_are_consistent():
    """config.yaml, Dockerfile label and the CI build matrix announce the same arches."""
    dockerfile = (ADDON_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert 'io.hass.arch="${BUILD_ARCH}"' in dockerfile
    assert 'io.hass.type="app"' in dockerfile
    platforms = {"amd64": "linux/amd64", "aarch64": "linux/arm64"}
    for workflow, job in (("build.yml", "docker-build"), ("release.yml", "build")):
        matrix = _workflow(workflow)["jobs"][job]["strategy"]["matrix"]["include"]
        assert {entry["arch"] for entry in matrix} == set(CONFIG["arch"]), workflow
        for entry in matrix:
            assert entry["platform"] == platforms[entry["arch"]], (workflow, entry)
    publish_run = " ".join(
        str(step.get("run", "")) for step in _workflow("release.yml")["jobs"]["publish"]["steps"]
    )
    loop = re.search(r"for arch in ([\w ]+);", publish_run)
    assert loop and set(loop.group(1).split()) == set(CONFIG["arch"])


def _workflow(name="build.yml"):
    return yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    )


def test_ci_tests_with_the_image_python_version():
    image_python = re.search(r"base-python:(\d+\.\d+)-", FROM_IMAGE).group(1)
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
    constants = (APP_DIR / "constants.py").read_text(encoding="utf-8")
    assert f'VERSION = "{version}"' in constants
    main = (APP_DIR / "main.py").read_text(encoding="utf-8")
    assert "version=VERSION" in main and '"version": VERSION' in main
    changelog = (ADDON_DIR / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{version}]" in changelog


def test_repository_manifests():
    repo_yaml = yaml.safe_load((REPO_ROOT / "repository.yaml").read_text(encoding="utf-8"))
    assert repo_yaml["name"] and repo_yaml["url"]
    assert not (REPO_ROOT / "repository.json").exists()
    assert not (REPO_ROOT / "hacs.json").exists()


def test_requirements_are_pinned():
    for line in (APP_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            assert "==" in line, line


def test_dockerfile_lifecycle_settings():
    """#12: run.sh receives `docker stop`, and the Supervisor sees the servers' health."""
    assert re.search(r"^\s+S6_CMD_RECEIVE_SIGNALS=1 \\$", DOCKERFILE, re.M)
    healthcheck = re.search(r"^HEALTHCHECK (.*?)\n\s+CMD \[\"/healthcheck.sh\"\]$", DOCKERFILE,
                            re.M | re.S)
    assert healthcheck, "HEALTHCHECK running /healthcheck.sh not found"
    options = dict(re.findall(r"--([a-z-]+)=(\S+)", healthcheck.group(1)))
    assert set(options) == {"interval", "timeout", "start-period", "retries"}
    # --start-interval needs Docker 25+: not used, the Supervisor may build with an older one.
    assert "chmod a+x /run.sh /healthcheck.sh" in DOCKERFILE
    assert CONFIG.get("init") is False  # s6-overlay (/init) is PID 1, it reaps orphans
