"""Shared pytest fixtures.

Every test runs against a throw-away key directory: nothing is ever read from
or written to the real key folder (``/config/keys``) and no key material is stored in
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
os.environ["HOME_ASSISTANT_KEY_PATH"] = str(Path(os.environ["DATA_DIR"]).parent / "tesla_fleet.key")

from fastapi.testclient import TestClient  # noqa: E402

import keys as keys_module  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
ADDON_DIR = REPO_ROOT / "tesla_fleet_key_manager"
APP_DIR = ADDON_DIR / "app"


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Let the browser fixture save failure-only screenshots and traces."""
    outcome = yield
    report = outcome.get_result()
    setattr(item, "rep_" + report.when, report)


@pytest.fixture(autouse=True)
def key_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the key store at an isolated temporary directory."""
    data_dir = tmp_path / "tesla_fleet"
    monkeypatch.setattr(keys_module, "DATA_DIR", data_dir)
    monkeypatch.setattr(keys_module, "PRIVATE_KEY_PATH", data_dir / "private.pem")
    monkeypatch.setattr(keys_module, "PUBLIC_KEY_PATH", data_dir / "public.pem")
    monkeypatch.setattr(keys_module, "HOME_ASSISTANT_KEY_PATH", tmp_path / "tesla_fleet.key")
    return data_dir


@pytest.fixture(autouse=True)
def no_real_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """The public-URL check must never hit real DNS or Internet in tests."""
    import domain_check

    async def _forbidden(host, port):
        raise AssertionError(f"unexpected real DNS lookup for {host!r}")

    monkeypatch.setattr(domain_check, "_resolve", _forbidden)
    monkeypatch.setattr(domain_check, "_query_dns_server", _forbidden)
    monkeypatch.setattr(domain_check, "_transport", _NoNetworkTransport())


class _NoNetworkTransport:
    async def handle_async_request(self, request):
        raise AssertionError(f"unexpected real HTTP request to {request.url}")

    async def aclose(self):
        pass


@pytest.fixture
def generated_key(key_dir: Path) -> keys_module.KeyInfo:
    """A freshly generated throw-away key pair."""
    return keys_module.generate_keypair()


SUPERVISOR_IP = "172.30.32.2"


def as_peer(app, host: str):
    """Wrap an ASGI app so that requests appear to come from ``host``."""

    async def wrapped(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "client": (host, 40000)}
        await app(scope, receive, send)

    return wrapped


@pytest.fixture
def admin_client() -> Iterator[TestClient]:
    """Dashboard client reached the legitimate way: through Supervisor Ingress."""
    import main

    with TestClient(as_peer(main.app, SUPERVISOR_IP)) as client:
        yield client


@pytest.fixture
def admin_client_from():
    """Factory: dashboard client whose TCP peer is an arbitrary address."""
    import main

    clients: list[TestClient] = []

    def _make(host: str) -> TestClient:
        client = TestClient(as_peer(main.app, host))
        clients.append(client)
        return client

    yield _make
    for client in clients:
        client.close()


@pytest.fixture
def public_client() -> Iterator[TestClient]:
    import public_server

    with TestClient(public_server.app) as client:
        yield client
