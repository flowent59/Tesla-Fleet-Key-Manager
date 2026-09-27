"""Ingress dashboard (port 8100) and its REST API."""
from __future__ import annotations

import main


def test_health(admin_client):
    assert admin_client.get("/api/health").text == "ok"


def test_dashboard_renders(admin_client):
    resp = admin_client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "Tesla Fleet Key Manager" in resp.text
    assert main.WELL_KNOWN_PATH in resp.text


def test_dashboard_language_from_accept_language(admin_client, monkeypatch):
    monkeypatch.setattr(main, "LANGUAGE", "auto")
    resp = admin_client.get("/", headers={"Accept-Language": "fr-FR,fr;q=0.9"})
    assert '<html lang="fr">' in resp.text


def test_static_assets_served(admin_client):
    assert admin_client.get("/static/js/app.js").status_code == 200
    assert admin_client.get("/static/css/style.css").status_code == 200


def test_status_without_key(admin_client):
    data = admin_client.get("/api/status").json()
    assert data["key"]["exists"] is False
    assert data["well_known_path"] == main.WELL_KNOWN_PATH


def test_generate_then_regenerate(admin_client, key_dir):
    first = admin_client.post("/api/key/generate").json()
    assert first["exists"] is True

    again = admin_client.post("/api/key/generate").json()
    assert again["fingerprint"] == first["fingerprint"]

    rotated = admin_client.post(
        "/api/key/regenerate", json={"confirm": first["fingerprint"]}
    ).json()
    assert rotated["fingerprint"] != first["fingerprint"]

    status = admin_client.get("/api/status").json()
    assert status["key"]["fingerprint"] == rotated["fingerprint"]


def test_api_never_returns_private_key(admin_client, generated_key):
    for resp in (
        admin_client.get("/"),
        admin_client.get("/api/status"),
        admin_client.post("/api/key/generate"),
        admin_client.get("/api/key/public.pem"),
    ):
        assert "PRIVATE KEY" not in resp.text


def test_download_public_key(admin_client, generated_key, key_dir):
    resp = admin_client.get("/api/key/public.pem")
    assert resp.status_code == 200
    assert resp.content == (key_dir / "public.pem").read_bytes()
    assert "attachment" in resp.headers["content-disposition"]


def test_download_public_key_404_without_key(admin_client):
    assert admin_client.get("/api/key/public.pem").status_code == 404


def test_qr_is_png(admin_client):
    resp = admin_client.get("/api/qr", params={"payload": "https://ha.example.com"})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content.startswith(b"\x89PNG")


def test_translations_endpoint(admin_client):
    assert admin_client.get("/api/translations/fr").json()["confirm_cancel"] == "Annuler"
    # Unknown languages fall back to English
    assert admin_client.get("/api/translations/xx").json()["confirm_cancel"] == "Cancel"


def test_api_test_requires_domain(admin_client, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "")
    resp = admin_client.post("/api/test", json={})
    assert resp.status_code == 400
    assert resp.json()["reason"] == "no_domain"
