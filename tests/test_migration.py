"""Idempotent migration of 1.0.0 keys to the add-on folder (#9)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import keys as keys_module
import migration
from conftest import APP_DIR


def _pair() -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private, public


@pytest.fixture
def legacy(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "homeassistant" / "tesla_fleet"
    monkeypatch.setattr(migration, "LEGACY_DATA_DIR", folder)
    return folder


def _write_legacy(folder: Path, private: bytes | None, public: bytes | None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if private is not None:
        (folder / "private.pem").write_bytes(private)
        os.chmod(folder / "private.pem", 0o600)
    if public is not None:
        (folder / "public.pem").write_bytes(public)
    os.utime(folder / ("private.pem" if private is not None else "public.pem"),
             (1_700_000_000, 1_700_000_000))


def _snapshot(folder: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}


def test_fresh_install_without_legacy(legacy, key_dir):
    assert migration.migrate() == migration.NO_LEGACY
    assert keys_module.read_key_info().state == "missing"


def test_legacy_pair_is_migrated_with_same_fingerprint(legacy, key_dir):
    private, public = _pair()
    _write_legacy(legacy, private, public)
    before = _snapshot(legacy)

    assert migration.migrate() == migration.MIGRATED

    info = keys_module.read_key_info()
    assert info.state == "ok"
    assert (key_dir / "private.pem").read_bytes() == private
    assert (key_dir / "public.pem").read_bytes() == public
    assert info.fingerprint == keys_module._fingerprint(public.decode())
    assert info.created_at == "2023-11-14T22:13:20+00:00"  # preserved from the old file
    assert stat.S_IMODE((key_dir / "private.pem").stat().st_mode) == 0o600
    assert stat.S_IMODE(key_dir.stat().st_mode) == 0o700
    marker = json.loads((key_dir / migration.MARKER_FILENAME).read_text())
    assert marker["fingerprint"] == info.fingerprint
    # The legacy folder is a rollback copy: never modified.
    assert _snapshot(legacy) == before


def test_second_run_is_a_no_op(legacy, key_dir):
    private, public = _pair()
    _write_legacy(legacy, private, public)
    migration.migrate()
    new_files = _snapshot(key_dir)

    assert migration.migrate() == migration.ALREADY_MIGRATED
    assert _snapshot(key_dir) == new_files


def test_existing_different_key_is_never_overwritten(legacy, key_dir, generated_key):
    private, public = _pair()
    _write_legacy(legacy, private, public)
    before = (key_dir / "private.pem").read_bytes()

    assert migration.migrate() == migration.CONFLICT
    assert (key_dir / "private.pem").read_bytes() == before
    assert keys_module.read_key_info().fingerprint == generated_key.fingerprint


def test_unhealthy_legacy_material_is_copied_as_is(legacy, key_dir):
    private, _ = _pair()
    _write_legacy(legacy, private, None)  # public key lost: repairable after migration
    assert migration.migrate() == migration.MIGRATED
    info = keys_module.read_key_info()
    assert info.state == "public_missing"
    assert (key_dir / "private.pem").read_bytes() == private
    assert keys_module.repair_public_key().state == "ok"


def test_legacy_migration_with_different_ha_key_preserves_both_sources(legacy, key_dir):
    private, public = _pair()
    ha_private, _ = _pair()
    _write_legacy(legacy, private, public)
    before = _snapshot(legacy)
    keys_module.HOME_ASSISTANT_KEY_PATH.write_bytes(ha_private)

    assert migration.migrate() == migration.MIGRATED
    assert keys_module.read_key_info().state == keys_module.SOURCE_CONFLICT
    assert (key_dir / "private.pem").read_bytes() == private
    assert _snapshot(legacy) == before
    assert keys_module.set_source_mode(keys_module.SOURCE_STANDALONE).fingerprint == (
        keys_module._fingerprint(public.decode("ascii"))
    )
    assert keys_module.read_public_pem_bytes() == public
    assert keys_module.HOME_ASSISTANT_KEY_PATH.read_bytes() == ha_private


def test_write_failure_leaves_new_store_empty(legacy, key_dir, monkeypatch):
    private, public = _pair()
    _write_legacy(legacy, private, public)
    real = keys_module._write_durable

    def failing(path, data, mode):
        if path.name == "public.pem.new":
            raise OSError(28, "No space left on device")
        real(path, data, mode)

    monkeypatch.setattr(keys_module, "_write_durable", failing)
    with pytest.raises(migration.MigrationError):
        migration.migrate()
    monkeypatch.setattr(keys_module, "_write_durable", real)

    assert keys_module.read_key_info().state == "missing"
    assert not list(key_dir.glob("*.new"))
    # A later successful start migrates normally.
    assert migration.migrate() == migration.MIGRATED


def test_cli_exit_codes(tmp_path, key_dir):
    legacy = tmp_path / "legacy"
    private, public = _pair()
    _write_legacy(legacy, private, public)
    env = {**os.environ, "DATA_DIR": str(key_dir), "LEGACY_DATA_DIR": str(legacy),
           "LANGUAGE": "en"}
    env.pop("PRIVATE_KEY", None)
    env.pop("PUBLIC_KEY", None)

    def run():
        return subprocess.run([sys.executable, "-m", "migration"], cwd=APP_DIR, env=env,
                              capture_output=True, text=True)

    first = run()
    assert first.returncode == 0, first.stderr
    assert "migrated" in first.stderr
    assert "PRIVATE KEY" not in first.stderr + first.stdout
    second = run()
    assert second.returncode == 0
    assert "already_migrated" in second.stderr

    os.chmod(legacy / "private.pem", 0o000)
    (key_dir / "private.pem").unlink()
    (key_dir / "public.pem").unlink()
    if os.geteuid() != 0:  # root ignores file permissions
        assert run().returncode == 1
