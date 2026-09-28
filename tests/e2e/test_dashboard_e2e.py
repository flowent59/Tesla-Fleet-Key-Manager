"""Browser tests of the dashboard (#15): guided setup, saved preferences,
keyboard use and mobile layout.

Real Chromium against the real FastAPI app (uvicorn), through a simulated
Ingress peer; DNS/HTTPS answers are simulated (``sim_app.py``), nothing
reaches the network or Tesla. Skipped when Playwright or Chromium is not
installed (the CI job that installs them is the object of #20).
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from conftest import APP_DIR

playwright_api = pytest.importorskip("playwright.sync_api")

E2E_DIR = Path(__file__).parent
CHROMIUM = os.environ.get("TFKM_CHROMIUM", "/opt/pw-browsers/chromium")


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
            pytest.skip(f"Chromium not available: {type(exc).__name__}")
        yield instance
        instance.close()


class Dashboard:
    def __init__(self, data_dir: Path, env: dict):
        self.data_dir = data_dir
        self.env = env
        self.proc = None
        self.url = ""

    def start(self) -> Dashboard:
        port = _free_port()
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "sim_app:app", "--port", str(port),
             "--log-level", "warning"],
            cwd=APP_DIR, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.url = f"http://127.0.0.1:{port}/"
        for _ in range(100):
            try:
                httpx.get(self.url + "api/health", timeout=1)
                return self
            except httpx.TransportError:
                time.sleep(0.1)
        pytest.fail("dashboard did not start")

    def stop(self) -> None:
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)
            self.proc = None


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
def page(browser):
    context = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
    page = context.new_page()
    page.errors = []
    page.on("pageerror", lambda exc: page.errors.append(str(exc)))
    page.on("console", lambda msg: msg.type == "error" and page.errors.append(msg.text))
    page.add_init_script(
        "document.addEventListener('securitypolicyviolation',"
        " e => console.error('CSP ' + e.violatedDirective))"
    )
    yield page
    context.close()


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


def _open(page, dashboard):
    page.goto(dashboard.url)
    page.wait_for_load_state("networkidle")


def test_first_install_walks_through_the_steps(dashboard, page):
    _open(page, dashboard.start())
    assert _states(page) == {"key": "todo", "domain": "todo", "proxy": "manual",
                             "verify": "todo", "register": "unverified", "pair": "manual"}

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


def test_invalid_domain_is_explained(dashboard, page):
    _open(page, dashboard.start())
    page.fill("#domain-input", "homeassistant.local")
    page.click("#btn-save-domain")
    wait_until(page, "document.getElementById('toast').textContent.includes('Local name')")
    assert _states(page)["domain"] == "todo"


def test_keyboard_reaches_the_main_actions(dashboard, page):
    _open(page, dashboard.start())
    focused = []
    for _ in range(40):
        page.keyboard.press("Tab")
        focused.append(page.evaluate("document.activeElement.id || "
                                     "document.activeElement.getAttribute('href') || ''"))
    for target in ("#key-section", "btn-generate", "btn-import", "domain-input",
                   "btn-save-domain", "btn-test"):
        assert target in focused, target


def test_step_links_scroll_to_their_section(dashboard, page):
    _open(page, dashboard.start())
    page.click("[data-step=register] .tfk-steps__title")
    page.wait_for_timeout(200)
    assert page.evaluate("location.hash") == "#tesla-section"
    box = page.locator("#tesla-section").bounding_box()
    assert box and box["y"] < 300


@pytest.mark.parametrize("width", [360, 768])
def test_mobile_layout_has_no_horizontal_scroll(dashboard, browser, width):
    context = browser.new_context(viewport={"width": width, "height": 800}, locale="fr-FR")
    page = context.new_page()
    page.goto(dashboard.start().url)
    page.wait_for_load_state("networkidle")
    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 0
    context.close()


def test_errors_are_shown_when_the_add_on_is_unreachable(dashboard, page):
    _open(page, dashboard.start())
    dashboard.stop()
    page.click("#btn-generate")
    wait_until(page, "document.getElementById('toast').textContent.length > 0")
    assert "retry" in page.inner_text("#toast")
    assert not page.is_disabled("#btn-generate")


def test_vehicle_pairing_link(dashboard, page):
    _open(page, dashboard.start())
    assert page.is_hidden("#pair-ready")
    assert "key first" in page.inner_text("#pair-blocked")

    page.click("#btn-generate")
    wait_until(page, "document.querySelector('[data-step=key]').dataset.state === 'done'")
    assert "domain" in page.inner_text("#pair-blocked")
    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    wait_until(page, "!document.getElementById('pair-ready').hidden")
    assert page.get_attribute("#pair-link", "href") == "https://tesla.com/_ak/ok.example.com"
    assert page.get_attribute("#pair-link", "rel") == "noopener noreferrer"
    assert "Not verified" in page.inner_text("#pair-prereq-registration")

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

    # Tesla confirms the registration: the prerequisite is shown as met.
    page.select_option("#tesla-region", "eu")
    page.fill("#tesla-token", "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig")
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('pair-prereq-registration')"
                     ".dataset.state === 'done'")
    assert not page.is_hidden("#pair-ready")
    assert page.errors == []


def test_pairing_is_blocked_when_tesla_has_another_key(dashboard, page):
    _open(page, dashboard.start())
    page.click("#btn-generate")
    page.fill("#domain-input", "missing.example.com")
    page.click("#btn-save-domain")
    wait_until(page, "!document.getElementById('pair-ready').hidden")
    page.select_option("#tesla-region", "eu")
    page.fill("#tesla-token", "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig")
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('pair-ready').hidden")
    assert "another key" in page.inner_text("#pair-blocked")
    assert _states(page)["register"] == "problem"
