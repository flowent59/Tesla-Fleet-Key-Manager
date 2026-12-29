"""
Tesla Fleet Key Manager - Cryptographic key management.

Handles generation, validation, persistence and retrieval of the EC
prime256v1 (P-256) key pair used to register with the Tesla Fleet API.

Integrity rules
---------------
* A pair is reported healthy (``state == "ok"``) only when the private key is
  a readable, unencrypted P-256 key and ``public.pem`` holds exactly the public
  key derived from it. Anything else gets an explicit state (see ``STATE_*``)
  and is never served by the public endpoint.
* Files are replaced as one transaction: every new file is first written and
  fsynced next to its target (``*.new``), then a commit marker is written, then
  each staged file is renamed over its target. An interruption before the
  marker is rolled back, after it rolled forward (``_recover_locked``), so a
  restart never sees a half-replaced pair.
* All writers hold an exclusive ``flock`` on the data directory (shared by the
  dashboard and the public server processes); readers hold a shared one, so a
  read never observes a pair in the middle of a replacement.
* The creation date is stored in ``key_meta.json`` instead of relying on file
  modification times.
* Rotation and restore always start with a verified backup in ``backups/``
  (``0700``, files ``0600``, ``MAX_BACKUPS`` kept); if the backup fails,
  nothing is overwritten. Rotation requires the caller to confirm the
  fingerprint of the key being replaced (checked under the lock).
* An existing pair can be imported (``import_keypair``): it must be a P-256
  private key (and, if given, its matching public key); it is stored in the
  same canonical form as a generated pair, after the same confirmation and
  backup as a rotation. Importing the pair already in use changes nothing.

Nothing in this module ever logs or returns private key material.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

logger = logging.getLogger(__name__)

# /config is the add-on's own `app_config` folder (see config.yaml).
DATA_DIR = Path(os.environ.get("DATA_DIR", "/config/keys"))
PRIVATE_KEY_PATH = Path(os.environ.get("PRIVATE_KEY", DATA_DIR / "private.pem"))
PUBLIC_KEY_PATH = Path(os.environ.get("PUBLIC_KEY", DATA_DIR / "public.pem"))
HOME_ASSISTANT_KEY_PATH = Path(
    os.environ.get("HOME_ASSISTANT_KEY_PATH", "/homeassistant/tesla_fleet.key")
)

SOURCE_AUTO = "auto"
SOURCE_HOME_ASSISTANT = "home_assistant"
SOURCE_STANDALONE = "standalone"
SOURCE_CONFLICT = "source_conflict"
SOURCE_CONFIG_FILENAME = "key_source.json"

META_FILENAME = "key_meta.json"
LOCK_FILENAME = ".keys.lock"
COMMIT_MARKER_FILENAME = ".keys.commit"
STAGED_SUFFIX = ".new"
METADATA_VERSION = 1

PRIVATE_MODE = 0o600
PUBLIC_MODE = 0o644
META_MODE = 0o600
DIR_MODE = 0o700

STATE_OK = "ok"
STATE_MISSING = "missing"  # no key at all: generation allowed
STATE_PUBLIC_MISSING = "public_missing"  # valid private key only: repairable
STATE_INVALID_PUBLIC = "invalid_public"  # valid private, unreadable public: repairable
STATE_PRIVATE_MISSING = "private_missing"  # public key without its private key
STATE_INVALID_PRIVATE = "invalid_private"  # unreadable/encrypted/not P-256
STATE_MISMATCH = "mismatch"  # both valid but not the same key pair

REPAIRABLE_STATES = frozenset({STATE_PUBLIC_MISSING, STATE_INVALID_PUBLIC})

BACKUP_DIRNAME = "backups"
BACKUP_INFO_FILENAME = "backup.json"
MAX_BACKUPS = 5
BACKUP_FILE_MODE = 0o600
# <UTC timestamp to the microsecond>Z-<fingerprint or STATE>[-n]: ids sort chronologically.
# A P-256 private key PEM is ~250 bytes (~300 with EC PARAMETERS); anything
# much larger is not a single key.
MAX_IMPORT_BYTES = 8192

_BACKUP_ID_RE = re.compile(r"^\d{8}T\d{12}Z-[0-9A-Z_]{1,32}(?:-\d{1,3})?$")


class KeyStoreError(Exception):
    """An operation refused because of the current key state."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class KeyImportError(KeyStoreError):
    """The key material offered for import is not an acceptable P-256 pair."""

    def __init__(self, problem: str):
        super().__init__("import_invalid")
        self.problem = problem  # short machine-readable detail, never key material


class _InvalidKey(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class BackupInfo:
    id: str
    fingerprint: str | None  # fingerprint of the backed-up pair (None if it was unhealthy)
    state: str  # key state when the backup was taken
    key_created_at: str | None
    backed_up_at: str
    reason: str  # before_rotation | before_restore | manual
    valid: bool  # the backup holds a healthy P-256 pair and can be restored


@dataclass
class KeyInfo:
    exists: bool  # True only for a healthy, consistent pair
    private_path: str
    public_path: str
    state: str = STATE_MISSING
    repairable: bool = False
    problem: str | None = None  # short machine-readable detail, never key material
    public_pem: str | None = None
    created_at: str | None = None
    fingerprint: str | None = None
    source: str = SOURCE_STANDALONE
    source_path: str | None = "app_config/keys/private.pem"
    source_mode: str = SOURCE_AUTO
    ha_state: str = STATE_MISSING
    ha_fingerprint: str | None = None
    ha_changed: bool = False
    standalone_fingerprint: str | None = None
    standalone_state: str = STATE_MISSING
    has_source_conflict: bool = False
    source_selected_at: str | None = None


# ---------------------------------------------------------------------------
# Paths and locking
# ---------------------------------------------------------------------------
def _meta_path() -> Path:
    return DATA_DIR / META_FILENAME


def _marker_path() -> Path:
    return DATA_DIR / COMMIT_MARKER_FILENAME


def _staged(path: Path) -> Path:
    return path.with_name(path.name + STAGED_SUFFIX)


def _managed_files() -> list[Path]:
    return [PRIVATE_KEY_PATH, PUBLIC_KEY_PATH, _meta_path()]


def ensure_data_dir() -> None:
    """Ensure the persistent data directory exists with strict perms."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, DIR_MODE)
    except PermissionError:  # pragma: no cover
        logger.warning("Could not chmod %s", DATA_DIR)


_thread_lock = threading.RLock()


@contextlib.contextmanager
def _locked(exclusive: bool) -> Iterator[None]:
    """Cross-process lock on the key store (flock on a lock file).

    Each call opens its own descriptor, so the lock also serialises threads of
    the same process. Never nest a shared lock inside an exclusive one.
    """
    ensure_data_dir()
    guard = _thread_lock if exclusive else contextlib.nullcontext()
    with guard:
        fd = os.open(DATA_DIR / LOCK_FILENAME, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


# ---------------------------------------------------------------------------
# Low-level durable writes
# ---------------------------------------------------------------------------
def _crash_point(name: str) -> None:
    """Hook for tests simulating a process killed at ``name``. No-op in production."""


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_durable(path: Path, data: bytes, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(fd, mode)  # independent of the process umask
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _commit(files: dict[Path, tuple[bytes, int]]) -> None:
    """Replace ``files`` ({target: (content, mode)}) as a single transaction."""
    staged: dict[Path, Path] = {}
    marker = _marker_path()
    try:
        for target, (data, mode) in files.items():
            tmp = _staged(target)
            _write_durable(tmp, data, mode)
            staged[target] = tmp
        for directory in {t.parent for t in staged}:
            _fsync_dir(directory)
        _crash_point("staged")

        marker_tmp = marker.with_name(marker.name + ".tmp")
        payload = json.dumps({"files": [str(t) for t in staged]}).encode()
        _write_durable(marker_tmp, payload, 0o600)
        os.replace(marker_tmp, marker)
        _fsync_dir(marker.parent)
    except Exception:
        # Not committed yet: roll back.
        for tmp in staged.values():
            with contextlib.suppress(FileNotFoundError):
                tmp.unlink()
        raise
    _crash_point("marked")

    # Committed: from here on, recovery rolls forward.
    for target, tmp in staged.items():
        os.replace(tmp, target)
        _crash_point(f"renamed:{target.name}")
    for directory in {t.parent for t in staged}:
        _fsync_dir(directory)
    marker.unlink()
    _fsync_dir(marker.parent)


def _needs_recovery() -> bool:
    return _marker_path().exists() or any(_staged(p).exists() for p in _managed_files())


def _recover_locked() -> None:
    """Finish or undo an interrupted transaction. Caller holds the exclusive lock."""
    marker = _marker_path()
    marker_tmp = marker.with_name(marker.name + ".tmp")
    if marker.exists():
        try:
            targets = [Path(p) for p in json.loads(marker.read_text())["files"]]
        except (OSError, ValueError, KeyError, TypeError):
            targets = _managed_files()
        for target in targets:
            tmp = _staged(target)
            if tmp.exists():
                os.replace(tmp, target)
        for directory in {t.parent for t in targets}:
            _fsync_dir(directory)
        marker.unlink()
        _fsync_dir(marker.parent)
        logger.warning("Completed a key update that was interrupted after its commit point")
    else:
        discarded = False
        for target in _managed_files():
            tmp = _staged(target)
            if tmp.exists():
                tmp.unlink()
                discarded = True
        if discarded:
            logger.warning("Discarded a key update that was interrupted before its commit point")
    with contextlib.suppress(FileNotFoundError):
        marker_tmp.unlink()


def _recover_if_needed() -> None:
    if _needs_recovery():
        with _locked(exclusive=True):
            _recover_locked()


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _load_private(data: bytes) -> ec.EllipticCurvePrivateKey:
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except TypeError:
        raise _InvalidKey("encrypted") from None
    except (ValueError, UnsupportedAlgorithm):
        raise _InvalidKey("unreadable") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise _InvalidKey("not_ec")
    if not isinstance(key.curve, ec.SECP256R1):
        raise _InvalidKey("wrong_curve")
    return key


def _load_public(data: bytes) -> ec.EllipticCurvePublicKey:
    try:
        key = serialization.load_pem_public_key(data)
    except (ValueError, UnsupportedAlgorithm):
        raise _InvalidKey("unreadable") from None
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise _InvalidKey("not_ec")
    if not isinstance(key.curve, ec.SECP256R1):
        raise _InvalidKey("wrong_curve")
    return key


def _public_pem_of(private_key: ec.EllipticCurvePrivateKey) -> bytes:
    return private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _fingerprint(public_pem: str) -> str:
    """Hash canonical public PEM so harmless line ending changes keep identity."""
    public_key = serialization.load_pem_public_key(public_pem.encode("ascii"))
    canonical = public_key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(canonical.strip()).hexdigest()[:16].upper()


def _read_optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _read_or_problem(path: Path) -> tuple[bytes | None, str | None]:
    """Content of a file, or why an existing one cannot be read."""
    try:
        return _read_optional(path), None
    except OSError as exc:
        logger.warning("Cannot read %s (%s)", path.name, type(exc).__name__)
        return None, "unreadable"


def _read_meta() -> dict:
    try:
        meta = json.loads(_meta_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _inspect() -> KeyInfo:
    """Validate the stored pair. Caller holds a lock (shared or exclusive)."""
    info = KeyInfo(
        exists=False, private_path=str(PRIVATE_KEY_PATH), public_path=str(PUBLIC_KEY_PATH)
    )
    private_bytes, private_problem = _read_or_problem(PRIVATE_KEY_PATH)
    public_bytes, public_problem = _read_or_problem(PUBLIC_KEY_PATH)

    if private_problem:
        info.state, info.problem = STATE_INVALID_PRIVATE, private_problem
        return info
    if private_bytes is None:
        info.state = STATE_MISSING if public_bytes is None else STATE_PRIVATE_MISSING
        return info

    try:
        private_key = _load_private(private_bytes)
    except _InvalidKey as err:
        info.state, info.problem = STATE_INVALID_PRIVATE, err.reason
        return info

    derived = _public_pem_of(private_key).decode("ascii")
    if public_problem:
        info.state, info.repairable, info.problem = STATE_INVALID_PUBLIC, True, public_problem
        info.fingerprint = _fingerprint(derived)
        return info
    if public_bytes is None:
        info.state, info.repairable = STATE_PUBLIC_MISSING, True
        info.fingerprint = _fingerprint(derived)
        return info

    try:
        public_key = _load_public(public_bytes)
    except _InvalidKey as err:
        info.state, info.repairable, info.problem = STATE_INVALID_PUBLIC, True, err.reason
        info.fingerprint = _fingerprint(derived)
        return info

    if public_key.public_numbers() != private_key.public_key().public_numbers():
        info.state = STATE_MISMATCH
        return info

    info.state, info.exists = STATE_OK, True
    info.public_pem = public_bytes.decode("ascii").strip()
    info.fingerprint = _fingerprint(info.public_pem)
    meta = _read_meta()
    if meta.get("fingerprint") == info.fingerprint:
        info.created_at = meta.get("created_at")
    return info


# ---------------------------------------------------------------------------
# Home Assistant key and active source
# ---------------------------------------------------------------------------
def _source_config_path() -> Path:
    return DATA_DIR / SOURCE_CONFIG_FILENAME


def _source_config_locked() -> dict:
    try:
        value = json.loads(_source_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_source_config_locked(value: dict) -> None:
    """Persist only source choice and public fingerprints, never key material."""
    path = _source_config_path()
    tmp = path.with_name(path.name + ".new")
    _write_durable(tmp, (json.dumps(value, indent=2) + "\n").encode("utf-8"), META_MODE)
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def _inspect_home_assistant() -> KeyInfo:
    """Read the exact HA key without following a symlink or retaining its bytes."""
    info = KeyInfo(
        exists=False, private_path="home_assistant", public_path="derived",
        source=SOURCE_HOME_ASSISTANT, source_path="/config/tesla_fleet.key",
    )
    try:
        fd = os.open(HOME_ASSISTANT_KEY_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return info
    except OSError:
        info.state, info.problem = STATE_INVALID_PRIVATE, "unreadable"
        return info
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            info.state, info.problem = STATE_INVALID_PRIVATE, "not_regular"
            return info
        # A Tesla P-256 PEM is small. Reject oversized files before parsing.
        private_bytes = os.read(fd, MAX_IMPORT_BYTES + 1)
    except OSError:
        info.state, info.problem = STATE_INVALID_PRIVATE, "unreadable"
        return info
    finally:
        os.close(fd)
    if len(private_bytes) > MAX_IMPORT_BYTES:
        info.state, info.problem = STATE_INVALID_PRIVATE, "too_large"
        return info
    try:
        key = _load_private(private_bytes)
    except _InvalidKey as err:
        info.state, info.problem = STATE_INVALID_PRIVATE, err.reason
        return info
    info.public_pem = _public_pem_of(key).decode("ascii").strip()
    info.fingerprint = _fingerprint(info.public_pem)
    info.state, info.exists = STATE_OK, True
    return info


def _sources_conflict(ha: KeyInfo, standalone: KeyInfo) -> bool:
    """Never ignore existing but damaged standalone material when HA appears."""
    if not ha.exists or standalone.state == STATE_MISSING:
        return False
    return not standalone.exists or ha.fingerprint != standalone.fingerprint


def _active_info_locked() -> KeyInfo:
    """Choose a source and remember HA changes under the cross-process lock."""
    standalone = _inspect()
    ha = _inspect_home_assistant()
    config = _source_config_locked()
    mode = config.get("mode", SOURCE_AUTO)
    if mode not in (SOURCE_AUTO, SOURCE_HOME_ASSISTANT, SOURCE_STANDALONE):
        mode = SOURCE_AUTO

    previous = config.get("ha_fingerprint")
    if ha.exists and previous != ha.fingerprint:
        if previous:
            config["ha_changed"] = True
            logger.warning("Home Assistant public key fingerprint changed")
        config["ha_fingerprint"] = ha.fingerprint
        try:
            _write_source_config_locked(config)
        except OSError as exc:
            # Full or read-only disk: remembering the change can wait, publishing cannot.
            logger.error("Cannot save %s (%s)", SOURCE_CONFIG_FILENAME, type(exc).__name__)

    if mode == SOURCE_HOME_ASSISTANT:
        active = ha
    elif mode == SOURCE_STANDALONE:
        active = standalone
    elif ha.state != STATE_MISSING or config.get("ha_fingerprint"):
        if _sources_conflict(ha, standalone):
            active = KeyInfo(
                exists=False, private_path="", public_path="", state=SOURCE_CONFLICT,
                source=SOURCE_CONFLICT, source_path=None,
            )
        else:
            active = ha
    else:
        active = standalone

    active.source_mode = mode
    active.ha_state = ha.state
    active.ha_fingerprint = ha.fingerprint
    active.ha_changed = bool(config.get("ha_changed"))
    active.standalone_fingerprint = standalone.fingerprint
    active.standalone_state = standalone.state
    active.has_source_conflict = _sources_conflict(ha, standalone)
    active.source_selected_at = config.get("source_selected_at")
    return active


def set_source_mode(
    mode: str, expected: tuple[str | None, str | None, str] | None = None
) -> KeyInfo:
    """Select an explicit source, or return to safe automatic selection."""
    if mode not in (SOURCE_AUTO, SOURCE_HOME_ASSISTANT, SOURCE_STANDALONE):
        raise KeyStoreError("invalid_source")
    with _locked(exclusive=True):
        _recover_locked()
        if expected is not None:
            current = _active_info_locked()
            actual = (
                current.ha_fingerprint, current.standalone_fingerprint,
                current.standalone_state,
            )
            if actual != expected:
                raise KeyStoreError("source_changed")
        config = _source_config_locked()
        previous = config.get("mode", SOURCE_AUTO)
        config["mode"] = mode
        if previous != mode:
            config["source_selected_at"] = _now()
        _write_source_config_locked(config)
        info = _active_info_locked()
        if previous != mode:
            logger.info(
                "Key source changed from %s to %s (HA fingerprint %s, standalone fingerprint %s)",
                previous, mode, info.ha_fingerprint or "unavailable",
                info.standalone_fingerprint or "unavailable",
            )
        return info


def acknowledge_ha_key_change() -> KeyInfo:
    with _locked(exclusive=True):
        _recover_locked()
        config = _source_config_locked()
        config["ha_changed"] = False
        _write_source_config_locked(config)
        return _active_info_locked()


def _require_standalone_locked() -> None:
    active = _active_info_locked()
    if active.source != SOURCE_STANDALONE:
        raise KeyStoreError(
            SOURCE_CONFLICT if active.source == SOURCE_CONFLICT else "home_assistant_read_only"
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def read_key_snapshot() -> tuple[KeyInfo, bytes | None]:
    """Read public metadata and PEM from the same selected key generation."""
    with _locked(exclusive=True):
        _recover_locked()
        info = _active_info_locked()
        if not info.exists:
            return info, None
        if info.source == SOURCE_STANDALONE:
            return info, _read_optional(PUBLIC_KEY_PATH)
        return info, info.public_pem.encode("ascii") + b"\n"


def read_key_info() -> KeyInfo:
    """Return the active key source and public metadata."""
    return read_key_snapshot()[0]


def read_public_pem_bytes() -> bytes | None:
    """Derive the active public key on access; never persist the HA private key."""
    return read_key_snapshot()[1]


def _meta_bytes(fingerprint: str, created_at: str, source: str) -> bytes:
    meta = {
        "version": METADATA_VERSION,
        "algorithm": "EC P-256 (prime256v1)",
        "fingerprint": fingerprint,
        "created_at": created_at,
        "created_at_source": source,
    }
    return (json.dumps(meta, indent=2) + "\n").encode("utf-8")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _file_time(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="seconds")


def confirmation_token(info: KeyInfo) -> str:
    """Value a caller must send back to replace the current key material."""
    return info.fingerprint or info.state


def generate_keypair(force: bool = False) -> KeyInfo:
    """Generate a new EC P-256 key pair.

    Without ``force`` a healthy pair is returned unchanged, and existing but
    unhealthy key material is never overwritten (``KeyStoreError``): it must
    be repaired or explicitly replaced. With ``force`` any existing material is
    backed up first (see ``rotate_keypair`` for the confirmed variant).
    """
    with _locked(exclusive=True):
        _recover_locked()
        _require_standalone_locked()
        return _generate_locked(force=force)


def rotate_keypair(confirm: str) -> tuple[KeyInfo, BackupInfo | None]:
    """Replace the key pair, after a backup, if ``confirm`` names the current key.

    ``confirm`` must equal ``confirmation_token()`` of the current state (the
    current fingerprint for a healthy pair): a stale page or an accidental
    request cannot rotate a key it has not seen.
    """
    with _locked(exclusive=True):
        _recover_locked()
        _require_standalone_locked()
        current = _inspect()
        if current.state == STATE_MISSING:
            raise KeyStoreError(STATE_MISSING)
        if not isinstance(confirm, str) or confirm != confirmation_token(current):
            raise KeyStoreError("confirmation_mismatch")
        backup = _create_backup_locked("before_rotation")
        return _generate_locked(force=True, backed_up=True), backup


def _generate_locked(force: bool, backed_up: bool = False) -> KeyInfo:
    current = _inspect()
    if not force:
        if current.state == STATE_OK:
            logger.info(
                "Key already exists (fingerprint %s), skipping generation", current.fingerprint
            )
            return current
        if current.state != STATE_MISSING:
            raise KeyStoreError(current.state)
    elif current.state != STATE_MISSING and not backed_up:
        _create_backup_locked("before_rotation")

    logger.info("Generating new EC prime256v1 key pair")
    private_key = ec.generate_private_key(ec.SECP256R1())
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = _public_pem_of(private_key)
    fingerprint = _fingerprint(public_pem.decode("ascii"))
    _commit(
        {
            PRIVATE_KEY_PATH: (private_pem, PRIVATE_MODE),
            PUBLIC_KEY_PATH: (public_pem, PUBLIC_MODE),
            _meta_path(): (_meta_bytes(fingerprint, _now(), "generated"), META_MODE),
        }
    )
    info = _inspect()
    if info.state != STATE_OK:  # pragma: no cover - defensive
        raise KeyStoreError(info.state)
    logger.info("Key pair generated successfully (fingerprint %s)", info.fingerprint)
    return info


def import_keypair(
    private_pem: bytes, public_pem: bytes | None, confirm: str | None
) -> tuple[KeyInfo, BackupInfo | None, bool]:
    """Make an existing P-256 key pair the active one.

    ``private_pem``: unencrypted PKCS#8 (``BEGIN PRIVATE KEY``) or traditional
    EC (``BEGIN EC PRIVATE KEY``, optionally preceded by ``EC PARAMETERS``).
    ``public_pem``: optional; when given it must be the public key of that
    private key. Both are stored in the canonical form of a generated pair
    (PKCS#8 and SubjectPublicKeyInfo PEM), so the fingerprint shown is the one
    of the key Tesla will read.

    When a key (or damaged key material) is present, ``confirm`` must be its
    ``confirmation_token()`` and it is backed up first. Importing the pair
    already in use returns it unchanged (no backup, no write).

    Returns ``(info, backup, changed)``. Raises ``KeyImportError`` for
    unacceptable input and ``KeyStoreError`` for a missing confirmation.
    """
    private_key, public_bytes = _validate_import(private_pem, public_pem)
    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    fingerprint = _fingerprint(public_bytes.decode("ascii"))
    with _locked(exclusive=True):
        _recover_locked()
        _require_standalone_locked()
        current = _inspect()
        if current.state == STATE_OK and current.fingerprint == fingerprint:
            logger.info("Imported key is the key already in use (fingerprint %s)", fingerprint)
            return current, None, False
        backup = None
        if current.state != STATE_MISSING:
            if not isinstance(confirm, str) or confirm != confirmation_token(current):
                raise KeyStoreError("confirmation_mismatch")
            backup = _create_backup_locked("before_import")
        _commit(
            {
                PRIVATE_KEY_PATH: (private_bytes, PRIVATE_MODE),
                PUBLIC_KEY_PATH: (public_bytes, PUBLIC_MODE),
                _meta_path(): (_meta_bytes(fingerprint, _now(), "imported"), META_MODE),
            }
        )
        info = _inspect()
        if info.state != STATE_OK:  # pragma: no cover - defensive
            raise KeyStoreError(info.state)
        logger.warning("Existing key pair imported (fingerprint %s)", info.fingerprint)
        return info, backup, True


def _validate_import(
    private_pem: bytes, public_pem: bytes | None
) -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    """Return the private key and its canonical public PEM, or raise KeyImportError."""
    for data in (private_pem, public_pem):
        if data is not None and len(data) > MAX_IMPORT_BYTES:
            raise KeyImportError("too_large")
    if not private_pem or not private_pem.strip():
        raise KeyImportError("private_missing")
    if b"PRIVATE KEY" not in private_pem:
        # e.g. a public key or a certificate pasted in the private key field
        raise KeyImportError("not_private")
    try:
        private_key = _load_private(private_pem)
    except _InvalidKey as err:
        raise KeyImportError(err.reason) from None
    public_bytes = _public_pem_of(private_key)
    if public_pem is not None and public_pem.strip():
        if b"PRIVATE KEY" in public_pem:
            raise KeyImportError("public_is_private")
        try:
            given = _load_public(public_pem)
        except _InvalidKey as err:
            raise KeyImportError(f"public_{err.reason}") from None
        if given.public_numbers() != private_key.public_key().public_numbers():
            raise KeyImportError("mismatch")
    return private_key, public_bytes


def repair_public_key() -> KeyInfo:
    """Rebuild public.pem from a valid private key, without rotating the key."""
    with _locked(exclusive=True):
        _recover_locked()
        _require_standalone_locked()
        current = _inspect()
        if current.state == STATE_OK:
            return current
        if current.state not in REPAIRABLE_STATES:
            raise KeyStoreError(current.state)

        private_key = _load_private(PRIVATE_KEY_PATH.read_bytes())
        public_pem = _public_pem_of(private_key)
        fingerprint = _fingerprint(public_pem.decode("ascii"))
        meta = _read_meta()
        if meta.get("fingerprint") == fingerprint and meta.get("created_at"):
            source = meta.get("created_at_source", "generated")
            meta_bytes = _meta_bytes(fingerprint, meta["created_at"], source)
        else:
            meta_bytes = _meta_bytes(fingerprint, _file_time(PRIVATE_KEY_PATH), "file_mtime")
        _commit({PUBLIC_KEY_PATH: (public_pem, PUBLIC_MODE), _meta_path(): (meta_bytes, META_MODE)})
        info = _inspect()
        logger.warning("Public key rebuilt from the private key (fingerprint %s)", info.fingerprint)
        return info


def startup_check() -> KeyInfo:
    """Recover interrupted writes, harden permissions and record missing metadata."""
    with _locked(exclusive=True):
        _recover_locked()
        _cleanup_backup_leftovers_locked()
        if PRIVATE_KEY_PATH.exists():
            mode = PRIVATE_KEY_PATH.stat().st_mode & 0o777
            if mode != PRIVATE_MODE:
                try:
                    os.chmod(PRIVATE_KEY_PATH, PRIVATE_MODE)
                    logger.warning(
                        "Private key permissions were %o, reset to %o", mode, PRIVATE_MODE)
                except OSError as exc:
                    logger.error("Private key permissions are %o and cannot be reset (%s)",
                                 mode, type(exc).__name__)
        info = _inspect()
        if info.state == STATE_OK and info.created_at is None:
            # Installation created before key_meta.json existed: record the
            # best available creation date once, durably.
            meta = _meta_bytes(info.fingerprint, _file_time(PRIVATE_KEY_PATH), "file_mtime")
            try:
                _commit({_meta_path(): (meta, META_MODE)})
                info = _inspect()
            except OSError as exc:
                logger.error("Cannot save %s (%s)", META_FILENAME, type(exc).__name__)
        if info.state not in (STATE_OK, STATE_MISSING):
            logger.warning(
                "Key store is not healthy: state=%s problem=%s", info.state, info.problem
            )
        return _active_info_locked()


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------
class BackupError(KeyStoreError):
    """A backup could not be written: the operation that needed it is aborted."""


def _backups_dir() -> Path:
    return DATA_DIR / BACKUP_DIRNAME


def _ensure_backups_dir() -> Path:
    root = _backups_dir()
    root.mkdir(mode=DIR_MODE, exist_ok=True)
    os.chmod(root, DIR_MODE)
    return root


def _validate_pair_bytes(private_bytes: bytes | None, public_bytes: bytes | None) -> str:
    """Return the fingerprint of a healthy pair, or raise _InvalidKey."""
    if private_bytes is None or public_bytes is None:
        raise _InvalidKey("incomplete")
    private_key = _load_private(private_bytes)
    public_key = _load_public(public_bytes)
    if public_key.public_numbers() != private_key.public_key().public_numbers():
        raise _InvalidKey("mismatch")
    return _fingerprint(public_bytes.decode("ascii"))


def _create_backup_locked(reason: str) -> BackupInfo | None:
    """Copy the current key material into a new verified backup. Caller holds the lock.

    Returns None when there is nothing to back up. Raises BackupError (and
    leaves no partial backup) if the copy cannot be written and verified.
    """
    try:
        sources = {
            "private.pem": _read_optional(PRIVATE_KEY_PATH),
            "public.pem": _read_optional(PUBLIC_KEY_PATH),
        }
    except OSError as exc:
        logger.error("Key backup failed (%s): the key was not changed", type(exc).__name__)
        raise BackupError("backup_failed") from None
    if all(data is None for data in sources.values()):
        return None
    current = _inspect()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    label = current.fingerprint if current.state == STATE_OK else current.state.upper()
    tmp: Path | None = None
    try:
        root = _ensure_backups_dir()
        backup_id = f"{stamp}-{label}"
        suffix = 1
        while (root / backup_id).exists():
            suffix += 1
            backup_id = f"{stamp}-{label}-{suffix}"
        info = BackupInfo(
            id=backup_id,
            fingerprint=current.fingerprint if current.state == STATE_OK else None,
            state=current.state,
            key_created_at=current.created_at,
            backed_up_at=_now(),
            reason=reason,
            valid=current.state == STATE_OK,
        )
        tmp = root / f".tmp-{backup_id}"
        tmp.mkdir(mode=DIR_MODE)
        for name, data in sources.items():
            if data is not None:
                _write_durable(tmp / name, data, BACKUP_FILE_MODE)
        record = {
            "version": METADATA_VERSION,
            "id": info.id,
            "fingerprint": info.fingerprint,
            "state": info.state,
            "key_created_at": info.key_created_at,
            "backed_up_at": info.backed_up_at,
            "reason": info.reason,
        }
        _write_durable(tmp / BACKUP_INFO_FILENAME, json.dumps(record, indent=2).encode(), 0o600)
        _fsync_dir(tmp)
        # Read back and compare before trusting the copy.
        for name, data in sources.items():
            if data is not None and (tmp / name).read_bytes() != data:
                raise OSError(f"backup verification failed for {name}")
        os.rename(tmp, root / backup_id)
        tmp = None
        _fsync_dir(root)
    except (OSError, ValueError) as exc:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
        logger.error("Key backup failed (%s): the key was not changed", type(exc).__name__)
        raise BackupError("backup_failed") from None
    logger.info("Key backup %s created (%s)", info.id, reason)
    _prune_backups_locked(keep=info.id)
    return info


def _backup_ids() -> list[str]:
    root = _backups_dir()
    if not root.is_dir():
        return []
    ids = [p.name for p in root.iterdir() if p.is_dir() and _BACKUP_ID_RE.match(p.name)]
    return sorted(ids, reverse=True)  # newest first (ids start with a UTC timestamp)


def _prune_backups_locked(keep: str) -> None:
    for backup_id in _backup_ids()[MAX_BACKUPS:]:
        if backup_id != keep:
            shutil.rmtree(_backups_dir() / backup_id, ignore_errors=True)
            logger.info("Old key backup %s removed (keeping %d)", backup_id, MAX_BACKUPS)


def _read_backup(backup_id: str) -> tuple[BackupInfo, bytes | None, bytes | None]:
    if not isinstance(backup_id, str) or not _BACKUP_ID_RE.match(backup_id):
        raise KeyStoreError("backup_not_found")
    folder = _backups_dir() / backup_id
    if not folder.is_dir():
        raise KeyStoreError("backup_not_found")
    try:
        record = json.loads((folder / BACKUP_INFO_FILENAME).read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            record = {}
    except (OSError, ValueError):
        record = {}
    private_bytes = _read_optional(folder / "private.pem")
    public_bytes = _read_optional(folder / "public.pem")
    try:
        fingerprint = _validate_pair_bytes(private_bytes, public_bytes)
        valid = True
    except _InvalidKey:
        fingerprint, valid = None, False
    info = BackupInfo(
        id=backup_id,
        fingerprint=fingerprint,
        state=str(record.get("state", "unknown")),
        key_created_at=record.get("key_created_at"),
        backed_up_at=str(record.get("backed_up_at", "")),
        reason=str(record.get("reason", "unknown")),
        valid=valid,
    )
    return info, private_bytes, public_bytes


def list_backups() -> list[BackupInfo]:
    """Backups, newest first, each re-validated (never returns key material)."""
    ensure_data_dir()
    _recover_if_needed()
    with _locked(exclusive=False):
        return [_read_backup(backup_id)[0] for backup_id in _backup_ids()]


def create_backup(reason: str = "manual") -> BackupInfo | None:
    with _locked(exclusive=True):
        _recover_locked()
        _require_standalone_locked()
        return _create_backup_locked(reason)


def restore_backup(backup_id: str, confirm: str) -> tuple[KeyInfo, BackupInfo | None]:
    """Make a verified backup the active pair again (after backing up the current one).

    ``confirm`` must be the fingerprint of the backup being restored.
    """
    with _locked(exclusive=True):
        _recover_locked()
        _require_standalone_locked()
        info, private_bytes, public_bytes = _read_backup(backup_id)
        if not info.valid:
            raise KeyStoreError("backup_invalid")
        if not isinstance(confirm, str) or confirm != info.fingerprint:
            raise KeyStoreError("confirmation_mismatch")
        current = _inspect()
        if current.state == STATE_OK and current.fingerprint == info.fingerprint:
            return current, None
        safety = _create_backup_locked("before_restore")
        created_at = info.key_created_at or _now()
        source = "restored" if info.key_created_at else "restore_time"
        _commit(
            {
                PRIVATE_KEY_PATH: (private_bytes, PRIVATE_MODE),
                PUBLIC_KEY_PATH: (public_bytes, PUBLIC_MODE),
                _meta_path(): (_meta_bytes(info.fingerprint, created_at, source), META_MODE),
            }
        )
        restored = _inspect()
        if restored.state != STATE_OK:  # pragma: no cover - defensive
            raise KeyStoreError(restored.state)
        logger.warning("Key backup %s restored (fingerprint %s)", backup_id, restored.fingerprint)
        return restored, safety


def _cleanup_backup_leftovers_locked() -> None:
    root = _backups_dir()
    if root.is_dir():
        for leftover in root.glob(".tmp-*"):
            shutil.rmtree(leftover, ignore_errors=True)
            logger.warning("Removed an incomplete key backup left by an interruption")
