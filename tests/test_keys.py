"""Key generation and persistence."""
from __future__ import annotations

import logging
import stat

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import keys as keys_module


def test_no_key_initially(key_dir):
    info = keys_module.read_key_info()
    assert info.exists is False
    assert info.public_pem is None
    assert keys_module.read_public_pem_bytes() is None


def test_generate_creates_matching_prime256v1_pair(key_dir):
    info = keys_module.generate_keypair()

    assert info.exists is True
    private = serialization.load_pem_private_key(
        (key_dir / "private.pem").read_bytes(), password=None
    )
    public = serialization.load_pem_public_key((key_dir / "public.pem").read_bytes())
    assert isinstance(private, ec.EllipticCurvePrivateKey)
    assert isinstance(private.curve, ec.SECP256R1)
    assert private.public_key().public_numbers() == public.public_numbers()
    assert info.public_pem.startswith("-----BEGIN PUBLIC KEY-----")
    assert len(info.fingerprint) == 16


def test_file_permissions(key_dir):
    keys_module.generate_keypair()

    assert stat.S_IMODE(key_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE((key_dir / "private.pem").stat().st_mode) == 0o600
    assert stat.S_IMODE((key_dir / "public.pem").stat().st_mode) == 0o644
    assert not list(key_dir.glob("*.tmp"))


def test_generate_does_not_overwrite_existing_key(key_dir):
    first = keys_module.generate_keypair()
    private_before = (key_dir / "private.pem").read_bytes()

    second = keys_module.generate_keypair(force=False)

    assert second.fingerprint == first.fingerprint
    assert (key_dir / "private.pem").read_bytes() == private_before


def test_force_regenerates_key(key_dir):
    first = keys_module.generate_keypair()
    second = keys_module.generate_keypair(force=True)

    assert second.exists
    assert second.fingerprint != first.fingerprint


def test_private_key_never_logged(key_dir, caplog):
    caplog.set_level(logging.DEBUG)
    keys_module.generate_keypair()
    keys_module.generate_keypair(force=True)

    private_pem = (key_dir / "private.pem").read_text()
    body = "".join(private_pem.strip().splitlines()[1:-1])
    assert "PRIVATE KEY" not in caplog.text
    assert body[:32] not in caplog.text
