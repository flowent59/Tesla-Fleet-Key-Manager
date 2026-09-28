"""Controlled import of an existing Tesla key pair (#14).

Every key used here is generated during the test run: no key material is
stored in the repository.
"""
from __future__ import annotations

import logging
import stat
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

import constants
import i18n
import keys as keys_module

EC_PARAMETERS_P256 = (
    b"-----BEGIN EC PARAMETERS-----\nBggqhkjOPQMBBw==\n-----END EC PARAMETERS-----\n"
)


class SimulatedCrash(Exception):
    pass


def _private(key, fmt=serialization.PrivateFormat.PKCS8, encryption=None) -> bytes:
    encryption = encryption or serialization.NoEncryption()
    return key.private_bytes(serialization.Encoding.PEM, fmt, encryption)


def _public(key) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _fingerprint(key) -> str:
    return keys_module._fingerprint(_public(key).decode("ascii"))


@pytest.fixture
def p256():
    return ec.generate_private_key(ec.SECP256R1())


def _store(key_dir: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in key_dir.glob("*.pem")}


def _backups(key_dir: Path) -> list[Path]:
    root = key_dir / keys_module.BACKUP_DIRNAME
    return sorted(root.iterdir()) if root.exists() else []


# ---------------------------------------------------------------------------
# Accepted formats (empty store: no confirmation needed)
# ---------------------------------------------------------------------------
FORMATS = {
    "pkcs8": lambda k: _private(k),
    "ec_traditional": lambda k: _private(k, serialization.PrivateFormat.TraditionalOpenSSL),
    "ec_with_parameters": lambda k: EC_PARAMETERS_P256
    + _private(k, serialization.PrivateFormat.TraditionalOpenSSL),
    "crlf": lambda k: _private(k).replace(b"\n", b"\r\n"),
    "surrounding_whitespace": lambda k: b"\n  " + _private(k) + b"\n\n",
}


@pytest.mark.parametrize("fmt", FORMATS)
def test_import_accepted_formats_into_empty_store(key_dir, p256, fmt):
    info, backup, changed = keys_module.import_keypair(FORMATS[fmt](p256), None, None)
    assert changed and backup is None
    assert info.state == "ok"
    assert info.fingerprint == _fingerprint(p256)
    # Stored in the canonical form of a generated pair.
    stored_private = (key_dir / "private.pem").read_bytes()
    assert stored_private.startswith(b"-----BEGIN PRIVATE KEY-----")
    assert keys_module._load_private(stored_private).private_numbers() == p256.private_numbers()
    assert (key_dir / "public.pem").read_bytes() == _public(p256)
    assert stat.S_IMODE((key_dir / "private.pem").stat().st_mode) == 0o600
    assert keys_module._read_meta()["created_at_source"] == "imported"
    assert keys_module.read_public_pem_bytes() == _public(p256)


def test_import_with_matching_public_key(key_dir, p256):
    public = _public(p256).replace(b"\n", b"\r\n")  # formatting does not matter
    info, _, changed = keys_module.import_keypair(_private(p256), public, None)
    assert changed and info.state == "ok"
    assert (key_dir / "public.pem").read_bytes() == _public(p256)


def test_empty_public_field_means_derive(key_dir, p256):
    info, _, _ = keys_module.import_keypair(_private(p256), b"   \n", None)
    assert info.fingerprint == _fingerprint(p256)


# ---------------------------------------------------------------------------
# Rejections: nothing is written
# ---------------------------------------------------------------------------
def _rejections():
    good = ec.generate_private_key(ec.SECP256R1())
    other = ec.generate_private_key(ec.SECP256R1())
    p384 = ec.generate_private_key(ec.SECP384R1())
    return {
        "mismatch": (_private(good), _public(other)),
        "wrong_curve": (_private(p384), None),
        "not_ec_rsa": (_private(rsa.generate_private_key(65537, 2048)), None),
        "not_ec_ed25519": (_private(ed25519.Ed25519PrivateKey.generate()), None),
        "encrypted": (_private(good, encryption=serialization.BestAvailableEncryption(b"pw")),
                      None),
        "corrupted": (_private(good)[:60] + b"AAAA" + _private(good)[64:], None),
        "truncated": (_private(good)[:-40], None),
        "public_in_private_field": (_public(good), None),
        "garbage": (b"hello", None),
        "empty": (b"", None),
        "blank": (b"  \n ", None),
        "too_large": (_private(good) + b"#" * keys_module.MAX_IMPORT_BYTES, None),
        "public_too_large": (_private(good), _public(good) + b"#" * keys_module.MAX_IMPORT_BYTES),
        "private_in_public_field": (_private(good), _private(good)),
        "public_wrong_curve": (_private(good), _public(p384)),
        "public_unreadable": (_private(good), b"-----BEGIN PUBLIC KEY-----\nAAAA\n-----END"),
    }


REJECTIONS = _rejections()
EXPECTED_PROBLEM = {
    "mismatch": "mismatch",
    "wrong_curve": "wrong_curve",
    "not_ec_rsa": "not_ec",
    "not_ec_ed25519": "not_ec",
    "encrypted": "encrypted",
    "corrupted": "unreadable",
    "truncated": "unreadable",
    "public_in_private_field": "not_private",
    "garbage": "not_private",
    "empty": "private_missing",
    "blank": "private_missing",
    "too_large": "too_large",
    "public_too_large": "too_large",
    "private_in_public_field": "public_is_private",
    "public_wrong_curve": "public_wrong_curve",
    "public_unreadable": "public_unreadable",
}


@pytest.mark.parametrize("case", REJECTIONS)
def test_invalid_import_is_rejected_on_empty_store(key_dir, case):
    private, public = REJECTIONS[case]
    with pytest.raises(keys_module.KeyImportError) as exc:
        keys_module.import_keypair(private, public, None)
    assert exc.value.problem == EXPECTED_PROBLEM[case]
    assert exc.value.reason == "import_invalid"
    assert keys_module.read_key_info().state == "missing"
    assert not list(key_dir.glob("*.pem"))


@pytest.mark.parametrize("case", ["mismatch", "wrong_curve", "encrypted", "corrupted"])
def test_invalid_import_never_touches_an_existing_key(generated_key, key_dir, case):
    before = _store(key_dir)
    private, public = REJECTIONS[case]
    with pytest.raises(keys_module.KeyImportError):
        keys_module.import_keypair(private, public, generated_key.fingerprint)
    assert _store(key_dir) == before
    assert _backups(key_dir) == []


# ---------------------------------------------------------------------------
# Replacing an existing key: confirmation and backup
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("confirm", [None, "", "WRONG", "deadbeef"])
def test_replacing_a_key_needs_its_fingerprint(generated_key, key_dir, p256, confirm):
    before = _store(key_dir)
    with pytest.raises(keys_module.KeyStoreError) as exc:
        keys_module.import_keypair(_private(p256), None, confirm)
    assert exc.value.reason == "confirmation_mismatch"
    assert _store(key_dir) == before
    assert _backups(key_dir) == []


def test_replacing_a_key_backs_it_up_first_and_restore_brings_it_back(
    generated_key, key_dir, p256
):
    info, backup, changed = keys_module.import_keypair(
        _private(p256), None, generated_key.fingerprint
    )
    assert changed
    assert info.fingerprint == _fingerprint(p256)
    assert backup is not None and backup.reason == "before_import"
    assert backup.fingerprint == generated_key.fingerprint and backup.valid

    restored, _ = keys_module.restore_backup(backup.id, backup.fingerprint)
    assert restored.fingerprint == generated_key.fingerprint
    assert restored.created_at == generated_key.created_at


def test_importing_the_key_in_use_changes_nothing(generated_key, key_dir):
    before = _store(key_dir)
    meta_before = keys_module._meta_path().read_bytes()
    private = keys_module._load_private((key_dir / "private.pem").read_bytes())
    # Same key in another format, without confirmation: not a rotation.
    info, backup, changed = keys_module.import_keypair(
        _private(private, serialization.PrivateFormat.TraditionalOpenSSL), None, None
    )
    assert not changed and backup is None
    assert info.fingerprint == generated_key.fingerprint
    assert _store(key_dir) == before
    assert keys_module._meta_path().read_bytes() == meta_before
    assert _backups(key_dir) == []


def test_import_replaces_damaged_material_after_backup(key_dir, p256):
    key_dir.mkdir(parents=True, exist_ok=True)
    (key_dir / "private.pem").write_bytes(b"not a key")
    assert keys_module.read_key_info().state == "invalid_private"
    with pytest.raises(keys_module.KeyStoreError):
        keys_module.import_keypair(_private(p256), None, None)
    info, backup, _ = keys_module.import_keypair(_private(p256), None, "invalid_private")
    assert info.state == "ok"
    assert backup is not None and not backup.valid  # damaged copy kept, not restorable


def test_imported_key_survives_restart(key_dir, p256):
    keys_module.import_keypair(_private(p256), None, None)
    info = keys_module.startup_check()
    assert info.state == "ok"
    assert info.fingerprint == _fingerprint(p256)
    assert keys_module.read_key_info().created_at == info.created_at


@pytest.mark.parametrize("point", ["staged", "marked", "renamed:private.pem"])
def test_interrupted_import_never_leaves_a_mixed_pair(generated_key, key_dir, p256,
                                                       monkeypatch, point):
    def crash(name):
        if name == point:
            raise SimulatedCrash(name)

    monkeypatch.setattr(keys_module, "_crash_point", crash)
    with pytest.raises(SimulatedCrash):
        keys_module.import_keypair(_private(p256), None, generated_key.fingerprint)
    monkeypatch.setattr(keys_module, "_crash_point", lambda name: None)  # "restart"
    info = keys_module.startup_check()
    assert info.state == "ok"
    assert info.fingerprint in (generated_key.fingerprint, _fingerprint(p256))


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def _pem_str(data: bytes) -> str:
    return data.decode("ascii")


def test_api_import_on_empty_store(admin_client, public_client, p256, caplog):
    caplog.set_level(logging.DEBUG)
    private = _private(p256)
    resp = admin_client.post("/api/key/import", json={"private_pem": _pem_str(private)})
    assert resp.status_code == 200
    body = resp.json()
    assert body["changed"] is True and body["state"] == "ok"
    assert body["fingerprint"] == _fingerprint(p256)
    assert "PRIVATE KEY" not in resp.text
    assert resp.headers["cache-control"] == "no-store"
    served = public_client.get(constants.WELL_KNOWN_PATH)
    assert served.content == _public(p256)
    for line in private.decode().splitlines():
        if "-----" not in line:
            assert line not in caplog.text


def test_api_import_replacing_a_key(admin_client, generated_key, p256):
    resp = admin_client.post("/api/key/import", json={
        "private_pem": _pem_str(_private(p256)), "public_pem": _pem_str(_public(p256)),
        "confirm": generated_key.fingerprint})
    assert resp.status_code == 200
    body = resp.json()
    assert body["backup"]["reason"] == "before_import"
    assert body["backup"]["fingerprint"] == generated_key.fingerprint
    backups = admin_client.get("/api/key/backups").json()["backups"]
    assert backups[0]["reason"] == "before_import"


def test_api_import_without_confirmation_is_a_conflict(admin_client, generated_key, p256):
    resp = admin_client.post("/api/key/import", json={"private_pem": _pem_str(_private(p256))})
    assert resp.status_code == 409
    assert resp.json()["reason"] == "confirmation_mismatch"
    assert resp.json()["key"]["fingerprint"] == generated_key.fingerprint


@pytest.mark.parametrize(
    "case", ["mismatch", "encrypted", "wrong_curve", "public_in_private_field"]
)
def test_api_invalid_import(admin_client, case):
    private, public = REJECTIONS[case]
    payload = {"private_pem": _pem_str(private)}
    if public is not None:
        payload["public_pem"] = _pem_str(public)
    resp = admin_client.post("/api/key/import", json=payload)
    assert resp.status_code == 400
    assert resp.json() == {"ok": False, "reason": "import_invalid",
                           "problem": EXPECTED_PROBLEM[case]}
    assert "PRIVATE KEY" not in resp.text


def test_api_oversized_or_missing_fields_do_not_echo(admin_client, p256):
    huge = _pem_str(_private(p256)) + "#" * keys_module.MAX_IMPORT_BYTES
    resp = admin_client.post("/api/key/import", json={"private_pem": huge})
    assert resp.status_code in (413, 422)
    assert "PRIVATE KEY" not in resp.text
    assert admin_client.post("/api/key/import", json={}).status_code == 422


def test_api_import_is_ingress_only(admin_client_from, p256, key_dir):
    resp = admin_client_from("192.168.1.50").post(
        "/api/key/import", json={"private_pem": _pem_str(_private(p256))})
    assert resp.status_code == 403
    assert keys_module.read_key_info().state == "missing"


def test_public_server_has_no_import_route(public_client, p256):
    resp = public_client.post("/api/key/import", json={"private_pem": _pem_str(_private(p256))})
    assert resp.status_code == 404


def test_every_import_problem_and_backup_reason_is_translated():
    for lang in ("en", "fr"):
        translations = i18n.load_language(lang)
        for problem in set(EXPECTED_PROBLEM.values()):
            assert f"import_err_{problem}" in translations, (lang, problem)
        assert "backup_reason_before_import" in translations
