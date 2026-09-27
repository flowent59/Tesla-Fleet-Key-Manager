"""Backups before rotation and safe restore (#8). Keys are throw-away test keys."""
from __future__ import annotations

import logging
import stat

import pytest

import keys as keys_module


def _rotate(info: keys_module.KeyInfo) -> tuple[keys_module.KeyInfo, keys_module.BackupInfo]:
    return keys_module.rotate_keypair(keys_module.confirmation_token(info))


# ---------------------------------------------------------------------------
# Backup before rotation
# ---------------------------------------------------------------------------
def test_rotation_backs_up_the_previous_key(generated_key, key_dir):
    private_before = (key_dir / "private.pem").read_bytes()
    rotated, backup = _rotate(generated_key)

    assert rotated.fingerprint != generated_key.fingerprint
    assert backup.fingerprint == generated_key.fingerprint
    assert backup.reason == "before_rotation"
    assert backup.valid is True
    assert backup.key_created_at == generated_key.created_at
    folder = key_dir / "backups" / backup.id
    assert (folder / "private.pem").read_bytes() == private_before


def test_backup_permissions(generated_key, key_dir):
    _, backup = _rotate(generated_key)
    root = key_dir / "backups"
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE((root / backup.id).stat().st_mode) == 0o700
    for f in (root / backup.id).iterdir():
        assert stat.S_IMODE(f.stat().st_mode) == 0o600, f.name


def test_failed_backup_prevents_rotation(generated_key, key_dir, monkeypatch):
    before = {p.name: p.read_bytes() for p in key_dir.glob("*.pem")}
    real_write = keys_module._write_durable

    def failing(path, data, mode):
        if "backups" in path.parts:
            raise OSError(28, "No space left on device")
        real_write(path, data, mode)

    monkeypatch.setattr(keys_module, "_write_durable", failing)
    with pytest.raises(keys_module.BackupError):
        _rotate(generated_key)
    with pytest.raises(keys_module.BackupError):
        keys_module.generate_keypair(force=True)

    assert {p.name: p.read_bytes() for p in key_dir.glob("*.pem")} == before
    assert keys_module.read_key_info().fingerprint == generated_key.fingerprint
    assert not list((key_dir / "backups").glob(".tmp-*"))
    assert keys_module.list_backups() == []


def test_backup_verification_failure_prevents_rotation(generated_key, key_dir, monkeypatch):
    real_write = keys_module._write_durable

    def corrupting(path, data, mode):
        if "backups" in path.parts and path.name == "private.pem":
            data = data[:-10]
        real_write(path, data, mode)

    monkeypatch.setattr(keys_module, "_write_durable", corrupting)
    with pytest.raises(keys_module.BackupError):
        _rotate(generated_key)
    assert keys_module.read_key_info().fingerprint == generated_key.fingerprint


def test_unhealthy_material_is_backed_up_as_is(key_dir):
    (key_dir).mkdir(parents=True, exist_ok=True)
    (key_dir / "private.pem").write_bytes(b"corrupted but maybe recoverable")
    info = keys_module.read_key_info()
    assert info.state == "invalid_private"

    rotated, backup = keys_module.rotate_keypair(keys_module.confirmation_token(info))
    assert rotated.state == "ok"
    assert (backup.state, backup.valid, backup.fingerprint) == ("invalid_private", False, None)
    saved = key_dir / "backups" / backup.id / "private.pem"
    assert saved.read_bytes() == b"corrupted but maybe recoverable"


def test_retention_keeps_the_newest_backups(generated_key, key_dir, monkeypatch):
    monkeypatch.setattr(keys_module, "MAX_BACKUPS", 3)
    current = generated_key
    fingerprints = []
    for _ in range(5):
        fingerprints.append(current.fingerprint)
        current, _ = _rotate(current)
    backups = keys_module.list_backups()
    assert len(backups) == 3
    assert [b.fingerprint for b in backups] == fingerprints[::-1][:3]


# ---------------------------------------------------------------------------
# Confirmation: no involuntary rotation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("confirm", ["", "WRONG", None, "ok", "0" * 16])
def test_rotation_requires_the_current_fingerprint(generated_key, key_dir, confirm):
    with pytest.raises(keys_module.KeyStoreError) as err:
        keys_module.rotate_keypair(confirm)
    assert err.value.reason == "confirmation_mismatch"
    assert keys_module.read_key_info().fingerprint == generated_key.fingerprint
    assert keys_module.list_backups() == []


def test_stale_confirmation_cannot_rotate_twice(generated_key, key_dir):
    token = keys_module.confirmation_token(generated_key)
    keys_module.rotate_keypair(token)
    with pytest.raises(keys_module.KeyStoreError):
        keys_module.rotate_keypair(token)  # e.g. a double click or an old tab


def test_rotation_refused_when_there_is_no_key(key_dir):
    with pytest.raises(keys_module.KeyStoreError) as err:
        keys_module.rotate_keypair("missing")
    assert err.value.reason == "missing"


def test_normal_operations_never_rotate(generated_key, key_dir):
    keys_module.generate_keypair()
    keys_module.startup_check()
    keys_module.read_key_info()
    keys_module.repair_public_key()
    keys_module.create_backup()
    assert keys_module.read_key_info().fingerprint == generated_key.fingerprint


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------
def test_backup_rotate_restore_gives_back_the_same_key(generated_key, key_dir):
    private_before = (key_dir / "private.pem").read_bytes()
    public_before = (key_dir / "public.pem").read_bytes()
    rotated, backup = _rotate(generated_key)

    restored, safety = keys_module.restore_backup(backup.id, backup.fingerprint)

    assert restored.state == "ok"
    assert restored.fingerprint == generated_key.fingerprint
    assert restored.created_at == generated_key.created_at
    assert (key_dir / "private.pem").read_bytes() == private_before
    assert (key_dir / "public.pem").read_bytes() == public_before
    assert stat.S_IMODE((key_dir / "private.pem").stat().st_mode) == 0o600
    # The key that was active before the restore is kept too.
    assert safety.reason == "before_restore"
    assert safety.fingerprint == rotated.fingerprint


def test_restore_requires_the_backup_fingerprint(generated_key, key_dir):
    rotated, backup = _rotate(generated_key)
    with pytest.raises(keys_module.KeyStoreError) as err:
        keys_module.restore_backup(backup.id, rotated.fingerprint)
    assert err.value.reason == "confirmation_mismatch"
    assert keys_module.read_key_info().fingerprint == rotated.fingerprint


def test_restoring_the_active_key_is_a_no_op(generated_key, key_dir):
    backup = keys_module.create_backup()
    info, safety = keys_module.restore_backup(backup.id, backup.fingerprint)
    assert (info.fingerprint, safety) == (generated_key.fingerprint, None)
    assert len(keys_module.list_backups()) == 1


@pytest.mark.parametrize("damage", ["mismatch", "corrupt", "missing_public"])
def test_invalid_backup_is_never_restored(generated_key, key_dir, damage):
    rotated, backup = _rotate(generated_key)
    folder = key_dir / "backups" / backup.id
    if damage == "mismatch":
        (folder / "public.pem").write_bytes((key_dir / "public.pem").read_bytes())
    elif damage == "corrupt":
        (folder / "private.pem").write_text("garbage")
    else:
        (folder / "public.pem").unlink()

    listed = {b.id: b for b in keys_module.list_backups()}[backup.id]
    assert listed.valid is False
    with pytest.raises(keys_module.KeyStoreError) as err:
        keys_module.restore_backup(backup.id, generated_key.fingerprint)
    assert err.value.reason == "backup_invalid"
    assert keys_module.read_key_info().fingerprint == rotated.fingerprint


@pytest.mark.parametrize(
    "backup_id", ["../..", "..", "/etc", "20260101T000000000000Z-../../x", "x" * 300, "", "backups"]
)
def test_unknown_or_malicious_backup_id(generated_key, key_dir, backup_id):
    with pytest.raises(keys_module.KeyStoreError) as err:
        keys_module.restore_backup(backup_id, generated_key.fingerprint)
    assert err.value.reason == "backup_not_found"


def test_interrupted_backup_is_cleaned_at_startup(generated_key, key_dir):
    leftover = key_dir / "backups" / ".tmp-20260101T000000000000Z-X"
    leftover.mkdir(parents=True)
    (leftover / "private.pem").write_text("partial")
    keys_module.startup_check()
    assert not leftover.exists()


def test_logs_never_contain_key_material(generated_key, key_dir, caplog):
    caplog.set_level(logging.DEBUG)
    private_body = "".join((key_dir / "private.pem").read_text().splitlines()[1:-1])
    _, backup = _rotate(generated_key)
    keys_module.restore_backup(backup.id, backup.fingerprint)
    keys_module.list_backups()
    assert "PRIVATE KEY" not in caplog.text
    assert private_body[:24] not in caplog.text


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------
def test_api_regenerate_requires_confirmation(admin_client, generated_key):
    assert admin_client.post("/api/key/regenerate").status_code == 422
    assert admin_client.post("/api/key/regenerate", json={}).status_code == 422
    resp = admin_client.post("/api/key/regenerate", json={"confirm": "nope"})
    assert resp.status_code == 409
    assert resp.json()["reason"] == "confirmation_mismatch"
    assert keys_module.read_key_info().fingerprint == generated_key.fingerprint


def test_api_rotation_and_restore_round_trip(admin_client, generated_key):
    status = admin_client.get("/api/status").json()["key"]
    assert status["confirm_token"] == generated_key.fingerprint

    rotated = admin_client.post("/api/key/regenerate", json={"confirm": status["confirm_token"]})
    assert rotated.status_code == 200
    backup = rotated.json()["backup"]
    assert backup["fingerprint"] == generated_key.fingerprint

    listed = admin_client.get("/api/key/backups").json()
    assert [b["id"] for b in listed["backups"]] == [backup["id"]]
    assert listed["max"] == keys_module.MAX_BACKUPS

    restored = admin_client.post(
        f"/api/key/backups/{backup['id']}/restore", json={"confirm": backup["fingerprint"]}
    )
    assert restored.status_code == 200
    assert restored.json()["fingerprint"] == generated_key.fingerprint


def test_api_backup_routes_never_expose_private_key(admin_client, generated_key):
    admin_client.post("/api/key/backups")
    for resp in (admin_client.get("/api/key/backups"), admin_client.post("/api/key/backups")):
        assert resp.status_code == 200
        assert "PRIVATE KEY" not in resp.text
        assert "BEGIN" not in resp.text


def test_api_restore_unknown_backup(admin_client, generated_key):
    resp = admin_client.post(
        "/api/key/backups/20990101T000000000000Z-NOPE/restore", json={"confirm": "x"}
    )
    assert resp.status_code == 404


def test_backup_routes_are_ingress_only(admin_client_from, generated_key):
    client = admin_client_from("192.168.1.50")
    assert client.get("/api/key/backups").status_code == 403
    assert client.post("/api/key/backups").status_code == 403


def test_public_server_has_no_backup_route(public_client, generated_key):
    for path in ("/api/key/backups", "/backups", "/backups/"):
        assert public_client.get(path).status_code == 404
