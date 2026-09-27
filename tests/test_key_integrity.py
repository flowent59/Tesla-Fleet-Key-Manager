"""Key pair integrity and transactional persistence (#7).

Every key used here is generated on the fly into a temporary directory.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient

import keys as keys_module
import public_server
from conftest import APP_DIR, as_peer


class SimulatedCrash(BaseException):
    """Stands for the process being killed: not caught by the key store."""


def _pem_pair(curve=None, fmt=serialization.PrivateFormat.PKCS8):
    private = ec.generate_private_key(curve or ec.SECP256R1())
    private_pem = private.private_bytes(
        serialization.Encoding.PEM, fmt, serialization.NoEncryption()
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private_pem, public_pem


def _write(key_dir: Path, private: bytes | None, public: bytes | None) -> None:
    key_dir.mkdir(parents=True, exist_ok=True)
    if private is not None:
        (key_dir / "private.pem").write_bytes(private)
        os.chmod(key_dir / "private.pem", 0o600)
    if public is not None:
        (key_dir / "public.pem").write_bytes(public)


def _crash_at(monkeypatch, point: str) -> None:
    def crash(name):
        if name == point:
            raise SimulatedCrash(name)

    monkeypatch.setattr(keys_module, "_crash_point", crash)


def _no_leftovers(key_dir: Path) -> None:
    assert not list(key_dir.glob("*.new"))
    assert not (key_dir / keys_module.COMMIT_MARKER_FILENAME).exists()


# ---------------------------------------------------------------------------
# States
# ---------------------------------------------------------------------------
def test_healthy_pair(generated_key, key_dir):
    info = keys_module.read_key_info()
    assert (info.state, info.exists, info.repairable) == ("ok", True, False)
    assert keys_module.read_public_pem_bytes() == (key_dir / "public.pem").read_bytes()


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b"garbage", "unreadable"),
        (b"", "unreadable"),
        (b"-----BEGIN PRIVATE KEY-----\nMIGHAgEAMBMG\n-----END PRIVATE KEY-----\n", "unreadable"),
    ],
)
def test_corrupted_private_key(key_dir, content, problem):
    _, public = _pem_pair()
    _write(key_dir, content, public)
    info = keys_module.read_key_info()
    assert (info.state, info.problem, info.exists) == ("invalid_private", problem, False)
    assert keys_module.read_public_pem_bytes() is None


def test_truncated_private_key(key_dir):
    private, public = _pem_pair()
    _write(key_dir, private[: len(private) // 2], public)
    assert keys_module.read_key_info().state == "invalid_private"


def test_encrypted_private_key(key_dir):
    key = ec.generate_private_key(ec.SECP256R1())
    encrypted = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"secret"),
    )
    _write(key_dir, encrypted, None)
    info = keys_module.read_key_info()
    assert (info.state, info.problem) == ("invalid_private", "encrypted")


def test_wrong_curve_private_key(key_dir):
    private, public = _pem_pair(ec.SECP384R1())
    _write(key_dir, private, public)
    info = keys_module.read_key_info()
    assert (info.state, info.problem) == ("invalid_private", "wrong_curve")


def test_rsa_private_key(key_dir):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    _write(key_dir, pem, None)
    info = keys_module.read_key_info()
    assert (info.state, info.problem) == ("invalid_private", "not_ec")


def test_traditional_openssl_ec_format_is_accepted(key_dir):
    """`openssl ecparam -genkey` writes "BEGIN EC PRIVATE KEY" (SEC1)."""
    private, public = _pem_pair(fmt=serialization.PrivateFormat.TraditionalOpenSSL)
    assert b"BEGIN EC PRIVATE KEY" in private
    _write(key_dir, private, public)
    assert keys_module.read_key_info().state == "ok"


def test_wrong_curve_public_key_with_valid_private(key_dir):
    private, _ = _pem_pair()
    _, other_public = _pem_pair(ec.SECP384R1())
    _write(key_dir, private, other_public)
    info = keys_module.read_key_info()
    assert (info.state, info.problem, info.repairable) == ("invalid_public", "wrong_curve", True)


def test_corrupted_public_key_with_valid_private(key_dir):
    private, _ = _pem_pair()
    _write(key_dir, private, b"-----BEGIN PUBLIC KEY-----\nnope\n-----END PUBLIC KEY-----\n")
    info = keys_module.read_key_info()
    assert (info.state, info.repairable) == ("invalid_public", True)
    assert keys_module.read_public_pem_bytes() is None


def test_mismatched_pair_is_never_healthy(key_dir):
    private, _ = _pem_pair()
    _, other_public = _pem_pair()
    _write(key_dir, private, other_public)

    info = keys_module.read_key_info()
    assert (info.state, info.exists, info.repairable) == ("mismatch", False, False)
    assert info.public_pem is None
    assert keys_module.read_public_pem_bytes() is None
    with pytest.raises(keys_module.KeyStoreError):
        keys_module.repair_public_key()
    with pytest.raises(keys_module.KeyStoreError):
        keys_module.generate_keypair(force=False)
    assert (key_dir / "private.pem").read_bytes() == private


def test_public_key_without_private(key_dir):
    _, public = _pem_pair()
    _write(key_dir, None, public)
    info = keys_module.read_key_info()
    assert (info.state, info.repairable) == ("private_missing", False)
    with pytest.raises(keys_module.KeyStoreError) as err:
        keys_module.generate_keypair(force=False)
    assert err.value.reason == "private_missing"
    assert (key_dir / "public.pem").read_bytes() == public


# ---------------------------------------------------------------------------
# Repair without rotation
# ---------------------------------------------------------------------------
def test_private_key_only_is_repaired_without_rotation(generated_key, key_dir):
    private_before = (key_dir / "private.pem").read_bytes()
    (key_dir / "public.pem").unlink()

    info = keys_module.read_key_info()
    assert (info.state, info.repairable) == ("public_missing", True)
    assert info.fingerprint == generated_key.fingerprint  # derived, announced before repair

    repaired = keys_module.repair_public_key()
    assert repaired.state == "ok"
    assert repaired.fingerprint == generated_key.fingerprint
    assert repaired.created_at == generated_key.created_at
    assert (key_dir / "private.pem").read_bytes() == private_before
    assert stat.S_IMODE((key_dir / "public.pem").stat().st_mode) == 0o644
    _no_leftovers(key_dir)


def test_repair_corrupted_public_key(generated_key, key_dir):
    (key_dir / "public.pem").write_text("corrupted")
    assert keys_module.repair_public_key().fingerprint == generated_key.fingerprint


def test_repair_on_healthy_pair_changes_nothing(generated_key, key_dir):
    before = (key_dir / "public.pem").read_bytes()
    assert keys_module.repair_public_key().fingerprint == generated_key.fingerprint
    assert (key_dir / "public.pem").read_bytes() == before


def test_repair_of_legacy_private_key_records_file_date(key_dir):
    private, _ = _pem_pair()
    _write(key_dir, private, None)
    os.utime(key_dir / "private.pem", (1_700_000_000, 1_700_000_000))
    info = keys_module.repair_public_key()
    assert info.created_at == "2023-11-14T22:13:20+00:00"
    meta = json.loads((key_dir / "key_meta.json").read_text())
    assert meta["created_at_source"] == "file_mtime"


# ---------------------------------------------------------------------------
# Transaction and recovery
# ---------------------------------------------------------------------------
def test_crash_before_commit_rolls_back(generated_key, key_dir, monkeypatch):
    before = {p.name: p.read_bytes() for p in key_dir.glob("*.pem")}
    _crash_at(monkeypatch, "staged")
    with pytest.raises(SimulatedCrash):
        keys_module.generate_keypair(force=True)
    assert list(key_dir.glob("*.new")), "the crash should leave staged files behind"

    monkeypatch.setattr(keys_module, "_crash_point", lambda name: None)  # "restart"
    info = keys_module.read_key_info()
    assert info.state == "ok"
    assert info.fingerprint == generated_key.fingerprint
    assert {p.name: p.read_bytes() for p in key_dir.glob("*.pem")} == before
    _no_leftovers(key_dir)


@pytest.mark.parametrize("point", ["marked", "renamed:private.pem", "renamed:public.pem"])
def test_crash_after_commit_rolls_forward(generated_key, key_dir, monkeypatch, point):
    _crash_at(monkeypatch, point)
    with pytest.raises(SimulatedCrash):
        keys_module.generate_keypair(force=True)

    if point == "renamed:private.pem":
        # The interruption really left an inconsistent pair on disk...
        new_private = keys_module._load_private((key_dir / "private.pem").read_bytes())
        old_public = keys_module._load_public((key_dir / "public.pem").read_bytes())
        assert new_private.public_key().public_numbers() != old_public.public_numbers()

    monkeypatch.setattr(keys_module, "_crash_point", lambda name: None)  # "restart"
    info = keys_module.startup_check()
    # ...which recovery completes into the new, consistent pair.
    assert info.state == "ok"
    assert info.fingerprint != generated_key.fingerprint
    meta = json.loads((key_dir / "key_meta.json").read_text())
    assert meta["fingerprint"] == info.fingerprint
    _no_leftovers(key_dir)


def test_recovery_happens_on_first_read_after_restart(generated_key, key_dir, monkeypatch):
    _crash_at(monkeypatch, "renamed:private.pem")
    with pytest.raises(SimulatedCrash):
        keys_module.generate_keypair(force=True)
    monkeypatch.setattr(keys_module, "_crash_point", lambda name: None)

    # The public server may be the first process to look at the store.
    with TestClient(public_server.app) as client:
        resp = client.get(public_server.WELL_KNOWN_PATH)
    assert resp.status_code == 200
    assert resp.content == (key_dir / "public.pem").read_bytes()
    assert keys_module.read_key_info().state == "ok"
    _no_leftovers(key_dir)


def test_write_error_before_commit_keeps_old_pair(generated_key, key_dir, monkeypatch):
    real_write = keys_module._write_durable

    def failing_write(path, data, mode):
        # private.pem.new is already staged when public.pem.new fails.
        if path.name == "public.pem.new":
            raise OSError(28, "No space left on device")
        real_write(path, data, mode)

    monkeypatch.setattr(keys_module, "_write_durable", failing_write)
    with pytest.raises(OSError):
        keys_module.generate_keypair(force=True)
    monkeypatch.setattr(keys_module, "_write_durable", real_write)

    assert keys_module.read_key_info().fingerprint == generated_key.fingerprint
    _no_leftovers(key_dir)


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------
def test_concurrent_generation_creates_a_single_key(key_dir):
    results, errors = [], []

    def worker():
        try:
            results.append(keys_module.generate_keypair().fingerprint)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(set(results)) == 1
    assert keys_module.read_key_info().fingerprint == results[0]


def test_concurrent_generation_across_processes(key_dir):
    code = "import keys; print(keys.generate_keypair().fingerprint)"
    env = {**os.environ, "DATA_DIR": str(key_dir), "LOG_LEVEL": "error"}
    env.pop("PRIVATE_KEY", None)
    env.pop("PUBLIC_KEY", None)
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code], cwd=APP_DIR, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        for _ in range(4)
    ]
    outputs = {p.communicate(timeout=60)[0].strip().splitlines()[-1] for p in procs}
    assert all(p.returncode == 0 for p in procs)
    assert len(outputs) == 1
    assert keys_module.read_key_info().fingerprint in outputs


def test_reads_during_rotation_never_see_an_inconsistent_pair(generated_key, key_dir):
    seen_states: set[str] = set()
    fingerprints: set[str] = set()
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            info = keys_module.read_key_info()
            seen_states.add(info.state)
            fingerprints.add(info.fingerprint)
            served = keys_module.read_public_pem_bytes()
            assert served is not None

    readers = [threading.Thread(target=reader) for _ in range(4)]
    for t in readers:
        t.start()
    rotated = {keys_module.generate_keypair(force=True).fingerprint for _ in range(15)}
    stop.set()
    for t in readers:
        t.join()

    assert seen_states == {"ok"}
    assert fingerprints <= rotated | {generated_key.fingerprint}


def test_concurrent_rotations_end_consistent(generated_key, key_dir):
    threads = [
        threading.Thread(target=keys_module.generate_keypair, kwargs={"force": True})
        for _ in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert keys_module.read_key_info().state == "ok"
    _no_leftovers(key_dir)


# ---------------------------------------------------------------------------
# Permissions, metadata, logs
# ---------------------------------------------------------------------------
def test_permissions_of_every_file(generated_key, key_dir):
    assert stat.S_IMODE(key_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((key_dir / "private.pem").stat().st_mode) == 0o600
    assert stat.S_IMODE((key_dir / "public.pem").stat().st_mode) == 0o644
    assert stat.S_IMODE((key_dir / "key_meta.json").stat().st_mode) == 0o600


def test_startup_hardens_private_key_permissions(generated_key, key_dir, caplog):
    os.chmod(key_dir / "private.pem", 0o644)
    keys_module.startup_check()
    assert stat.S_IMODE((key_dir / "private.pem").stat().st_mode) == 0o600
    assert "permissions" in caplog.text


def test_permissions_do_not_depend_on_umask(key_dir):
    old = os.umask(0)
    try:
        keys_module.generate_keypair()
    finally:
        os.umask(old)
    assert stat.S_IMODE((key_dir / "private.pem").stat().st_mode) == 0o600


def test_creation_date_is_stored_durably(generated_key, key_dir):
    meta = json.loads((key_dir / "key_meta.json").read_text())
    assert meta["created_at"] == generated_key.created_at
    assert meta["created_at_source"] == "generated"
    assert generated_key.created_at.endswith("+00:00")
    # Touching the files (copy, backup restore, chmod...) no longer changes it.
    os.utime(key_dir / "public.pem", (1_600_000_000, 1_600_000_000))
    os.utime(key_dir / "private.pem", (1_600_000_000, 1_600_000_000))
    assert keys_module.read_key_info().created_at == generated_key.created_at


def test_legacy_installation_gets_metadata_once(key_dir):
    private, public = _pem_pair()
    _write(key_dir, private, public)
    os.utime(key_dir / "private.pem", (1_700_000_000, 1_700_000_000))
    assert keys_module.read_key_info().created_at is None  # before startup migration

    info = keys_module.startup_check()
    assert info.created_at == "2023-11-14T22:13:20+00:00"
    os.utime(key_dir / "private.pem", None)
    assert keys_module.startup_check().created_at == "2023-11-14T22:13:20+00:00"


def test_stale_metadata_is_not_attributed_to_another_key(generated_key, key_dir):
    private, public = _pem_pair()
    _write(key_dir, private, public)  # replaced behind the add-on's back
    assert keys_module.read_key_info().created_at is None


def test_no_key_material_in_logs(key_dir, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    keys_module.generate_keypair()
    (key_dir / "public.pem").unlink()
    keys_module.repair_public_key()
    _crash_at(monkeypatch, "marked")
    with pytest.raises(SimulatedCrash):
        keys_module.generate_keypair(force=True)
    monkeypatch.setattr(keys_module, "_crash_point", lambda name: None)
    keys_module.startup_check()

    private_body = "".join((key_dir / "private.pem").read_text().splitlines()[1:-1])
    assert "PRIVATE KEY" not in caplog.text
    assert private_body[:24] not in caplog.text


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def test_api_reports_state_and_refuses_to_overwrite(admin_client, key_dir):
    private, _ = _pem_pair()
    _, other_public = _pem_pair()
    _write(key_dir, private, other_public)

    status = admin_client.get("/api/status").json()["key"]
    assert (status["state"], status["exists"], status["public_pem"]) == ("mismatch", False, None)

    resp = admin_client.post("/api/key/generate")
    assert resp.status_code == 409
    assert resp.json()["reason"] == "mismatch"
    assert (key_dir / "private.pem").read_bytes() == private

    assert admin_client.post("/api/key/repair").status_code == 409


def test_api_repair(admin_client, generated_key, key_dir):
    (key_dir / "public.pem").unlink()
    assert admin_client.get("/api/status").json()["key"]["repairable"] is True
    resp = admin_client.post("/api/key/repair")
    assert resp.status_code == 200
    assert resp.json()["fingerprint"] == generated_key.fingerprint
    assert resp.json()["state"] == "ok"


def test_public_server_does_not_serve_an_inconsistent_pair(public_client, key_dir):
    private, _ = _pem_pair()
    _, other_public = _pem_pair()
    _write(key_dir, private, other_public)
    assert public_client.get(public_server.WELL_KNOWN_PATH).status_code == 404


def test_dashboard_shows_the_problem(key_dir):
    import main

    private, _ = _pem_pair()
    _write(key_dir, private, None)
    with TestClient(as_peer(main.app, "172.30.32.2")) as client:
        page = client.get("/").text
    assert 'data-key-state="public_missing"' in page
    assert 'id="btn-repair"' in page


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_every_problem_state_has_a_message(lang):
    translations = json.loads((APP_DIR / "translations" / f"{lang}.json").read_text("utf-8"))
    states = [
        value for name, value in vars(keys_module).items()
        if name.startswith("STATE_") and value not in ("ok", "missing")
    ]
    assert len(states) == 5
    for state in states:
        assert translations.get(f"key_state_{state}"), state
