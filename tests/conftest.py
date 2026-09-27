"""Shared pytest fixtures.

Every test runs against a throw-away key directory: nothing is ever read from
or written to the real ``/config/tesla_fleet`` and no key material is stored in
the repository. No test performs a real network call.
"""
from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

# Safety net: make sure that importing ``keys`` never points at the real
# Home Assistant config directory, even before the fixtures below kick in.
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="tfk-import-")
os.environ.pop("PRIVATE_KEY", None)
os.environ.pop("PUBLIC_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

import keys as keys_module  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
ADDON_DIR = REPO_ROOT / "tesla_fleet_key_manager"
APP_DIR = ADDON_DIR / "app"


@pytest.fixture(autouse=True)
def key_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the key store at an isolated temporary directory."""
    data_dir = tmp_path / "tesla_fleet"
    monkeypatch.setattr(keys_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(keys_module, "PRIVATE_KEY_PATH", data_dir / "private.pem")
    monkeypatch.setattr(keys_module, "PUBLIC_KEY_PATH", data_dir / "public.pem")
    return data_dir


@pytest.fixture
def generated_key(key_dir: Path) -> keys_module.KeyInfo:
    """A freshly generated throw-away key pair."""
    return keys_module.generate_keypair()


@pytest.fixture
def admin_client() -> Iterator[TestClient]:
    import main

    with TestClient(main.app) as client:
        yield client


@pytest.fixture
def public_client() -> Iterator[TestClient]:
    import public_server

    with TestClient(public_server.app) as client:
        yield client
