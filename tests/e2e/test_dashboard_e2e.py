"""Browser tests of the dashboard: guided setup, saved preferences, keyboard
use and mobile layout (#15), pairing link (#17), dialogs, languages and
axe-core accessibility audit (#19).

Real Chromium against the dashboard and public-key services (uvicorn), through
a simulated Ingress peer and a local HTTPS reverse proxy. Tesla and public DNS
are simulated; no test calls an external service.
"""
from __future__ import annotations

import base64
import importlib
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

playwright_api = (importlib.import_module("playwright.sync_api")
                  if os.environ.get("TFKM_E2E_REQUIRED") == "1"
                  else pytest.importorskip("playwright.sync_api"))

E2E_DIR = Path(__file__).parent
APP_DIR = E2E_DIR.parent.parent / "tesla_fleet_key_manager" / "app"
CHROMIUM = os.environ.get("TFKM_CHROMIUM", "/opt/pw-browsers/chromium")
INGRESS_PREFIX = "/api/hassio_ingress/test-session/"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        kwargs = {"executable_path": CHROMIUM} if Path(CHROMIUM).exists() else {}
        try:
            instance = p.chromium.launch(**kwargs)
        except Exception as exc:  # noqa: BLE001 - any launch failure means "not available"
            message = f"Chromium not available: {exc}"
            if os.environ.get("TFKM_E2E_REQUIRED") == "1":
                pytest.fail(message)
            pytest.skip(message)
        yield instance
        instance.close()


class Dashboard:
    def __init__(self, data_dir: Path, env: dict):
        self.data_dir = data_dir
        self.env = env
        self.proc = None
        self.public_proc = None
        self.proxy_proc = None
        self.url = ""
        self.ingress_url = ""

    def _start_process(self, app: str, port: int, extra: list[str] | None = None):
        return subprocess.Popen(
            [sys.executable, "-m", "uvicorn", app, "--host", "127.0.0.1",
             "--port", str(port), "--log-level", "warning", *(extra or [])],
            cwd=APP_DIR, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    @staticmethod
    def _wait_for(url: str, verify: bool | ssl.SSLContext = True) -> None:
        for _ in range(100):
            try:
                if httpx.get(url, timeout=1, verify=verify, trust_env=False).is_success:
                    return
            except httpx.TransportError:
                time.sleep(0.1)
        pytest.fail(f"test service did not start: {url}")

    def _certificate(self) -> tuple[Path, Path]:
        self.data_dir.parent.mkdir(parents=True, exist_ok=True)
        key_path = self.data_dir.parent / "proxy.key"
        cert_path = self.data_dir.parent / "proxy.pem"
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "e2e.local")])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(UTC) - timedelta(days=1))
            .not_valid_after(datetime.now(UTC) + timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([
                x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256())
        )
        key_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return key_path, cert_path

    def start(self) -> Dashboard:
        ports = set()
        while len(ports) < 3:
            ports.add(_free_port())
        public_port, proxy_port, dashboard_port = sorted(ports)
        key_path, cert_path = self._certificate()
        self.env.update({
            "TFKM_E2E_PUBLIC_PORT": str(public_port),
            "TFKM_E2E_PROXY_PORT": str(proxy_port),
            "TFKM_E2E_PROXY_CERT": str(cert_path),
        })
        self.public_proc = self._start_process("public_server:app", public_port)
        self._wait_for(f"http://127.0.0.1:{public_port}/health")
        self.proxy_proc = self._start_process("https_proxy:app", proxy_port, [
            "--ssl-keyfile", str(key_path), "--ssl-certfile", str(cert_path)])
        self._wait_for(f"https://127.0.0.1:{proxy_port}/health",
                       ssl.create_default_context(cafile=str(cert_path)))
        self.proc = self._start_process("sim_app:app", dashboard_port)
        self.url = f"http://127.0.0.1:{dashboard_port}/"
        self.ingress_url = self.url.rstrip("/") + INGRESS_PREFIX
        self._wait_for(self.url + "api/health")
        return self

    def stop(self) -> None:
        for name in ("proc", "proxy_proc", "public_proc"):
            proc = getattr(self, name)
            if proc:
                proc.terminate()
                proc.wait(timeout=10)
                setattr(self, name, None)


@pytest.fixture
def dashboard(tmp_path):
    data_dir = tmp_path / "config" / "keys"
    env = {
        **os.environ,
        "DATA_DIR": str(data_dir),
        "PYTHONPATH": os.pathsep.join([str(APP_DIR), str(E2E_DIR)]),
        "LOG_LEVEL": "warning",
        "PUBLIC_DOMAIN": "",
        "LANGUAGE": "auto",
    }
    env.pop("PRIVATE_KEY", None)
    env.pop("PUBLIC_KEY", None)
    instance = Dashboard(data_dir, env)
    yield instance
    instance.stop()


@pytest.fixture
def page(browser, request):
    context = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
    external_requests = []

    def local_only(route):
        url = urlsplit(route.request.url)
        if url.scheme in ("http", "https") and url.hostname != "127.0.0.1":
            external_requests.append(route.request.url)
            route.abort()
        else:
            route.continue_()

    context.route("**/*", local_only)
    page = context.new_page()
    context.tracing.start(screenshots=True, snapshots=True, sources=False)
    page.errors = []
    page.on("pageerror", lambda exc: page.errors.append(str(exc)))
    page.on("console", lambda msg: msg.type == "error" and page.errors.append(msg.text))
    page.add_init_script(
        "document.addEventListener('securitypolicyviolation',"
        " e => console.error('CSP ' + e.violatedDirective))"
    )
    yield page
    failed = bool(getattr(request.node, "rep_call", None) and request.node.rep_call.failed)
    if failed or external_requests:
        artifact_dir = Path("test-results/e2e")
        artifact_dir.mkdir(parents=True, exist_ok=True)
        name = request.node.name.replace("/", "_").replace("[", "_").replace("]", "_")
        page.screenshot(path=str(artifact_dir / f"{name}.png"), full_page=True)
        context.tracing.stop(path=str(artifact_dir / f"{name}.zip"))
    else:
        context.tracing.stop()
    context.close()
    assert external_requests == [], "browser attempted an external request"


def wait_until(page, expression: str, timeout: float = 10) -> None:
    """Poll a JS expression. (Playwright's wait_for_function relies on eval,
    which the dashboard's CSP rightly forbids.)"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if page.evaluate(f"() => Boolean({expression})"):
            return
        time.sleep(0.05)
    pytest.fail(f"timed out waiting for {expression}")


def _states(page) -> dict[str, str]:
    return page.eval_on_selector_all(
        "#steps .tfk-steps__item", "items => Object.fromEntries("
        "items.map(i => [i.dataset.step, i.dataset.state]))")


def _unfold(page):
    """Everything visible at once: most journeys use several folded parts."""
    page.evaluate("document.querySelectorAll('details').forEach("
                  "d => { d.removeAttribute('name'); d.open = true; })")


def _open(page, dashboard, url=""):
    page.goto(url or dashboard.url)
    page.wait_for_load_state("networkidle")
    _unfold(page)


def _private_pem(key) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.TraditionalOpenSSL,
                             serialization.NoEncryption())


def _standalone_files(dashboard, key) -> None:
    dashboard.data_dir.mkdir(parents=True, exist_ok=True)
    (dashboard.data_dir / "private.pem").write_bytes(_private_pem(key))
    (dashboard.data_dir / "public.pem").write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))


def _use_standalone(page):
    page.once("dialog", lambda dialog: dialog.accept())
    page.select_option("#key-source-mode", "standalone")
    wait_until(page, "!document.getElementById('btn-generate').hidden")


def test_ha_managed_journey_works_through_ingress_prefix(dashboard, page, tmp_path):
    ha_path = tmp_path / "tesla_fleet.key"
    dashboard.env["HOME_ASSISTANT_KEY_PATH"] = str(ha_path)
    dashboard.start()
    proxy_url = "https://127.0.0.1:" + dashboard.env["TFKM_E2E_PROXY_PORT"]
    with httpx.Client(verify=ssl.create_default_context(
            cafile=dashboard.env["TFKM_E2E_PROXY_CERT"]), trust_env=False) as client:
        assert client.get(proxy_url + "/api/status").status_code == 404
    _open(page, dashboard, dashboard.ingress_url)
    assert page.is_hidden("#btn-generate")
    assert page.inner_text("#status-key") == "No key yet"

    private_pem = _private_pem(ec.generate_private_key(ec.SECP256R1()))
    ha_path.write_bytes(private_pem)
    wait_until(page, "document.getElementById('status-key')"
                     ".textContent.includes('Home Assistant')", 15)
    first_fingerprint = page.inner_text("#key-fingerprint")
    assert page.is_hidden("#btn-regenerate")
    assert page.is_hidden("#btn-import")
    assert page.is_hidden("#backups-section")
    if private_pem.decode() in page.content():
        pytest.fail("HA private key appeared in the dashboard")
    if private_pem.decode() in page.request.get(dashboard.ingress_url + "api/status").text():
        pytest.fail("HA private key appeared in an API response")

    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    wait_until(page, "document.querySelector('[data-step=domain]').dataset.state === 'done'")
    page.click("#btn-test")
    wait_until(page, "document.querySelector('[data-step=verify]').dataset.state === 'done'")
    assert page.is_hidden("#tile-tesla")
    assert page.get_attribute("#pair-link", "href") == "https://tesla.com/_ak/ok.example.com"
    assert page.is_visible("#pair-ready")
    assert "HTTPS certificate" in page.inner_text("#diag-steps")
    if private_pem in page.screenshot():
        pytest.fail("HA private key appeared in a screenshot")
    trace_path = tmp_path / "ha-test-trace.zip"
    page.context.tracing.stop(path=str(trace_path))
    secret_forms = (private_pem, private_pem.replace(b"\n", b"\\n"),
                    base64.b64encode(private_pem))
    with zipfile.ZipFile(trace_path) as trace:
        for name in trace.namelist():
            content = trace.read(name)
            if any(secret in content for secret in secret_forms):
                pytest.fail("HA private key appeared in a browser trace")
    page.context.tracing.start(screenshots=True, snapshots=True, sources=False)

    ha_path.write_bytes(_private_pem(ec.generate_private_key(ec.SECP256R1())))
    wait_until(page, "document.getElementById('key-fingerprint')"
                     f".textContent !== '{first_fingerprint}'", 15)
    assert page.is_hidden("#diag")
    assert page.is_hidden("#tile-tesla")
    assert _states(page)["verify"] == "todo"
    assert page.errors == []


@pytest.mark.parametrize("same_key", [True, False])
def test_key_source_migration_is_safe_in_browser(dashboard, page, tmp_path, same_key):
    standalone = ec.generate_private_key(ec.SECP256R1())
    ha = standalone if same_key else ec.generate_private_key(ec.SECP256R1())
    _standalone_files(dashboard, standalone)
    original_standalone = (dashboard.data_dir / "private.pem").read_bytes()
    ha_path = tmp_path / "tesla_fleet.key"
    original_ha = _private_pem(ha)
    ha_path.write_bytes(original_ha)
    dashboard.env["HOME_ASSISTANT_KEY_PATH"] = str(ha_path)
    _open(page, dashboard.start())
    if same_key:
        assert "Home Assistant" in page.inner_text("#status-key")
        assert page.is_hidden("#key-source-decision")
    else:
        assert page.is_visible("#key-source-decision")
        assert "conflict" in page.inner_text("#key-source-status").lower()
        assert page.is_hidden("#btn-copy-pem")
        page.once("dialog", lambda dialog: dialog.accept())
        page.select_option("#key-source-mode", "home_assistant")
        wait_until(page, "document.getElementById('status-key')"
                         ".textContent.includes('Home Assistant')")
        dashboard.stop()
        _open(page, dashboard.start())
        assert "Home Assistant" in page.inner_text("#status-key")
        assert (dashboard.data_dir / "private.pem").read_bytes() == original_standalone
        assert ha_path.read_bytes() == original_ha
    assert page.is_hidden("#btn-regenerate")
    assert page.errors == []


def test_standalone_generation_rotation_restore_import_and_repair(dashboard, page, tmp_path):
    _open(page, dashboard.start())
    _use_standalone(page)
    assert page.is_visible("#backups-section")
    page.click("#btn-generate")
    wait_until(page, "document.querySelector('[data-step=key]').dataset.state === 'done'")
    original = page.inner_text("#key-fingerprint")

    page.click("#btn-regenerate")
    page.click("#btn-regen-cancel")
    assert page.inner_text("#key-fingerprint") == original
    page.click("#btn-backup-now")
    wait_until(page, "document.querySelectorAll('#backup-list li').length > 0")

    page.click("#btn-regenerate")
    page.fill("#regen-confirm-input", page.inner_text("#regen-confirm-expected"))
    page.click("#btn-regen-confirm")
    wait_until(page, "document.getElementById('key-fingerprint')"
                     f".textContent !== '{original}'")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#backup-list li button").first.click()
    wait_until(page, "document.getElementById('key-fingerprint')"
                     f".textContent === '{original}'")

    imported = ec.generate_private_key(ec.SECP256R1())
    pem_path = tmp_path / "import-private.pem"
    pem_path.write_bytes(_private_pem(imported))
    page.click("#btn-import")
    page.locator("#import-private").set_input_files(str(pem_path))
    page.fill("#import-confirm-input", page.inner_text("#import-confirm-expected"))
    page.click("#btn-import-confirm")
    wait_until(page, "document.getElementById('key-fingerprint')"
                     f".textContent !== '{original}'")
    imported_fingerprint = page.inner_text("#key-fingerprint")
    (dashboard.data_dir / "public.pem").write_text("damaged test public key", encoding="ascii")
    wait_until(page, "!document.getElementById('btn-repair').hidden", 15)
    page.click("#btn-repair")
    wait_until(page, "document.getElementById('key-fingerprint')"
                     f".textContent === '{imported_fingerprint}'")
    wait_until(page, "document.getElementById('btn-repair').hidden", 15)
    assert page.errors == []


def test_first_install_walks_through_the_steps(dashboard, page):
    _open(page, dashboard.start())
    assert _states(page) == {
        "domain": "todo", "proxy": "todo", "developer": "todo",
        "key": "todo", "verify": "todo", "pair": "todo",
    }
    assert page.is_hidden("#btn-generate")
    assert page.is_hidden("#tile-tesla")

    page.check("#developer-section .tfk-tick input")
    wait_until(page, "document.getElementById('developer-section').dataset.state === 'done'")
    page.uncheck("#developer-section .tfk-tick input")
    wait_until(page, "document.getElementById('developer-section').dataset.state === 'todo'")

    _use_standalone(page)
    page.click("#btn-generate")
    wait_until(page, "document.querySelector('[data-step=key]').dataset.state === 'done'")

    page.fill("#domain-input", "ok.example.com")
    assert "Not saved" in page.inner_text("#domain-state")
    page.click("#btn-save-domain")
    wait_until(page, "document.querySelector('[data-step=domain]').dataset.state === 'done'")

    page.click("#btn-test")
    wait_until(page, "document.querySelector('[data-step=verify]').dataset.state === 'done'")
    assert _states(page)["proxy"] == "done"

    # Changing the domain invalidates the verification (no false "done").
    page.fill("#domain-input", "missing.example.com")
    assert _states(page)["verify"] == "todo"
    assert _states(page)["domain"] == "todo"
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.querySelector('[data-step=verify]').dataset.state === 'problem'")
    assert _states(page)["proxy"] == "problem"
    assert page.errors == []


def test_preferences_survive_reload_and_restart(dashboard, page):
    _open(page, dashboard.start())
    page.fill("#domain-input", "ok.example.com")
    page.press("#domain-input", "Enter")  # keyboard: Enter saves
    wait_until(page, "document.getElementById('domain-state').textContent.includes('Saved')")
    page.click("#lang-switch button[data-lang=fr]")
    wait_until(page, "document.documentElement.lang === 'fr'")
    page.wait_for_timeout(300)  # the language is saved in the background

    dashboard.stop()
    dashboard.start()  # restart of the add-on
    _open(page, dashboard)
    assert page.input_value("#domain-input") == "ok.example.com"
    assert page.get_attribute("html", "lang") == "fr"
    assert "Enregistré" in page.inner_text("#domain-state")
    assert page.get_attribute("#lang-switch button[data-lang=fr]", "aria-pressed") == "true"
    assert page.errors == []


def test_existing_key_installation(dashboard, page):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    dashboard.data_dir.mkdir(parents=True)
    (dashboard.data_dir / "private.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    (dashboard.data_dir / "public.pem").write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    dashboard.env["PUBLIC_DOMAIN"] = "ok.example.com"  # add-on option, not saved in the UI
    _open(page, dashboard.start())
    states = _states(page)
    assert states["key"] == "done"
    assert states["domain"] == "done"
    assert "configuration" in page.inner_text("#domain-state")
    assert page.errors == []


def test_ha_key_appears_while_dashboard_is_open(dashboard, page, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    ha_path = tmp_path / "tesla_fleet.key"
    dashboard.env["HOME_ASSISTANT_KEY_PATH"] = str(ha_path)
    _open(page, dashboard.start())
    assert page.is_hidden("#btn-generate")
    assert page.inner_text("#status-key") == "No key yet"

    key = ec.generate_private_key(ec.SECP256R1())
    ha_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))
    wait_until(
        page, "document.getElementById('status-key').textContent.includes('Home Assistant')", 15
    )
    assert page.is_hidden("#btn-generate")
    assert page.errors == []


def test_ha_registration_status_tracks_publication_and_advanced_check(dashboard, page, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    ha_path = tmp_path / "tesla_fleet.key"
    ha_path.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    dashboard.env["HOME_ASSISTANT_KEY_PATH"] = str(ha_path)
    _open(page, dashboard.start())
    assert page.is_hidden("#tile-tesla")
    assert _states(page)["pair"] == "todo"

    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.querySelector('[data-step=verify]').dataset.state === 'done'")
    assert _states(page)["pair"] == "todo"
    assert page.input_value("#tesla-token") == ""

    page.select_option("#tesla-region", "eu")
    token = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig"
    page.fill("#tesla-token", token)
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('status-tesla')"
                     ".textContent.includes('Confirmed')")
    assert _states(page)["pair"] == "todo"
    assert page.input_value("#tesla-token") == ""
    assert token not in page.evaluate("JSON.stringify(localStorage)")
    assert token not in page.content()

    page.fill("#domain-input", "other.example.com")
    assert page.is_hidden("#tile-tesla")
    assert _states(page)["pair"] == "todo"
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.querySelector('[data-step=verify]').dataset.state === 'done'")
    page.fill("#tesla-token", token)
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('status-tesla').textContent.includes('another key')")
    assert _states(page)["pair"] == "problem"
    ha_path.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    wait_until(page, "document.getElementById('tile-tesla').hidden", 15)
    assert _states(page)["pair"] == "todo"
    assert page.errors == []


@pytest.mark.parametrize(("domain", "message"), [
    ("unauthorized.example.com", "HTTP 401"),
    ("forbidden.example.com", "HTTP 403"),
    ("limited.example.com", "HTTP 429"),
    ("timeout.example.com", "did not answer in time"),
])
def test_ha_registration_error_is_diagnostic_only(dashboard, page, tmp_path, domain, message):
    ha_path = tmp_path / "tesla_fleet.key"
    ha_path.write_bytes(_private_pem(ec.generate_private_key(ec.SECP256R1())))
    dashboard.env["HOME_ASSISTANT_KEY_PATH"] = str(ha_path)
    _open(page, dashboard.start())
    page.fill("#domain-input", domain)
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.querySelector('[data-step=verify]').dataset.state === 'done'")
    page.select_option("#tesla-region", "eu")
    page.fill("#tesla-token", "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig")
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('tesla-result').textContent.length > 0")
    assert message in page.inner_text("#tesla-result")
    assert page.is_hidden("#tile-tesla")
    assert _states(page)["pair"] == "todo"
    assert page.input_value("#tesla-token") == ""
    assert page.errors == []


def test_advanced_source_choice_explains_ownership_and_impact(dashboard, page):
    _open(page, dashboard.start())
    messages = []

    def accept(dialog):
        messages.append(dialog.message)
        dialog.accept()

    page.once("dialog", accept)
    page.select_option("#key-source-mode", "standalone")
    wait_until(page, "!document.getElementById('btn-generate').hidden")
    assert "separate private key" in messages[0]
    assert "Before:" in messages[0]
    assert "After:" in messages[0]
    assert page.is_visible("#backups-section")
    assert page.is_hidden("#developer-section")
    assert page.errors == []


def test_invalid_domain_is_explained(dashboard, page):
    _open(page, dashboard.start())
    page.fill("#domain-input", "homeassistant.local")
    page.click("#btn-save-domain")
    wait_until(page, "document.getElementById('toast').textContent.includes('Local name')")
    assert _states(page)["domain"] == "todo"


def test_keyboard_reaches_the_main_actions(dashboard, page):
    _open(page, dashboard.start())
    focused = []
    for _ in range(60):
        page.keyboard.press("Tab")
        focused.append(page.evaluate("document.activeElement.id || "
                                     "document.activeElement.getAttribute('href') || ''"))
    for target in ("key-source-mode", "domain-input",
                   "btn-save-domain", "btn-test"):
        assert target in focused, target


def test_page_is_folded_and_opens_the_next_step(dashboard, page):
    key = ec.generate_private_key(ec.SECP256R1())
    _standalone_files(dashboard, key)
    dashboard.start()

    def visit():
        page.goto(dashboard.url)
        page.wait_for_load_state("networkidle")
        return page.eval_on_selector_all("details[open]", "all => all.map(d => d.id)")

    assert visit() == ["steps-section", "domain-section"]
    page.click("#dns-section summary")
    page.click("#report-section > summary")  # one at a time
    assert not page.is_visible("#dns-input") and page.is_visible("#btn-report")
    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.getElementById('dot-mon').className.includes('--ok')")
    assert not page.evaluate("document.getElementById('diag').open")

    # What the app cannot check is ticked, and kept.
    assert visit() == ["steps-section", "pair-section"]
    assert page.is_hidden("#proxy-section .tfk-tick")  # already checked by the app
    page.check("#pair-section .tfk-tick input")
    wait_until(page, "document.getElementById('pair-section').dataset.state === 'done'")

    # Published and paired: only the status is shown.
    assert visit() == []
    assert page.inner_text("#status-url") == "ok.example.com"
    assert page.is_hidden("#test-result")

    # A key problem is not left folded.
    (dashboard.data_dir / "public.pem").write_text("damaged", encoding="ascii")
    assert "key-section" in visit()
    assert "damaged" in page.inner_text("#key-problem")
    assert page.errors == []


def test_dns_server_of_the_check(dashboard, page):
    _standalone_files(dashboard, ec.generate_private_key(ec.SECP256R1()))
    _open(page, dashboard.start())
    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    assert page.inner_text("#dns-section-state") == "Automatic"
    page.fill("#dns-input", "dns.example.com")
    page.click("#btn-save-dns")
    wait_until(page, "document.getElementById('toast').textContent.includes('IP address')")
    page.fill("#dns-input", "9.9.9.9")
    page.click("#btn-save-dns")
    wait_until(page, "document.getElementById('dns-section-state').textContent === '9.9.9.9'")
    page.click("#btn-test")
    wait_until(page, "document.getElementById('diag-steps').textContent.includes('DNS 9.9.9.9')")
    _open(page, dashboard)
    assert page.input_value("#dns-input") == "9.9.9.9"
    page.fill("#dns-input", "192.0.2.53")  # no answer: neither a success nor a failure
    page.press("#dns-input", "Enter")
    wait_until(page, "document.getElementById('dns-section-state').textContent === '192.0.2.53'")
    page.click("#btn-test")
    wait_until(page, "document.getElementById('diag-steps').textContent.includes('did not answer')")
    assert _states(page)["verify"] == "unverified"
    assert [e for e in page.errors if "400" not in e] == []  # the refused host name


@pytest.mark.parametrize("width", [360, 768])
def test_mobile_layout_has_no_horizontal_scroll(dashboard, page, width):
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(dashboard.start().url)
    page.wait_for_load_state("networkidle")
    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 0


def test_errors_are_shown_when_the_add_on_is_unreachable(dashboard, page):
    _open(page, dashboard.start())
    _use_standalone(page)
    dashboard.stop()
    page.click("#btn-generate")
    wait_until(page, "document.getElementById('toast').textContent.length > 0")
    assert "retry" in page.inner_text("#toast")
    assert not page.is_disabled("#btn-generate")


def test_vehicle_pairing_link(dashboard, page):
    _open(page, dashboard.start())
    assert page.is_hidden("#pair-ready")
    assert "valid key" in page.inner_text("#pair-blocked")

    _use_standalone(page)
    page.click("#btn-generate")
    wait_until(page, "document.querySelector('[data-step=key]').dataset.state === 'done'")
    assert "domain" in page.inner_text("#pair-blocked")
    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    wait_until(page, "!document.getElementById('pair-ready').hidden")
    assert page.get_attribute("#pair-link", "href") == "https://tesla.com/_ak/ok.example.com"
    assert page.get_attribute("#pair-link", "rel") == "noopener noreferrer"

    page.fill("#pair-vin", "5yj3e1ea7kf000316")
    wait_until(page, "document.getElementById('pair-link').href.includes('vin=')")
    assert page.get_attribute("#pair-link", "href") == \
        "https://tesla.com/_ak/ok.example.com?vin=5YJ3E1EA7KF000316"
    wait_until(page, "document.getElementById('pair-qr').complete && "
                     "document.getElementById('pair-qr').naturalWidth > 0")
    page.fill("#pair-vin", "5YJ3E1EA7KF00031O")
    assert page.is_hidden("#pair-ready")
    assert "VIN" in page.inner_text("#pair-blocked")
    page.fill("#pair-vin", "")

    # Tesla confirms the registration.
    page.select_option("#tesla-region", "eu")
    page.fill("#tesla-token", "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig")
    page.click("#btn-tesla-check")
    wait_until(page, "!document.getElementById('tile-tesla').hidden")
    assert not page.is_hidden("#pair-ready")
    assert page.errors == []


def test_pairing_is_blocked_when_tesla_has_another_key(dashboard, page):
    _open(page, dashboard.start())
    _use_standalone(page)
    page.click("#btn-generate")
    page.fill("#domain-input", "missing.example.com")
    page.click("#btn-save-domain")
    wait_until(page, "!document.getElementById('pair-ready').hidden")
    page.select_option("#tesla-region", "eu")
    page.fill("#tesla-token", "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig")
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('pair-ready').hidden")
    assert "another key" in page.inner_text("#pair-blocked")
    assert _states(page)["pair"] == "problem"


# ---------------------------------------------------------------------------
# Accessibility and languages (#19)
# ---------------------------------------------------------------------------
def _active_id(page) -> str:
    return page.evaluate("document.activeElement && document.activeElement.id")


def test_dialogs_trap_focus_close_on_escape_and_restore_focus(dashboard, page):
    _open(page, dashboard.start())
    _use_standalone(page)
    page.click("#btn-generate")
    wait_until(page, "!document.getElementById('btn-regenerate').hidden")

    page.focus("#btn-regenerate")
    page.keyboard.press("Enter")
    assert page.is_visible("#modal-regen")
    assert _active_id(page) == "regen-confirm-input"
    for _ in range(6):  # Tab cycles inside the dialog
        page.keyboard.press("Tab")
        assert page.evaluate("document.getElementById('modal-regen')"
                             ".contains(document.activeElement)")
    page.keyboard.press("Shift+Tab")
    assert page.evaluate("document.getElementById('modal-regen').contains(document.activeElement)")
    page.keyboard.press("Escape")
    assert page.is_hidden("#modal-regen")
    assert _active_id(page) == "btn-regenerate"

    page.focus("#btn-import")
    page.keyboard.press("Enter")
    assert page.is_visible("#modal-import")
    assert page.evaluate("document.getElementById('modal-import').contains(document.activeElement)")
    page.keyboard.press("Escape")
    assert page.is_hidden("#modal-import")
    assert _active_id(page) == "btn-import"

    assert page.errors == []


def test_language_switch_redraws_dynamic_texts(dashboard, page):
    _open(page, dashboard.start())
    _use_standalone(page)
    page.click("#btn-generate")
    wait_until(page, "document.querySelector('[data-step=key]').dataset.state === 'done'")
    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.getElementById('test-result').textContent.length > 0")
    wait_until(page, "document.querySelectorAll('#diag-steps li').length > 0")
    page.click("#btn-backup-now")
    wait_until(page, "document.querySelectorAll('#backup-list li').length > 0")
    before = {
        "result": page.inner_text("#test-result"),
        "diag": page.inner_text("#diag-steps"),
        "created": page.inner_text("#key-created"),
        "backup": page.inner_text("#backup-list"),
        "status": page.inner_text("#mon-status"),
        "step": page.inner_text("[data-step=key] .tfk-steps__state"),
    }
    assert "T" not in before["created"].replace("PM", "").replace("AM", "")  # not ISO

    page.click("#lang-switch button[data-lang=fr]")
    wait_until(page, "document.documentElement.lang === 'fr'")
    after = {
        "result": page.inner_text("#test-result"),
        "diag": page.inner_text("#diag-steps"),
        "created": page.inner_text("#key-created"),
        "backup": page.inner_text("#backup-list"),
        "status": page.inner_text("#mon-status"),
        "step": page.inner_text("[data-step=key] .tfk-steps__state"),
    }
    for name in before:
        assert after[name] != before[name], name
    assert after["step"] == "Fait"
    assert page.get_attribute("#pair-qr", "alt").startswith("QR code du")
    assert page.get_attribute("#lang-switch", "aria-label") == "Langue du tableau de bord"
    # Screen readers get the diagnostic status in words, not only as an icon.
    assert page.locator("#diag-steps .tfk-sr-only").first.inner_text().strip() in (
        "Réussi :", "Avertissement :", "Échec :", "Non vérifié :")
    assert page.errors == []


def _axe_violations(page) -> list:
    axe = (importlib.import_module("axe_playwright_python")
           if os.environ.get("TFKM_E2E_REQUIRED") == "1"
           else pytest.importorskip("axe_playwright_python"))
    page.evaluate((Path(axe.__file__).parent / "axe.min.js").read_text(encoding="utf-8"))
    return page.evaluate(
        "async () => (await axe.run(document, {resultTypes: ['violations']}))"
        ".violations.map(v => v.id + ': ' + v.nodes.map(n => n.target.join(' ')).join(', '))")


def test_monitoring_card_follows_the_publication(dashboard, page):
    key = ec.generate_private_key(ec.SECP256R1())
    _standalone_files(dashboard, key)
    _open(page, dashboard.start())
    assert "Save your public domain" in page.inner_text("#mon-status")
    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.getElementById('dot-mon').className.includes('--ok')")
    assert "Served correctly since" in page.inner_text("#mon-status")
    # The same result fills the diagnostic and the guided setup.
    assert _states(page)["verify"] == "done"

    # Known again after a restart, without any new test.
    dashboard.stop()
    _open(page, dashboard.start())
    wait_until(page, "document.getElementById('dot-mon').className.includes('--ok')")
    assert _states(page)["verify"] == "done"
    assert "First successful check" in page.inner_text("#mon-events")

    # The proxy goes down: one failure asks for a confirmation, with its cause.
    dashboard.proxy_proc.terminate()
    dashboard.proxy_proc.wait(timeout=10)
    page.click("#btn-test")
    wait_until(page, "document.getElementById('dot-mon').className.includes('--warn')")
    assert "second check" in page.inner_text("#mon-status")
    assert page.is_visible("#mon-problem")
    page.click("#lang-switch button[data-lang=fr]")
    wait_until(page, "document.getElementById('mon-status')"
                     ".textContent.includes('second contrôle')")
    assert "Premier contrôle réussi" in page.inner_text("#mon-events")
    assert page.errors == []


def test_result_is_shown_when_the_key_appears_during_the_check(dashboard, page):
    """The page learns about the key while the check runs: the result was dropped silently."""
    _open(page, dashboard.start())
    _use_standalone(page)
    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    wait_until(page, "document.querySelector('[data-step=domain]').dataset.state === 'done'")
    held = []
    page.route("**/api/key/generate", held.append)
    page.click("#btn-generate")
    wait_for = time.monotonic() + 5
    while not held and time.monotonic() < wait_for:
        page.wait_for_timeout(50)
    key = held[0].fetch()  # created on the server, not known by the page yet

    def answer_generate_first(route):
        response = route.fetch()
        held[0].fulfill(response=key)
        page.wait_for_timeout(500)
        route.fulfill(response=response)

    page.route("**/api/diagnostic", answer_generate_first)
    page.click("#btn-test")
    wait_until(page, "document.querySelector('[data-step=verify]').dataset.state === 'done'")
    assert page.errors == []


def test_split_dns_without_loopback_is_not_shown_as_a_failure(dashboard, page):
    """The domain leads to the proxy on the LAN, and the router has no NAT loopback."""
    _open(page, dashboard.start())
    _use_standalone(page)
    page.click("#btn-generate")
    page.fill("#domain-input", "split.example.com")
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.querySelector('[data-step=verify]').dataset.state === 'unverified'")
    assert _states(page)["proxy"] == "unverified"
    assert "not a failure" in page.inner_text("#test-result")
    steps = page.inner_text("#diag-steps")
    assert "93.184.215.14 (public DNS)" in steps and "NAT loopback" in steps
    wait_until(page, "document.getElementById('mon-status').textContent.includes('from outside')")
    assert page.errors == []


def test_setup_help_uses_the_saved_values(dashboard, page):
    _standalone_files(dashboard, ec.generate_private_key(ec.SECP256R1()))
    _open(page, dashboard.start())
    nginx = "#tab-nginx .tfk-code"
    original = page.inner_text(nginx)
    assert "192.168.1.10:8099" in original
    page.fill("#proxy-host", "10.0.0.5; evil")
    assert page.inner_text(nginx) == original
    page.fill("#proxy-host", "10.0.0.5")
    assert "proxy_pass http://10.0.0.5:8099;" in page.inner_text(nginx)
    page.fill("#domain-input", "open.example.com")
    page.click("#btn-save-domain")
    wait_until(page, "document.querySelector('#tab-caddy .tfk-code')"
                     ".textContent.includes('open.example.com {')")
    page.click(".tfk-tab[data-tab=traefik]")
    traefik = page.inner_text("#tab-traefik .tfk-code")
    assert "Host(`open.example.com`)" in traefik and "http://10.0.0.5:8099" in traefik
    for text in ("192.168.1.10", "tesla-key.example.com", "# Replace"):
        assert text not in page.inner_text("#proxy-section .tfk-tab-panel.active")

    # This proxy also answers on /health: a warning, the key is still published.
    page.click("#btn-test")
    wait_until(page, "document.querySelectorAll('#diag-steps li.is-warn').length === 1")
    assert "whole port 8099" in page.inner_text("#diag-steps")
    assert _states(page)["verify"] == "done"

    # The help for Home Assistant's errors knows the result.
    page.evaluate("document.getElementById('ha-registration-help').parentElement.hidden = false")
    page.select_option("#ha-error-select", "public_key_mismatch")
    assert "found your key" in page.inner_text("#ha-error-live")
    page.select_option("#ha-error-select", "invalid_domain")
    assert page.inner_text("#ha-error-live") == ""

    page.click("#btn-report")
    wait_until(page, "!document.getElementById('report').hidden")
    text = page.inner_text("#report-text")
    assert "exposure_whole_port" in text and "open.example.com" not in text
    page.click("#lang-switch button[data-lang=fr]")
    wait_until(page, "document.getElementById('proxy-state').textContent.includes('Prêt')")
    assert "10.0.0.5" in page.inner_text("#tab-traefik .tfk-code")
    assert page.errors == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_axe_audit_has_no_violations(dashboard, page, scheme):
    page.emulate_media(color_scheme=scheme)
    page.goto(dashboard.start().url)
    page.wait_for_load_state("networkidle")
    assert _axe_violations(page) == []  # first install, folded
    _unfold(page)
    assert _axe_violations(page) == []

    _use_standalone(page)
    page.click("#btn-generate")
    page.fill("#domain-input", "missing.example.com")
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.querySelectorAll('#diag-steps li').length > 0")
    page.fill("#pair-vin", "BAD")
    page.click("#btn-report")
    wait_until(page, "!document.getElementById('report').hidden")
    assert _axe_violations(page) == []  # results, warnings and errors shown

    for button in ("#btn-regenerate", "#btn-import"):
        page.click(button)
        assert _axe_violations(page) == [], button
        page.keyboard.press("Escape")
