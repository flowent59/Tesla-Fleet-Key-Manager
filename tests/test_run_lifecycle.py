"""run.sh supervises both servers: start, readiness, stop and failures (#12).

The real ``run.sh`` and ``healthcheck.sh`` run here with the real uvicorn
servers, on free localhost ports and throw-away folders (``TFKM_*`` variables).
The same behaviour is checked in the built image by ``tests/image/smoke.sh``.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

import constants
import keys as keys_module
from conftest import ADDON_DIR, APP_DIR

RUN_SH = ADDON_DIR / "rootfs" / "run.sh"
HEALTHCHECK_SH = ADDON_DIR / "rootfs" / "healthcheck.sh"


def _bash_supports_wait_n_with_ids() -> bool:
    bash = shutil.which("bash")
    if not bash:
        return False
    out = subprocess.run([bash, "-c", "echo ${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"],
                         capture_output=True, text=True, check=False).stdout.strip()
    major, minor = (int(x) for x in out.split("."))
    return (major, minor) >= (5, 1)


pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or not _bash_supports_wait_n_with_ids()
    or not shutil.which("curl")
    or not shutil.which("jq"),
    reason="needs Linux, bash >= 5.1, curl and jq (as in the add-on image)",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


class AddOn:
    """One run.sh process, like the container CMD."""

    def __init__(self, tmp: Path, data_dir: Path, options: dict | None = None, **env: str):
        self.public_port = _free_port()
        self.ui_port = _free_port()
        config = tmp / "options.json"
        # English log unless a test says otherwise (the default is French).
        config.write_text(json.dumps({"log_level": "info", "language": "en", **(options or {})}),
                          encoding="utf-8")
        self.log_path = tmp / f"run-{self.public_port}.log"
        self.env = {
            **os.environ,
            # python3 of the test interpreter (same dependencies as the image)
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
            "TFKM_CONFIG_PATH": str(config),
            "TFKM_DATA_DIR": str(data_dir),
            "TFKM_LEGACY_DATA_DIR": str(tmp / "legacy"),
            "TFKM_APP_DIR": str(APP_DIR),
            "TFKM_PUBLIC_PORT": str(self.public_port),
            "TFKM_UI_PORT": str(self.ui_port),
            "TFKM_HEALTHCHECK": str(HEALTHCHECK_SH),
            "TFKM_READY_TIMEOUT": "30",
            "TFKM_LOG_DETAILS": "1",
            **env,
        }
        for name in ("DATA_DIR", "PRIVATE_KEY", "PUBLIC_KEY", "LEGACY_DATA_DIR"):
            self.env.pop(name, None)
        self.proc: subprocess.Popen | None = None

    def start(self) -> AddOn:
        self._log = self.log_path.open("wb")
        self.proc = subprocess.Popen(
            ["bash", str(RUN_SH)], env=self.env, stdout=self._log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        return self

    @property
    def log(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def wait_for(self, pattern: str, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if re.search(pattern, self.log):
                return
            if self.proc.poll() is not None:
                code = self.proc.returncode
                pytest.fail(f"run.sh exited ({code}) before {pattern!r}:\n{self.log}")
            time.sleep(0.05)
        pytest.fail(f"{pattern!r} not seen in time:\n{self.log}")

    def wait_ready(self) -> AddOn:
        self.wait_for(r"\[info\] Ready:")
        return self

    def server_pids(self) -> tuple[int, int]:
        public = int(re.search(r"Public server PID: (\d+)", self.log).group(1))
        ui = int(re.search(r"Dashboard  PID   : (\d+)", self.log).group(1))
        return public, ui

    def signal(self, sig: int) -> None:
        self.proc.send_signal(sig)

    def wait_exit(self, timeout: float = 20) -> int:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pytest.fail(f"run.sh still running after {timeout}s:\n{self.log}")

    def cleanup(self) -> None:
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        if hasattr(self, "_log"):
            self._log.close()

    def get(self, port: int, path: str) -> httpx.Response:
        return httpx.get(f"http://127.0.0.1:{port}{path}", timeout=5)


@pytest.fixture
def addon(tmp_path: Path, key_dir: Path):
    created: list[AddOn] = []

    def _make(options: dict | None = None, **env: str) -> AddOn:
        instance = AddOn(tmp_path, key_dir, options, **env)
        created.append(instance)
        return instance

    yield _make
    for instance in created:
        instance.cleanup()


def _assert_no_leftover(pids) -> None:
    for pid in pids:
        assert _gone(pid), f"process {pid} is still running (or a zombie)"


# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------
def test_start_serves_both_ports_without_a_key(addon, key_dir):
    a = addon().start().wait_ready()
    assert a.get(a.public_port, "/health").text == "ok"
    # No key yet: the public endpoint says so, the add-on is still healthy.
    assert a.get(a.public_port, constants.WELL_KNOWN_PATH).status_code == 404
    assert a.get(a.ui_port, "/api/health").text == "ok"
    # Loopback may only read the health route; the dashboard stays Ingress-only.
    assert a.get(a.ui_port, "/api/status").status_code == 403
    assert a.get(a.ui_port, "/").status_code == 403
    assert (key_dir.stat().st_mode & 0o777) == 0o700
    # The periodic health check itself leaves no "rejected" line in the logs.
    rejected = a.log.count("Rejected dashboard request")
    health = subprocess.run([str(HEALTHCHECK_SH)], env=a.env, capture_output=True, text=True)
    assert health.returncode == 0, health.stdout
    time.sleep(0.2)
    assert a.log.count("Rejected dashboard request") == rejected
    assert "Traceback" not in a.log


def test_supervisor_token_is_not_given_to_the_public_server(addon):
    a = addon(SUPERVISOR_TOKEN="test-token", HASSIO_TOKEN="test-token").start().wait_ready()
    public, dashboard = (Path(f"/proc/{pid}/environ").read_bytes() for pid in a.server_pids())
    assert b"test-token" not in public
    assert b"SUPERVISOR_TOKEN=test-token" in dashboard
    assert "test-token" not in a.log


def test_environment_kept_by_s6_overlay_is_used(addon, tmp_path):
    """In the image, run.sh starts without the container environment (s6-overlay v3)."""
    folder = tmp_path / "container_environment"
    folder.mkdir()
    (folder / "SUPERVISOR_TOKEN").write_text("s6-token")
    (folder / "TFKM_MAX_RESTARTS").write_text("0")
    (folder / "PATH").write_text("/nowhere")  # already set: kept
    (folder / "not-a-name").write_text("x")
    a = addon(TFKM_CONTAINER_ENV=str(folder))
    a.env.pop("SUPERVISOR_TOKEN", None)
    a.start().wait_ready()
    public, dashboard = (Path(f"/proc/{pid}/environ").read_bytes() for pid in a.server_pids())
    assert b"SUPERVISOR_TOKEN=s6-token" in dashboard
    assert b"s6-token" not in public
    assert "Supervisor API  : available" in a.log and "s6-token" not in a.log
    os.kill(a.server_pids()[0], signal.SIGKILL)
    assert a.wait_exit() != 0
    assert "restarted" not in a.log


@pytest.mark.parametrize(("options", "hours"), [({"log_level": "info"}, 6),
                                                ({"monitoring_interval": 0}, 0)])
def test_monitoring_interval_reaches_the_dashboard(addon, options, hours):
    a = addon(options).start().wait_ready()
    assert f"every {hours} h" in a.log
    assert ("Automatic monitoring is off" in a.log) == (hours == 0)
    a.signal(signal.SIGTERM)
    assert a.wait_exit() == 0


@pytest.mark.parametrize("level", ["trace", "notice", "fatal", "warning"])
def test_every_log_level_option_starts(addon, level):
    a = addon({"log_level": level}).start().wait_ready()
    a.signal(signal.SIGTERM)
    assert a.wait_exit() == 0


def test_restart_serves_the_same_key(addon, key_dir):
    info = keys_module.generate_keypair()
    expected = keys_module.read_public_pem_bytes()
    for _ in range(2):
        a = addon().start().wait_ready()
        resp = a.get(a.public_port, constants.WELL_KNOWN_PATH)
        assert resp.status_code == 200
        assert resp.content == expected
        a.signal(signal.SIGTERM)
        assert a.wait_exit() == 0
    assert keys_module.read_key_info().fingerprint == info.fingerprint
    assert "BEGIN PRIVATE KEY" not in a.log


# ---------------------------------------------------------------------------
# Requested stop
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGQUIT, signal.SIGHUP])
def test_stop_signal_stops_both_servers_and_exits_0(addon, sig):
    a = addon().start().wait_ready()
    pids = a.server_pids()
    started = time.monotonic()
    a.signal(sig)
    assert a.wait_exit() == 0, a.log
    assert time.monotonic() - started < 8
    _assert_no_leftover(pids)
    assert f"Stop requested (SIG{sig.name[3:]})" in a.log
    assert "Traceback" not in a.log


def test_unrelated_signals_do_not_stop_the_addon(addon):
    a = addon().start().wait_ready()
    a.signal(signal.SIGUSR1)
    a.signal(signal.SIGWINCH)
    time.sleep(1)
    assert a.proc.poll() is None
    assert a.get(a.public_port, "/health").text == "ok"
    a.signal(signal.SIGTERM)
    assert a.wait_exit() == 0


def test_stop_during_startup_exits_0(addon):
    a = addon().start()
    a.wait_for(r"Starting\.\.\.")
    a.signal(signal.SIGTERM)
    assert a.wait_exit() == 0, a.log
    if "Public server PID" in a.log:
        _assert_no_leftover(a.server_pids())


def test_server_ignoring_sigterm_is_killed_after_the_grace_period(addon, tmp_path):
    """A stuck server must not keep the add-on from stopping."""
    a = addon(TFKM_STOP_GRACE="1").start().wait_ready()
    public, ui = a.server_pids()
    os.kill(public, signal.SIGSTOP)  # a stopped process cannot handle SIGTERM
    try:
        a.signal(signal.SIGTERM)
        assert a.wait_exit() == 0, a.log
    finally:
        if not _gone(public):
            os.kill(public, signal.SIGKILL)
    _assert_no_leftover((public, ui))
    assert "did not stop within 1s" in a.log


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("victim", "label"), [(0, "public server"), (1, "dashboard")])
def test_repeated_crashes_stop_the_addon_with_an_error(addon, victim, label):
    a = addon(TFKM_MAX_RESTARTS="0").start().wait_ready()
    pids = a.server_pids()
    os.kill(pids[victim], signal.SIGKILL)
    code = a.wait_exit()
    assert code != 0
    _assert_no_leftover(pids)
    assert f"The {label} (port" in a.log
    assert "exited unexpectedly" in a.log


@pytest.mark.parametrize(("victim", "label"), [(0, "public server"), (1, "dashboard")])
def test_crashed_server_is_restarted_while_the_other_keeps_running(addon, generated_key,
                                                                   victim, label):
    a = addon(TFKM_MAX_RESTARTS="1").start().wait_ready()
    pids = a.server_pids()
    os.kill(pids[victim], signal.SIGKILL)
    a.wait_for(rf"The {label} \(port \d+\) exited unexpectedly \(code=137\); restarted")
    new = int(re.search(r"restarted, PID: (\d+)", a.log).group(1))
    assert not _gone(pids[1 - victim])  # untouched
    deadline = time.monotonic() + 30
    while subprocess.run([str(HEALTHCHECK_SH)], env=a.env, capture_output=True).returncode:
        assert time.monotonic() < deadline, a.log
        time.sleep(0.2)
    assert a.get(a.public_port, constants.WELL_KNOWN_PATH).status_code == 200
    # One more than allowed within the window: the failure is made visible.
    os.kill(new, signal.SIGKILL)
    assert a.wait_exit() != 0
    _assert_no_leftover((*pids, new))
    assert "stopping the add-on" in a.log


def test_restarts_are_forgotten_after_the_window(addon):
    a = addon(TFKM_MAX_RESTARTS="1", TFKM_RESTART_WINDOW="1").start().wait_ready()
    pid = a.server_pids()[0]
    for count in (1, 2):
        time.sleep(1.2)
        os.kill(pid, signal.SIGKILL)
        a.wait_for(rf"(?s)(restarted, PID.*){{{count}}}")
        pid = int(re.findall(r"restarted, PID: (\d+)", a.log)[-1])
    a.signal(signal.SIGTERM)
    assert a.wait_exit() == 0, a.log
    _assert_no_leftover((pid,))


def test_restarted_public_server_does_not_get_the_supervisor_token(addon):
    a = addon(SUPERVISOR_TOKEN="test-token").start().wait_ready()
    os.kill(a.server_pids()[0], signal.SIGKILL)
    a.wait_for("restarted, PID")
    pid = int(re.search(r"restarted, PID: (\d+)", a.log).group(1))
    a.wait_for(r"(?s)restarted, PID.*Application startup complete")
    assert b"test-token" not in Path(f"/proc/{pid}/environ").read_bytes()


def test_clean_exit_of_one_server_is_still_a_failure(addon):
    """A server shutting down gracefully without a stop request is not a clean stop."""
    a = addon(TFKM_MAX_RESTARTS="0").start().wait_ready()
    pids = a.server_pids()
    os.kill(pids[0], signal.SIGTERM)
    assert a.wait_exit() != 0
    _assert_no_leftover(pids)
    assert "The public server (port" in a.log


def test_dashboard_that_cannot_start_stops_the_addon(addon):
    a = addon()
    with socket.socket() as busy:
        busy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        busy.bind(("0.0.0.0", a.ui_port))
        busy.listen()
        a.start()
        code = a.wait_exit()
    assert code != 0
    _assert_no_leftover(a.server_pids())
    assert "The dashboard (port" in a.log


def test_servers_that_never_answer_stop_the_addon(addon, tmp_path):
    never = tmp_path / "never-healthy.sh"
    never.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    never.chmod(0o755)
    a = addon(TFKM_HEALTHCHECK=str(never), TFKM_READY_TIMEOUT="2").start()
    assert a.wait_exit() == 1
    _assert_no_leftover(a.server_pids())
    assert "did not answer within 2s" in a.log


def test_unusable_data_folder_prevents_start(addon, tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("", encoding="utf-8")
    a = addon(TFKM_DATA_DIR=str(blocker / "keys")).start()
    assert a.wait_exit() != 0
    assert "Public server PID" not in a.log


def test_failed_migration_prevents_start(addon, tmp_path):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "private.pem").write_bytes(b"legacy")
    # The new key store cannot be written: its "folder" is a file.
    a = addon()
    data = Path(a.env["TFKM_DATA_DIR"])
    data.mkdir(parents=True, exist_ok=True)
    (data / "private.pem.new").mkdir()
    a.start()
    assert a.wait_exit() == 1
    assert "Key migration failed" in a.log
    assert "Public server PID" not in a.log


# ---------------------------------------------------------------------------
# healthcheck.sh
# ---------------------------------------------------------------------------
def test_healthcheck_fails_when_a_server_is_down(tmp_path):
    env = {**os.environ, "TFKM_PUBLIC_PORT": str(_free_port()), "TFKM_UI_PORT": str(_free_port())}
    result = subprocess.run([str(HEALTHCHECK_SH)], env=env, capture_output=True, text=True,
                            timeout=20)
    assert result.returncode == 1
    assert "public server not healthy" in result.stdout


def test_healthcheck_fails_when_only_the_dashboard_is_down(addon):
    a = addon().start().wait_ready()
    _, ui = a.server_pids()
    os.kill(ui, signal.SIGSTOP)  # hung dashboard
    try:
        result = subprocess.run([str(HEALTHCHECK_SH)], env=a.env, capture_output=True, text=True,
                                timeout=20)
        assert result.returncode == 1
        assert "dashboard not healthy" in result.stdout
    finally:
        os.kill(ui, signal.SIGCONT)
