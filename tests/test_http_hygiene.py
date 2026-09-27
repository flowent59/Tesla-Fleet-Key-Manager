"""Security headers, error hygiene, input limits and log samples (#13)."""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys

import pytest

import constants
import keys as keys_module
import main
import security
from conftest import ADDON_DIR, APP_DIR

TEMPLATE = (APP_DIR / "templates" / "dashboard.html").read_text(encoding="utf-8")
APP_JS = (APP_DIR / "static" / "js" / "app.js").read_text(encoding="utf-8")


def _assert_headers(resp, expected):
    for name, value in expected.items():
        assert resp.headers.get(name) == value, (resp.request.url, name)


# ---------------------------------------------------------------------------
# Security headers
# ---------------------------------------------------------------------------
DASHBOARD_REQUESTS = [
    ("GET", "/", 200),
    ("GET", "/api/status", 200),
    ("GET", "/api/key/backups", 200),
    ("GET", "/static/js/app.js", 200),
    ("GET", "/static/css/style.css", 200),
    ("GET", "/api/key/public.pem", 404),  # no key yet
    ("GET", "/api/nope", 404),
    ("POST", "/api/key/regenerate", 422),
    ("PUT", "/api/status", 405),
]


@pytest.mark.parametrize(("method", "path", "status"), DASHBOARD_REQUESTS)
def test_every_dashboard_response_has_the_security_headers(admin_client, method, path, status):
    resp = admin_client.request(method, path)
    assert resp.status_code == status
    _assert_headers(resp, security.DASHBOARD_HEADERS)
    if path.startswith("/static/"):
        assert "no-store" not in resp.headers.get("cache-control", "")
    else:
        assert resp.headers["cache-control"] == "no-store"


def test_rejected_and_oversized_requests_also_have_the_headers(admin_client_from, admin_client):
    rejected = admin_client_from("192.168.1.50").get("/")
    assert rejected.status_code == 403
    _assert_headers(rejected, security.DASHBOARD_HEADERS)
    too_large = admin_client.post("/api/test", content=b"{" + b" " * 20000 + b"}",
                                  headers={"content-type": "application/json"})
    assert too_large.status_code == 413
    _assert_headers(too_large, security.DASHBOARD_HEADERS)


@pytest.mark.parametrize(("method", "path", "status"), [
    ("GET", constants.WELL_KNOWN_PATH, 404),
    ("GET", "/health", 200),
    ("GET", "/", 404),
    ("GET", "/api/status", 404),
    ("POST", constants.WELL_KNOWN_PATH, 405),
])
def test_every_public_response_has_the_security_headers(public_client, method, path, status):
    resp = public_client.request(method, path)
    assert resp.status_code == status
    _assert_headers(resp, security.PUBLIC_HEADERS)
    assert resp.headers["cache-control"] == "no-store"


def test_public_key_response_keeps_its_own_headers(public_client, generated_key):
    resp = public_client.get(constants.WELL_KNOWN_PATH)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/x-pem-file"
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers.get_list("x-content-type-options") == ["nosniff"]
    _assert_headers(resp, security.PUBLIC_HEADERS)


def test_csp_has_no_unsafe_source():
    for csp in (security.DASHBOARD_CSP, security.PUBLIC_HEADERS["Content-Security-Policy"]):
        assert "unsafe" not in csp
        assert "*" not in csp
        assert "http" not in csp


def test_dashboard_markup_needs_no_inline_style_or_script():
    """style-src has no 'unsafe-inline': the template must not rely on it."""
    assert not re.search(r"\sstyle\s*=", TEMPLATE)
    assert "<style" not in TEMPLATE
    # Only external scripts, plus JSON data blocks (never executed).
    for tag in re.findall(r"<script[^>]*>", TEMPLATE):
        assert re.search(r'\ssrc="static/', tag) or 'type="application/json"' in tag, tag
    assert not re.search(r"\son[a-z]+\s*=", TEMPLATE)  # inline event handlers
    assert not re.search(r"setAttribute\(\s*['\"]style|\.cssText|innerHTML", APP_JS)


@pytest.mark.parametrize("client_name", ["admin_client", "public_client"])
def test_no_cors_headers_even_for_a_cross_origin_request(request, client_name):
    client = request.getfixturevalue(client_name)
    path = "/api/status" if client_name == "admin_client" else "/health"
    resp = client.get(path, headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in resp.headers
    preflight = client.options(path, headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert preflight.status_code in (404, 405)
    assert "access-control-allow-origin" not in preflight.headers


# ---------------------------------------------------------------------------
# Errors never reveal internals
# ---------------------------------------------------------------------------
SECRET_DETAIL = "internal detail at /config/keys/private.pem"


def test_unexpected_dashboard_error_returns_only_an_id(admin_client, monkeypatch, caplog):
    def boom():
        raise RuntimeError(SECRET_DETAIL)

    monkeypatch.setattr(keys_module, "read_key_info", boom)
    with caplog.at_level(logging.ERROR, logger="tesla_fleet.http"):
        resp = admin_client.get("/api/status")
    assert resp.status_code == 500
    body = resp.json()
    assert body["reason"] == "internal_error"
    assert re.fullmatch(r"[0-9A-F]{8}", body["error_id"])
    assert SECRET_DETAIL not in resp.text and "RuntimeError" not in resp.text
    _assert_headers(resp, security.DASHBOARD_HEADERS)
    # The log has the same id, with the traceback for the maintainer.
    record = next(r for r in caplog.records if body["error_id"] in r.getMessage())
    assert record.exc_info is not None
    assert "/api/status" in record.getMessage()


def test_unexpected_public_error_returns_only_an_id(public_client, monkeypatch, caplog):
    def boom():
        raise OSError(SECRET_DETAIL)

    monkeypatch.setattr(keys_module, "read_public_pem_bytes", boom)
    with caplog.at_level(logging.ERROR, logger="tesla_fleet.http"):
        resp = public_client.get(constants.WELL_KNOWN_PATH)
    assert resp.status_code == 500
    match = re.fullmatch(r"Internal error \(([0-9A-F]{8})\)", resp.text)
    assert match
    assert any(match.group(1) in r.getMessage() for r in caplog.records)
    _assert_headers(resp, security.PUBLIC_HEADERS)


def test_error_ids_are_unique():
    assert len({security.new_error_id() for _ in range(200)}) == 200


def test_validation_errors_do_not_echo_the_input(admin_client, generated_key):
    probe = "<script>alert(1)</script>" + "Z" * 80
    resp = admin_client.post("/api/key/regenerate", json={"confirm": probe})
    assert resp.status_code == 422
    assert resp.json() == {"ok": False, "reason": "invalid_request", "fields": ["body.confirm"]}
    assert "script" not in resp.text and "ZZZ" not in resp.text
    resp = admin_client.post("/api/key/regenerate", content=b"not json",
                             headers={"content-type": "application/json"})
    assert resp.status_code == 422
    assert "not json" not in resp.text


def test_log_path_is_escaped(admin_client, monkeypatch, caplog):
    """A crafted path cannot forge extra log lines."""
    def boom(*_args, **_kwargs):
        raise RuntimeError("x")

    monkeypatch.setattr(keys_module, "restore_backup", boom)
    with caplog.at_level(logging.ERROR, logger="tesla_fleet.http"):
        resp = admin_client.post("/api/key/backups/a%0A%5BINFO%5D%20fake/restore",
                                 json={"confirm": "x"})
    assert resp.status_code == 500
    messages = [r.getMessage() for r in caplog.records if r.name == "tesla_fleet.http"]
    assert messages
    assert all("\n" not in m for m in messages)


# ---------------------------------------------------------------------------
# Input size limits
# ---------------------------------------------------------------------------
def test_request_body_limit(admin_client, generated_key):
    ok = admin_client.post("/api/test", json={"domain": "not a domain"})
    assert ok.status_code == 400  # handled normally
    big = {"domain": "a" * (security.MAX_BODY_BYTES + 1)}
    assert admin_client.post("/api/test", json=big).status_code == 413

    def chunks():  # no Content-Length: streamed body
        for _ in range(40):
            yield b" " * 1024

    resp = admin_client.post("/api/test", content=chunks(),
                             headers={"content-type": "application/json"})
    assert resp.status_code == 413
    assert admin_client.post("/api/key/regenerate", content=b"{}",
                             headers={"content-length": "999999999",
                                      "content-type": "application/json"}).status_code == 413


def test_oversized_request_never_reaches_the_key_store(admin_client, generated_key, monkeypatch):
    called = []
    monkeypatch.setattr(keys_module, "rotate_keypair", lambda *a: called.append(a))
    body = json.dumps({"confirm": "x", "pad": "p" * security.MAX_BODY_BYTES})
    resp = admin_client.post("/api/key/regenerate", content=body,
                             headers={"content-type": "application/json"})
    assert resp.status_code == 413
    assert called == []


def test_qr_payload_is_limited(admin_client):
    ok = admin_client.get("/api/qr", params={"payload": "x" * main.QR_MAX_LENGTH})
    assert ok.status_code == 200
    resp = admin_client.get("/api/qr", params={"payload": "y" * (main.QR_MAX_LENGTH + 1)})
    assert resp.status_code == 422
    assert "yyyy" not in resp.text


# ---------------------------------------------------------------------------
# Debug options and API documentation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/api/docs", "/api/redoc",
                                  "/api/openapi.json", "/openapi.json"])
def test_no_api_documentation_by_default(admin_client, public_client, path):
    assert admin_client.get(path).status_code == 404
    assert public_client.get(path).status_code == 404


def test_debug_serves_the_schema_but_never_a_third_party_docs_page(tmp_path):
    code = (
        "import main, public_server;"
        "print(main.app.docs_url, main.app.redoc_url, main.app.openapi_url,"
        " public_server.app.openapi_url)"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=APP_DIR, capture_output=True,
                         text=True, check=True,
                         env={"DEBUG": "true", "DATA_DIR": str(tmp_path / "keys")})
    assert out.stdout.split() == ["None", "None", "/api/openapi.json", "None"]


def test_config_debug_defaults_to_false():
    import yaml

    config = yaml.safe_load((ADDON_DIR / "config.yaml").read_text(encoding="utf-8"))
    assert config["options"]["debug"] is False


# ---------------------------------------------------------------------------
# Log samples: a full session at debug level never logs key material
# ---------------------------------------------------------------------------
def test_full_session_logs_contain_no_key_material(admin_client, public_client, caplog,
                                                   key_dir):
    caplog.set_level(logging.DEBUG)
    info = admin_client.post("/api/key/generate").json()
    admin_client.post("/api/key/backups")
    backups = admin_client.get("/api/key/backups").json()["backups"]
    rotated = admin_client.post("/api/key/regenerate", json={"confirm": info["confirm_token"]})
    assert rotated.status_code == 200
    admin_client.post(f"/api/key/backups/{backups[0]['id']}/restore",
                      json={"confirm": backups[0]["fingerprint"]})
    (key_dir / "public.pem").unlink()
    admin_client.post("/api/key/repair")
    admin_client.post("/api/test", json={"domain": "http://insecure.example"})
    admin_client.post("/api/key/regenerate", json={"confirm": "wrong"})
    public_client.get(constants.WELL_KNOWN_PATH)

    private_pem = (key_dir / "private.pem").read_text()
    body_lines = [line for line in private_pem.splitlines() if "-----" not in line]
    logs = caplog.text
    assert "PRIVATE KEY" not in logs
    for line in body_lines:
        assert line not in logs
    for backup_dir in (key_dir / "backups").iterdir():
        for pem in backup_dir.glob("private.pem"):
            for line in pem.read_text().splitlines():
                if "-----" not in line:
                    assert line not in logs
