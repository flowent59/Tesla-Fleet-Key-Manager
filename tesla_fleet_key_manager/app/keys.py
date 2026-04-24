"""
Tesla Fleet Key Manager - Cryptographic key management.

Handles generation, persistence and retrieval of the EC prime256v1 key pair
used to register with the Tesla Fleet API.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

logger = logging.getLogger(__name__)

DATA_DIR = Path(os.environ.get("DATA_DIR", "/config/tesla_fleet"))
PRIVATE_KEY_PATH = Path(os.environ.get("PRIVATE_KEY", DATA_DIR / "private.pem"))
PUBLIC_KEY_PATH = Path(os.environ.get("PUBLIC_KEY", DATA_DIR / "public.pem"))


@dataclass
class KeyInfo:
    exists: bool
    private_path: str
    public_path: str
    public_pem: Optional[str] = None
    created_at: Optional[str] = None
    fingerprint: Optional[str] = None


def ensure_data_dir() -> None:
    """Ensure the persistent data directory exists with strict perms."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
    except PermissionError:  # pragma: no cover
        logger.warning("Could not chmod %s", DATA_DIR)


def generate_keypair(force: bool = False) -> KeyInfo:
    """Generate a new EC prime256v1 key pair.

    Existing keys are only overwritten when ``force=True``.
    """
    ensure_data_dir()

    if PRIVATE_KEY_PATH.exists() and not force:
        logger.info("Key already exists at %s, skipping generation", PRIVATE_KEY_PATH)
        return read_key_info()

    logger.info("Generating new EC prime256v1 key pair")
    private_key = ec.generate_private_key(ec.SECP256R1())

    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    # Atomic write + strict perms on private key
    tmp_priv = PRIVATE_KEY_PATH.with_suffix(".pem.tmp")
    tmp_priv.write_bytes(private_pem)
    os.chmod(tmp_priv, 0o600)
    tmp_priv.replace(PRIVATE_KEY_PATH)

    tmp_pub = PUBLIC_KEY_PATH.with_suffix(".pem.tmp")
    tmp_pub.write_bytes(public_pem)
    os.chmod(tmp_pub, 0o644)
    tmp_pub.replace(PUBLIC_KEY_PATH)

    logger.info("Key pair generated successfully")
    return read_key_info()


def read_key_info() -> KeyInfo:
    """Return metadata about current key pair."""
    info = KeyInfo(
        exists=PRIVATE_KEY_PATH.exists() and PUBLIC_KEY_PATH.exists(),
        private_path=str(PRIVATE_KEY_PATH),
        public_path=str(PUBLIC_KEY_PATH),
    )

    if not info.exists:
        return info

    try:
        info.public_pem = PUBLIC_KEY_PATH.read_text(encoding="utf-8").strip()
        stat = PUBLIC_KEY_PATH.stat()
        info.created_at = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")
        info.fingerprint = _fingerprint(info.public_pem)
    except Exception as exc:  # pragma: no cover
        logger.exception("Failed to read public key: %s", exc)
        info.exists = False

    return info


def _fingerprint(public_pem: str) -> str:
    """Return a short human-readable fingerprint (SHA-256, first 16 hex chars)."""
    import hashlib

    return hashlib.sha256(public_pem.encode("utf-8")).hexdigest()[:16].upper()


def read_public_pem_bytes() -> Optional[bytes]:
    if not PUBLIC_KEY_PATH.exists():
        return None
    return PUBLIC_KEY_PATH.read_bytes()