"""Small JSON files written by the app next to the key folder (never key material)."""
from __future__ import annotations

import json
import os
from pathlib import Path

FILE_MODE = 0o600


def write_json(target: Path, data: object) -> None:
    """Atomic write: temporary file, fsync, rename. Readable by the app only."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    with os.fdopen(fd, "wb") as handle:
        os.fchmod(fd, FILE_MODE)
        handle.write((json.dumps(data, indent=2) + "\n").encode("utf-8"))
        handle.flush()
        os.fsync(fd)
    os.replace(tmp, target)
