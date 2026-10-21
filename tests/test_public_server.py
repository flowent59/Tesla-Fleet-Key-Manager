"""Public server (port 8099): the only surface reachable from the Internet."""
from __future__ import annotations

import pytest

import public_server


def test_health(public_client):
    resp = public_client.get("/health")
    assert resp.status_code == 200
    assert resp.text == "ok"


def test_public_route_allowlist():
    routes = {(route.path, frozenset(route.methods)) for route in public_server.app.routes}
    assert routes == {
        (public_server.WELL_KNOWN_PATH, frozenset({"GET"})),
        ("/health", frozenset({"GET"})),
    }


@pytest.mark.parametrize("method", ["HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_public_key_rejects_other_methods(public_client, generated_key, key_dir, method):
    private = (key_dir / "private.pem").read_bytes()
    response = public_client.request(method, public_server.WELL_KNOWN_PATH)
    assert response.status_code == 405
    assert private not in response.content
    assert "access-control-allow-origin" not in response.headers


def test_well_known_404_without_key(public_client):
    resp = public_client.get(public_server.WELL_KNOWN_PATH)
    assert resp.status_code == 404


def test_well_known_serves_exact_public_pem(public_client, generated_key, key_dir):
    resp = public_client.get(public_server.WELL_KNOWN_PATH)

    assert resp.status_code == 200
    assert resp.content == (key_dir / "public.pem").read_bytes()
    assert resp.headers["content-type"].startswith("application/x-pem-file")
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "PRIVATE" not in resp.text


def test_well_known_does_not_redirect(public_client, generated_key):
    resp = public_client.get(public_server.WELL_KNOWN_PATH, follow_redirects=False)
    assert resp.status_code == 200


def test_admin_routes_not_exposed(public_client, generated_key):
    for path in ("/", "/api/status", "/api/key/public.pem", "/api/docs", "/openapi.json"):
        assert public_client.get(path).status_code == 404, path
    for path in ("/api/key/generate", "/api/key/regenerate", "/api/test"):
        assert public_client.post(path).status_code == 404, path


def test_well_known_rejects_writes(public_client, generated_key):
    assert public_client.post(public_server.WELL_KNOWN_PATH).status_code == 405
