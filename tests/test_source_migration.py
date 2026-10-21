"""Safe source selection for pre-existing key stores and damaged copies (#64)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

import keys
import public_server


def _ha_from(private: bytes) -> None:
    keys.HOME_ASSISTANT_KEY_PATH.write_bytes(private)


def _restart_info(key_dir):
    env = os.environ.copy()
    env.update(
        DATA_DIR=str(key_dir),
        PRIVATE_KEY=str(key_dir / "private.pem"),
        PUBLIC_KEY=str(key_dir / "public.pem"),
        HOME_ASSISTANT_KEY_PATH=str(keys.HOME_ASSISTANT_KEY_PATH),
        PYTHONPATH=str(keys.__file__).rsplit(os.sep, 1)[0],
    )
    script = (
        "import json, keys; i=keys.read_key_info(); "
        "print(json.dumps({'source':i.source,'state':i.state,"
        "'fingerprint':i.fingerprint,'mode':i.source_mode,"
        "'selected_at':i.source_selected_at}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, check=True
    )
    return json.loads(result.stdout)


def test_legacy_standalone_store_stays_active_without_ha(generated_key, key_dir):
    assert not (key_dir / keys.SOURCE_CONFIG_FILENAME).exists()
    info = keys.read_key_info()
    assert info.source == keys.SOURCE_STANDALONE
    assert info.fingerprint == generated_key.fingerprint
    assert _restart_info(key_dir)["fingerprint"] == generated_key.fingerprint


def test_same_key_with_different_pem_line_endings_needs_no_choice(
    generated_key, key_dir, public_client
):
    private = (key_dir / "private.pem").read_bytes()
    public = (key_dir / "public.pem").read_bytes()
    (key_dir / "public.pem").write_bytes(public.replace(b"\n", b"\r\n"))
    _ha_from(private)
    info = keys.read_key_info()
    assert info.source == keys.SOURCE_HOME_ASSISTANT
    assert not info.has_source_conflict
    assert info.fingerprint == generated_key.fingerprint
    assert public_client.get(public_server.WELL_KNOWN_PATH).content == public
    assert (key_dir / "public.pem").read_bytes().endswith(b"\r\n")


@pytest.mark.parametrize(
    "damage,expected_state",
    [
        ("public_missing", keys.STATE_PUBLIC_MISSING),
        ("invalid_public", keys.STATE_INVALID_PUBLIC),
        ("invalid_private", keys.STATE_INVALID_PRIVATE),
        ("private_missing", keys.STATE_PRIVATE_MISSING),
    ],
)
def test_damaged_standalone_never_silently_switches_to_ha(
    generated_key, key_dir, admin_client, public_client, damage, expected_state
):
    original_private = (key_dir / "private.pem").read_bytes()
    original_public = (key_dir / "public.pem").read_bytes()
    _ha_from(original_private)
    if damage == "public_missing":
        (key_dir / "public.pem").unlink()
    elif damage == "invalid_public":
        (key_dir / "public.pem").write_bytes(b"damaged public")
    elif damage == "invalid_private":
        (key_dir / "private.pem").write_bytes(b"damaged private")
    else:
        (key_dir / "private.pem").unlink()
    before = {
        p.name: p.read_bytes() for p in (key_dir / "private.pem", key_dir / "public.pem")
        if p.exists()
    }
    info = admin_client.get("/api/status").json()["key"]
    assert info["state"] == keys.SOURCE_CONFLICT
    assert info["standalone_state"] == expected_state
    assert info["has_source_conflict"] is True
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404
    assert _restart_info(key_dir)["state"] == keys.SOURCE_CONFLICT

    chosen = admin_client.put("/api/key/source", json={"mode": "home_assistant"}).json()
    assert chosen["fingerprint"] == generated_key.fingerprint
    assert chosen["source_selected_at"]
    assert public_client.get(public_server.WELL_KNOWN_PATH).content == original_public
    assert _restart_info(key_dir)["source"] == keys.SOURCE_HOME_ASSISTANT
    assert admin_client.put("/api/key/source", json={"mode": "auto"}).json()["state"] == (
        keys.SOURCE_CONFLICT
    )
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404
    assert {p.name: p.read_bytes() for p in (key_dir / "private.pem", key_dir / "public.pem")
            if p.exists()} == before
    assert original_private not in (key_dir / keys.SOURCE_CONFIG_FILENAME).read_bytes()


def test_invalid_ha_does_not_fall_back_to_legacy_standalone(
    generated_key, key_dir, public_client
):
    keys.HOME_ASSISTANT_KEY_PATH.write_bytes(b"damaged HA private")
    info = keys.read_key_info()
    assert info.source == keys.SOURCE_HOME_ASSISTANT
    assert info.state == keys.STATE_INVALID_PRIVATE
    assert info.standalone_fingerprint == generated_key.fingerprint
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404
    assert _restart_info(key_dir)["state"] == keys.STATE_INVALID_PRIVATE


def test_different_legacy_sources_need_persistent_explicit_choice(
    generated_key, key_dir, admin_client, public_client
):
    old_private = (key_dir / "private.pem").read_bytes()
    old_public = (key_dir / "public.pem").read_bytes()
    # A second generated P-256 key stands in for an existing HA-owned key.
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    ha_private = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    _ha_from(ha_private)
    assert not (key_dir / keys.SOURCE_CONFIG_FILENAME).exists()
    assert _restart_info(key_dir)["state"] == keys.SOURCE_CONFLICT
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404
    selected = admin_client.put("/api/key/source", json={"mode": "standalone"}).json()
    assert selected["fingerprint"] == generated_key.fingerprint
    assert _restart_info(key_dir)["mode"] == keys.SOURCE_STANDALONE
    assert _restart_info(key_dir)["selected_at"] == selected["source_selected_at"]
    assert public_client.get(public_server.WELL_KNOWN_PATH).content == old_public
    assert (key_dir / "private.pem").read_bytes() == old_private
    assert keys.HOME_ASSISTANT_KEY_PATH.read_bytes() == ha_private


def test_source_changed_after_display_requires_fresh_choice(generated_key, key_dir, admin_client):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    def new_ha():
        return ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )

    _ha_from(new_ha())
    displayed = admin_client.get("/api/status").json()["key"]
    replacement = new_ha()
    _ha_from(replacement)
    response = admin_client.put("/api/key/source", json={
        "mode": "home_assistant",
        "expected_ha_fingerprint": displayed["ha_fingerprint"],
        "expected_standalone_fingerprint": displayed["standalone_fingerprint"],
        "expected_standalone_state": displayed["standalone_state"],
    })
    assert response.status_code == 409
    assert response.json()["reason"] == "source_changed"
    assert response.json()["key"]["ha_fingerprint"] != displayed["ha_fingerprint"]
    assert keys.read_key_info().source_mode == keys.SOURCE_AUTO
    assert keys.HOME_ASSISTANT_KEY_PATH.read_bytes() == replacement
