"""The Tesla well-known path: exact value, served by both servers, documented once (#2)."""
from __future__ import annotations

import re
import subprocess

import pytest

import constants
import main
import public_server
from conftest import ADDON_DIR, APP_DIR, REPO_ROOT

# Written out literally on purpose: this test must fail if the constant drifts.
OFFICIAL_PATH = "/.well-known/appspecific/com.tesla.3p.public-key.pem"
PATH_RE = re.compile(r"/?\.well-known/appspecific/[A-Za-z0-9._-]+")


def test_constant_is_the_official_tesla_path():
    assert constants.WELL_KNOWN_PATH == OFFICIAL_PATH
    assert OFFICIAL_PATH not in constants.LEGACY_WELL_KNOWN_PATHS


def test_both_servers_use_the_shared_constant():
    assert main.WELL_KNOWN_PATH is constants.WELL_KNOWN_PATH
    assert public_server.WELL_KNOWN_PATH is constants.WELL_KNOWN_PATH
    for module in ("main.py", "public_server.py"):
        source = (APP_DIR / module).read_text(encoding="utf-8")
        assert "com.tesla" not in source, f"{module} hard-codes the Tesla path"


def test_official_path_returns_exact_pem(public_client, generated_key, key_dir):
    resp = public_client.get(OFFICIAL_PATH)
    assert resp.status_code == 200
    assert resp.content == (key_dir / "public.pem").read_bytes()
    assert resp.content.startswith(b"-----BEGIN PUBLIC KEY-----")


def test_dashboard_server_does_not_serve_the_public_key(admin_client, generated_key):
    """Only port 8099 serves the key: the dashboard must never be proxied publicly."""
    assert admin_client.get(OFFICIAL_PATH).status_code == 404


@pytest.mark.parametrize("client_fixture", ["public_client", "admin_client"])
@pytest.mark.parametrize("legacy", constants.LEGACY_WELL_KNOWN_PATHS)
def test_legacy_paths_are_not_served(request, client_fixture, legacy, generated_key):
    client = request.getfixturevalue(client_fixture)
    assert client.get(legacy).status_code == 404


def test_ui_and_api_announce_the_official_path(admin_client, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "ha.example.com")
    status = admin_client.get("/api/status").json()
    assert status["well_known_path"] == OFFICIAL_PATH
    assert status["public_url"] == f"https://ha.example.com{OFFICIAL_PATH}"
    assert OFFICIAL_PATH in admin_client.get("/").text


def _documented_files():
    files = [
        REPO_ROOT / "README.md",
        ADDON_DIR / "README.md",
        ADDON_DIR / "DOCS.md",
        ADDON_DIR / "config.yaml",
        ADDON_DIR / "rootfs" / "run.sh",
        APP_DIR / "templates" / "dashboard.html",
        APP_DIR / "static" / "js" / "app.js",
    ]
    files += sorted((APP_DIR / "translations").glob("*.json"))
    return files


@pytest.mark.parametrize("path", _documented_files(), ids=lambda p: p.name)
def test_documentation_only_mentions_the_official_path(path):
    content = path.read_text(encoding="utf-8")
    for legacy in constants.LEGACY_WELL_KNOWN_PATHS:
        assert legacy not in content
    for found in PATH_RE.findall(content):
        full = "/" + found.lstrip("/")
        # Prefix-only mentions (e.g. "/.well-known/appspecific/") are covered by #5.
        if full.endswith(".pem"):
            assert full == OFFICIAL_PATH, f"{path.name}: {found}"


def test_run_sh_derives_path_from_constant(tmp_path):
    """run.sh must print the path computed from constants.py, not a copy."""
    script = (ADDON_DIR / "rootfs" / "run.sh").read_text(encoding="utf-8")
    assert "com.tesla" not in script
    match = re.search(
        r'^WELL_KNOWN_PATH=\$\(cd "\$\{APP_DIR\}" && (python3 -c \'.*\')\)$', script, re.M
    )
    assert match, "run.sh no longer derives WELL_KNOWN_PATH from constants.py"
    out = subprocess.run(
        ["bash", "-c", match.group(1).replace("python3", "python")],
        cwd=APP_DIR, capture_output=True, text=True, check=True,
    )
    assert out.stdout.strip() == OFFICIAL_PATH
