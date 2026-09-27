"""Integration: start the real uvicorn processes (as run.sh does) on localhost."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

import constants
import keys as keys_module
from conftest import APP_DIR

# Security-relevant uvicorn flags run.sh passes to the dashboard server.
RUN_SH_DASHBOARD_FLAGS = ("--no-proxy-headers",)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def serve(key_dir: Path) -> Iterator:
    procs: list[subprocess.Popen] = []

    def _start(module: str, *extra_args: str) -> str:
        port = _free_port()
        env = {**os.environ, "DATA_DIR": str(key_dir), "LOG_LEVEL": "warning"}
        env.pop("PRIVATE_KEY", None)
        env.pop("PUBLIC_KEY", None)
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", f"{module}:app",
             "--host", "127.0.0.1", "--port", str(port), "--no-access-log",
             *extra_args],
            cwd=APP_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        procs.append(proc)
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"{module} exited: {proc.stdout.read().decode()}")
            try:
                httpx.get(base + "/", timeout=0.5)
                return base
            except httpx.TransportError:
                time.sleep(0.1)
        pytest.fail(f"{module} did not start")

    yield _start
    for proc in procs:
        proc.terminate()
        proc.wait(timeout=10)


def test_real_public_server_serves_official_path(serve, key_dir):
    keys_module.generate_keypair()
    base = serve("public_server")

    resp = httpx.get(base + constants.WELL_KNOWN_PATH, follow_redirects=False)
    assert resp.status_code == 200
    assert resp.content == (key_dir / "public.pem").read_bytes()

    for legacy in constants.LEGACY_WELL_KNOWN_PATHS:
        assert httpx.get(base + legacy).status_code == 404


def test_real_dashboard_rejects_direct_access(serve, key_dir):
    """uvicorn main:app with run.sh flags: a non-Ingress peer gets 403 everywhere,
    even when it claims to be the Supervisor through X-Forwarded-For."""
    base = serve("main", *RUN_SH_DASHBOARD_FLAGS)
    for method, path in (
        ("GET", "/"),
        ("GET", "/api/status"),
        ("POST", "/api/key/generate"),
        ("POST", "/api/key/regenerate"),
        ("GET", constants.WELL_KNOWN_PATH),
    ):
        resp = httpx.request(method, base + path, headers={"X-Forwarded-For": "172.30.32.2"})
        assert resp.status_code == 403, (method, path)
    assert not (key_dir / "private.pem").exists()
