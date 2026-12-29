"""Home Assistant owns its test key; the add-on can only derive public data."""

from __future__ import annotations

import logging
import stat

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import keys
import public_server


def _ha_key(path, *, curve=None, format=serialization.PrivateFormat.TraditionalOpenSSL):
    private = ec.generate_private_key(curve or ec.SECP256R1())
    pem = private.private_bytes(serialization.Encoding.PEM, format, serialization.NoEncryption())
    replacement = path.with_name(path.name + ".new")
    replacement.write_bytes(pem)
    replacement.chmod(0o400)
    replacement.replace(path)
    public = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return pem, public


def test_ha_key_is_derived_and_published_without_private_copy(
    key_dir, admin_client, public_client, caplog
):
    ha_path = keys.HOME_ASSISTANT_KEY_PATH
    private, public = _ha_key(ha_path)
    caplog.set_level(logging.DEBUG)

    info = keys.read_key_info()
    assert info.source == keys.SOURCE_HOME_ASSISTANT
    assert info.exists
    assert info.fingerprint == keys._fingerprint(public.decode("ascii"))
    assert keys.read_public_pem_bytes() == public
    assert public_client.get(public_server.WELL_KNOWN_PATH).content == public
    assert admin_client.get("/api/key/public.pem").content == public
    assert admin_client.get("/api/status").json()["key"]["source"] == "home_assistant"
    assert admin_client.get("/api/status").json()["key"]["source_path"] == (
        "/config/tesla_fleet.key"
    )

    for response in (admin_client.get("/"), admin_client.get("/api/status")):
        assert private not in response.content
        assert b"PRIVATE KEY" not in response.content
    assert private not in caplog.text.encode()
    assert not (key_dir / "private.pem").exists()
    assert not (key_dir / "public.pem").exists()
    assert stat.S_IMODE(ha_path.stat().st_mode) == 0o400
    assert all(private not in p.read_bytes() for p in key_dir.rglob("*") if p.is_file())


def test_ha_change_updates_public_key_and_persists_warning(key_dir, admin_client, public_client):
    ha_path = keys.HOME_ASSISTANT_KEY_PATH
    first_private, first_public = _ha_key(ha_path)
    first = keys.read_key_info()
    assert not first.ha_changed
    second_private, second_public = _ha_key(ha_path)

    assert first_private != second_private
    assert public_client.get(public_server.WELL_KNOWN_PATH).content == second_public
    changed = admin_client.get("/api/status").json()["key"]
    assert changed["fingerprint"] != first.fingerprint
    assert changed["ha_changed"] is True
    assert changed["public_pem"] == second_public.decode().strip()
    assert first_public != second_public
    assert not (key_dir / "private.pem").exists()
    assert admin_client.post("/api/key/acknowledge-ha-change").json()["ha_changed"] is False


@pytest.mark.parametrize(
    "action,payload",
    [
        ("/api/key/generate", None),
        ("/api/key/regenerate", {"confirm": "any"}),
        ("/api/key/repair", None),
        ("/api/key/backups", None),
        ("/api/key/backups/missing/restore", {"confirm": "any"}),
        ("/api/key/import", {"private_pem": "not a key"}),
    ],
)
def test_ha_mode_refuses_key_mutations(admin_client, key_dir, action, payload):
    ha_path = keys.HOME_ASSISTANT_KEY_PATH
    private, _ = _ha_key(ha_path)
    response = admin_client.post(action, json=payload)
    assert response.status_code in (400, 409)
    assert ha_path.read_bytes() == private
    assert not (key_dir / "private.pem").exists()
    assert not list((key_dir / "backups").glob("**/private.pem"))


@pytest.mark.parametrize(
    "content,problem",
    [
        (b"SECRET_TEST_PAYLOAD_NOT_A_KEY_83974", "unreadable"),
        (b"x" * (keys.MAX_IMPORT_BYTES + 1), "too_large"),
    ],
)
def test_invalid_ha_key_is_never_published(admin_client, public_client, content, problem):
    keys.HOME_ASSISTANT_KEY_PATH.write_bytes(content)
    info = admin_client.get("/api/status").json()["key"]
    assert info["source"] == "home_assistant"
    assert info["state"] == "invalid_private"
    assert info["problem"] == problem
    assert content not in public_client.get(public_server.WELL_KNOWN_PATH).content
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404
    assert content not in admin_client.get("/").content


def test_wrong_curve_and_symlink_are_rejected(key_dir, public_client):
    ha_path = keys.HOME_ASSISTANT_KEY_PATH
    _ha_key(ha_path, curve=ec.SECP384R1())
    assert keys.read_key_info().problem == "wrong_curve"
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404

    ha_path.unlink()
    target = key_dir.parent / "other.key"
    _ha_key(target)
    ha_path.symlink_to(target)
    assert keys.read_key_info().problem == "unreadable"
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404


def test_conflicting_existing_standalone_pair_fails_closed_until_explicit_choice(
    generated_key, key_dir, admin_client, public_client
):
    standalone_private = (key_dir / "private.pem").read_bytes()
    _, ha_public = _ha_key(keys.HOME_ASSISTANT_KEY_PATH)
    assert keys.read_key_info().state == keys.SOURCE_CONFLICT
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404
    assert (key_dir / "private.pem").read_bytes() == standalone_private

    selected = admin_client.put("/api/key/source", json={"mode": "home_assistant"}).json()
    assert selected["source"] == "home_assistant"
    assert public_client.get(public_server.WELL_KNOWN_PATH).content == ha_public
    assert admin_client.post("/api/key/generate").status_code == 409

    selected = admin_client.put("/api/key/source", json={"mode": "standalone"}).json()
    assert selected["source"] == "standalone"
    assert (
        public_client.get(public_server.WELL_KNOWN_PATH).content
        == (key_dir / "public.pem").read_bytes()
    )
    assert (key_dir / "private.pem").read_bytes() == standalone_private
    assert admin_client.put("/api/key/source", json={"mode": "invalid"}).status_code == 400


def test_same_existing_key_prefers_ha_and_standalone_remains_intact(generated_key, key_dir):
    original = (key_dir / "private.pem").read_bytes()
    keys.HOME_ASSISTANT_KEY_PATH.write_bytes(original)
    assert keys.read_key_info().source == "home_assistant"
    assert keys.read_public_pem_bytes() == (key_dir / "public.pem").read_bytes()
    assert (key_dir / "private.pem").read_bytes() == original


def test_disappearing_ha_key_does_not_silently_publish_standalone(generated_key, public_client):
    ha_path = keys.HOME_ASSISTANT_KEY_PATH
    _ha_key(ha_path)
    keys.read_key_info()
    keys.set_source_mode("home_assistant")
    ha_path.unlink()
    keys.set_source_mode("auto")
    info = keys.read_key_info()
    assert info.source == "home_assistant"
    assert info.state == "missing"
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404


def test_full_disk_does_not_stop_the_publication(key_dir, public_client, monkeypatch, caplog):
    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(keys, "_write_durable", full)
    _, public = _ha_key(keys.HOME_ASSISTANT_KEY_PATH)
    assert keys.startup_check().state == keys.STATE_OK
    assert public_client.get(public_server.WELL_KNOWN_PATH).content == public
    assert "Cannot save key_source.json (OSError)" in caplog.text


@pytest.mark.parametrize("name", ["private.pem", "public.pem"])
def test_unreadable_standalone_file_is_a_state_not_a_crash(
    key_dir, generated_key, admin_client, public_client, name
):
    # A folder in place of the file: unreadable even for root, like a file refused
    # by its owner or by AppArmor.
    (key_dir / name).unlink()
    (key_dir / name).mkdir()
    info = keys.startup_check()
    assert (info.state, info.problem) == (
        "invalid_private" if name == "private.pem" else "invalid_public", "unreadable")
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404
    status = admin_client.get("/api/status")
    assert status.status_code == 200 and status.json()["key"]["state"] == info.state
    # No backup possible: the key material is not replaced.
    with pytest.raises(keys.BackupError):
        keys.rotate_keypair(keys.confirmation_token(info))
    assert (key_dir / name).is_dir()


def test_unreadable_standalone_file_does_not_stop_a_selected_ha_key(key_dir, generated_key):
    _, public = _ha_key(keys.HOME_ASSISTANT_KEY_PATH)
    (key_dir / "private.pem").unlink()
    (key_dir / "private.pem").mkdir()
    keys.set_source_mode(keys.SOURCE_HOME_ASSISTANT)
    assert keys.read_public_pem_bytes() == public
