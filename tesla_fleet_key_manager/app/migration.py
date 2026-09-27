"""One-time, idempotent migration of the key store to the add-on's own folder.

Up to 1.0.0 the keys lived in Home Assistant's configuration folder
(``/config/tesla_fleet`` inside the container, with ``map: config:rw``, which
gave the add-on write access to the whole Home Assistant configuration).
The add-on now maps its own ``addon_config`` folder (``/config`` inside the
container, keys in ``/config/keys``) and Home Assistant's folder read-only at
``/homeassistant``, only to find these legacy files (AppArmor limits that
mount to ``/homeassistant/tesla_fleet``).

Rules:

* the legacy folder is never modified: it stays as the rollback copy;
* the new store is written with the key store transaction (``keys._commit``),
  then every copied file is compared byte for byte with its source;
* an existing key in the new store is never overwritten: if it differs from
  the legacy one, nothing is changed and a warning is logged;
* running it again is a no-op.

Run by ``run.sh`` before the servers start: ``python3 -m migration``.
A failure stops the add-on (exit code 1) rather than starting without keys.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import keys as keys_module

logger = logging.getLogger("tesla_fleet.migration")

LEGACY_DATA_DIR = Path(os.environ.get("LEGACY_DATA_DIR", "/homeassistant/tesla_fleet"))
MARKER_FILENAME = "migrated_from.json"

NO_LEGACY = "no_legacy"
MIGRATED = "migrated"
ALREADY_MIGRATED = "already_migrated"
CONFLICT = "conflict"


class MigrationError(Exception):
    """The legacy keys could not be copied safely; the add-on must not start."""


def _legacy_fingerprint(private: bytes | None, public: bytes | None) -> str | None:
    try:
        return keys_module._validate_pair_bytes(private, public)
    except keys_module._InvalidKey:
        return None


def migrate() -> str:
    legacy_private = LEGACY_DATA_DIR / "private.pem"
    legacy_public = LEGACY_DATA_DIR / "public.pem"
    try:
        private = legacy_private.read_bytes() if legacy_private.is_file() else None
        public = legacy_public.read_bytes() if legacy_public.is_file() else None
    except OSError as exc:
        raise MigrationError(f"cannot read legacy key files ({type(exc).__name__})") from None
    if private is None and public is None:
        return NO_LEGACY

    legacy_fp = _legacy_fingerprint(private, public)
    with keys_module._locked(exclusive=True):
        keys_module._recover_locked()
        current = keys_module._inspect()

        if current.state != keys_module.STATE_MISSING:
            if current.state == keys_module.STATE_OK and current.fingerprint == legacy_fp:
                logger.info(
                    "Keys already migrated (fingerprint %s); the legacy copy in %s is no "
                    "longer used and can be deleted once you are satisfied",
                    legacy_fp, LEGACY_DATA_DIR,
                )
                return ALREADY_MIGRATED
            logger.warning(
                "Legacy keys in %s (fingerprint %s) differ from the current keys "
                "(state %s, fingerprint %s): nothing was changed",
                LEGACY_DATA_DIR, legacy_fp or "invalid", current.state, current.fingerprint,
            )
            return CONFLICT

        files: dict[Path, tuple[bytes, int]] = {}
        if private is not None:
            files[keys_module.PRIVATE_KEY_PATH] = (private, keys_module.PRIVATE_MODE)
        if public is not None:
            files[keys_module.PUBLIC_KEY_PATH] = (public, keys_module.PUBLIC_MODE)
        if legacy_fp is not None:
            created_at = datetime.fromtimestamp(
                (legacy_private if private is not None else legacy_public).stat().st_mtime, UTC
            ).isoformat(timespec="seconds")
            files[keys_module._meta_path()] = (
                keys_module._meta_bytes(legacy_fp, created_at, "migrated_file_mtime"),
                keys_module.META_MODE,
            )
        try:
            keys_module._commit(files)
        except OSError as exc:
            raise MigrationError(f"cannot write the new key store ({type(exc).__name__})") from None

        for target, source in (
            (keys_module.PRIVATE_KEY_PATH, private),
            (keys_module.PUBLIC_KEY_PATH, public),
        ):
            if source is not None and target.read_bytes() != source:
                raise MigrationError(f"verification failed for {target.name}")

        migrated = keys_module._inspect()
        marker = {
            "source": str(LEGACY_DATA_DIR),
            "migrated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "fingerprint": legacy_fp,
            "state": migrated.state,
        }
        keys_module._write_durable(
            keys_module.DATA_DIR / MARKER_FILENAME,
            (json.dumps(marker, indent=2) + "\n").encode(),
            0o600,
        )
        logger.warning(
            "Keys migrated from %s to %s (state %s, fingerprint %s). The legacy folder "
            "was left untouched as a rollback copy.",
            LEGACY_DATA_DIR, keys_module.DATA_DIR, migrated.state, legacy_fp or "invalid",
        )
        return MIGRATED


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] migration: %(message)s")
    keys_module.ensure_data_dir()
    try:
        outcome = migrate()
    except MigrationError as exc:
        logger.error(
            "Key migration failed: %s. The add-on stops to avoid running without your "
            "keys; the legacy files in %s are untouched.", exc, LEGACY_DATA_DIR,
        )
        return 1
    logger.info("Key store check: %s", outcome)
    return 0


if __name__ == "__main__":
    sys.exit(main())
