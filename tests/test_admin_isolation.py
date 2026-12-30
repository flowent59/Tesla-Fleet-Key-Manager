"""The dashboard (8100) is Ingress-only; the public server (8099) is minimal (#3)."""
from __future__ import annotations

import re

import pytest
import yaml

import constants
import ingress
import main
import public_server
from conftest import ADDON_DIR, SUPERVISOR_IP

RUN_SH = (ADDON_DIR / "rootfs" / "run.sh").read_text(encoding="utf-8")
CONFIG = yaml.safe_load((ADDON_DIR / "config.yaml").read_text(encoding="utf-8"))

ADMIN_REQUESTS = [
    ("GET", "/"),
    ("GET", "/api/status"),
    ("GET", "/api/health"),
    ("GET", "/api/key/public.pem"),
    ("GET", "/api/qr/pairing"),
    ("GET", "/static/js/app.js"),
    ("POST", "/api/key/generate"),
    ("POST", "/api/key/regenerate"),
    ("POST", "/api/test"),
]

OUTSIDERS = [
    "192.168.1.50",  # LAN client hitting the container directly
    "172.30.32.1",  # Home Assistant Core / hassio network gateway
    "172.30.33.7",  # another add-on on the hassio network
    "127.0.0.1",  # a process inside the container
    "::1",
    "2001:db8::1",
    "not-an-ip",
]


LOOPBACK = ("127.0.0.1", "::1")


@pytest.mark.parametrize("peer", OUTSIDERS)
@pytest.mark.parametrize(("method", "path"), ADMIN_REQUESTS)
def test_non_ingress_peers_are_rejected(admin_client_from, peer, method, path):
    if (method, path) == ("GET", "/api/health") and peer in LOOPBACK:
        pytest.skip("container health check, see test_loopback_may_only_read_health")
    resp = admin_client_from(peer).request(method, path)
    assert resp.status_code == 403
    assert "PUBLIC KEY" not in resp.text


@pytest.mark.parametrize("peer", LOOPBACK)
def test_loopback_may_only_read_health(admin_client_from, peer):
    """/healthcheck.sh runs inside the container (#12): only GET /api/health is open to it."""
    client = admin_client_from(peer)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.text == "ok"
    for method, path in ADMIN_REQUESTS:
        if (method, path) != ("GET", "/api/health"):
            assert client.request(method, path).status_code == 403, (method, path)
    assert client.post("/api/health").status_code == 403
    assert client.get("/api/health/").status_code == 403
    assert client.get("/api/healthz").status_code == 403


@pytest.mark.parametrize("peer", ["192.168.1.50", "172.30.33.7", "172.30.32.1", "2001:db8::1"])
def test_health_is_not_open_to_other_peers(admin_client_from, peer):
    assert admin_client_from(peer).get("/api/health").status_code == 403


def test_rejected_generation_does_not_touch_keys(admin_client_from, key_dir):
    client = admin_client_from("192.168.1.50")
    assert client.post("/api/key/generate").status_code == 403
    assert client.post("/api/key/regenerate").status_code == 403
    assert not (key_dir / "private.pem").exists()


def test_rejected_regeneration_keeps_existing_key(admin_client_from, generated_key, key_dir):
    before = (key_dir / "private.pem").read_bytes()
    assert admin_client_from("172.30.33.7").post("/api/key/regenerate").status_code == 403
    assert (key_dir / "private.pem").read_bytes() == before


@pytest.mark.parametrize(
    "header",
    ["X-Forwarded-For", "X-Real-IP", "Forwarded", "X-Ingress-Path", "X-Hass-Source"],
)
def test_spoofed_headers_do_not_grant_access(admin_client_from, header):
    value = f"for={SUPERVISOR_IP}" if header == "Forwarded" else SUPERVISOR_IP
    client = admin_client_from("192.168.1.50")
    assert client.post("/api/key/regenerate", headers={header: value}).status_code == 403


@pytest.mark.parametrize("peer", [SUPERVISOR_IP, f"::ffff:{SUPERVISOR_IP}"])
def test_supervisor_ingress_is_allowed(admin_client_from, peer):
    client = admin_client_from(peer)
    assert client.get("/").status_code == 200
    assert client.post("/api/key/generate").json()["exists"] is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("172.30.32.2", "172.30.32.2"),
        ("::ffff:172.30.32.2", "172.30.32.2"),
        ("fe80::1%eth0", "fe80::1"),
        ("", None),
        (None, None),
        ("testclient", None),
    ],
)
def test_normalize_ip(raw, expected):
    assert ingress.normalize_ip(raw) == expected


def test_no_permissive_cors(admin_client):
    preflight = admin_client.options(
        "/api/key/regenerate",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in preflight.headers
    resp = admin_client.get("/api/status", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in resp.headers


def test_dashboard_has_no_public_key_route():
    paths = {getattr(r, "path", None) for r in main.app.routes}
    assert constants.WELL_KNOWN_PATH not in paths


def test_public_server_exposes_only_key_and_health():
    routes = {
        (r.path, frozenset(r.methods or ()))
        for r in public_server.app.routes
        if hasattr(r, "methods")
    }
    assert routes == {
        (constants.WELL_KNOWN_PATH, frozenset({"GET"})),
        ("/health", frozenset({"GET"})),
    }


def test_public_server_has_no_api_docs():
    assert public_server.app.openapi_url is None
    assert public_server.app.docs_url is None


def test_dashboard_port_is_not_published():
    published = {str(p).split("/")[0] for p in CONFIG.get("ports", {})}
    assert published == {"8099"}
    assert CONFIG["ingress"] is True
    assert CONFIG["ingress_port"] == 8100


def test_run_sh_dashboard_flags():
    block = re.search(r"python3 -m uvicorn main:app(.*?)&\n", RUN_SH, re.S)
    assert block, "dashboard uvicorn command not found in run.sh"
    flags = block.group(1)
    assert '--port "${UI_PORT}"' in flags
    assert 'UI_PORT="${TFKM_UI_PORT:-8100}"' in RUN_SH
    assert "--no-proxy-headers" in flags
    assert "--forwarded-allow-ips" not in flags
