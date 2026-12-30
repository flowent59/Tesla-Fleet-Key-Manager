"""Anonymous diagnostic report (report.py): useful, and without personal data."""
from __future__ import annotations

import pytest

import diagnostic
import keys as keys_module
import main
import report

DOMAIN = "secret-domain.example.com"
SECRETS = (DOMAIN, "secret-domain", "203.0.113.7", "5YJ3E1EA7KF000000", "BEGIN")


@pytest.fixture
def world(monkeypatch):
    async def run(domain, info, pem, dns_server):
        steps = {i: diagnostic.Step(i, "ok", f"{i}_ok") for i in diagnostic.STEP_IDS}
        steps["domain"].params["host"] = DOMAIN
        steps["dns"].set("ok", "dns_ok", addresses="203.0.113.7", count=1)
        steps["tls"].set("ok", "tls_ok", expires="2099-01-01", days_left=60,
                         issuer="secret-domain CA", version="TLSv1.3")
        steps["http"].set("fail", "http_redirect", status=302, location=f"https://{DOMAIN}")
        steps["content_type"].set("warn", "content_type_unexpected",
                                  content_type="text/html\n5YJ3E1EA7KF000000")
        return {"ok": False, "public_ok": False, "verdict": "failed", "domain": domain,
                "fingerprint": info.fingerprint, "checked_at": "",
                "steps": [vars(s) for s in steps.values()]}
    monkeypatch.setattr(diagnostic, "run", run)


def test_empty_installation(admin_client):
    response = admin_client.get("/api/report")
    assert response.headers["content-type"].startswith("text/plain")
    assert "State: missing" in response.text
    assert "not running: no_domain" in response.text


def test_report_is_useful_and_anonymous(admin_client, world, generated_key):
    admin_client.put("/api/preferences", json={"domain": DOMAIN})
    admin_client.post("/api/monitoring/check")
    new, _ = keys_module.rotate_keypair(generated_key.fingerprint)
    admin_client.post("/api/monitoring/check")
    text = admin_client.get("/api/report").text
    assert "- http: fail (http_redirect, status=302)" in text
    assert "- tls: ok (tls_ok, days_left=60, version=TLSv1.3)" in text
    assert "- content_type: warn (content_type_unexpected)" in text  # unexpected value left out
    assert "key_changed" in text and "days left" in text
    for secret in (*SECRETS, generated_key.fingerprint, new.fingerprint):
        assert secret not in text, secret


def test_allow_list_has_no_identifying_parameter():
    assert not {"host", "addresses", "issuer", "location", "fingerprint"} & set(report.SAFE_PARAMS)


def test_report_is_not_public(public_client):
    assert public_client.get("/api/report").status_code == 404
    assert main.app.url_path_for("api_report") == "/api/report"
