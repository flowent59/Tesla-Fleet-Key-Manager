"""Browser tests of the dashboard: guided setup, saved preferences, keyboard
use and mobile layout (#15), pairing link (#17), dialogs, languages and
axe-core accessibility audit (#19).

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


def _use_standalone(page):
    page.once("dialog", lambda dialog: dialog.accept())
    page.select_option("#key-source-mode", "standalone")
    wait_until(page, "!document.getElementById('btn-generate').hidden")


def test_first_install_walks_through_the_steps(dashboard, page):
    _open(page, dashboard.start())
    assert _states(page) == {
        "domain": "todo", "developer": "manual", "integration": "manual",
        "key": "todo", "proxy": "manual", "verify": "todo",
        "register": "manual", "pair": "manual", "command": "manual",
    }
    assert page.is_hidden("#btn-generate")
    assert "not verified" in page.inner_text("#summary-tesla")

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
    assert page.is_visible("#ha-key-guidance")
    assert page.inner_text("#summary-source") == "None"

    key = ec.generate_private_key(ec.SECP256R1())
    ha_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))
    wait_until(
        page, "document.getElementById('summary-source').textContent.includes('Home Assistant')", 15
    )
    assert page.is_hidden("#ha-key-guidance")
    assert page.is_hidden("#btn-generate")
    assert page.inner_text("#summary-private").startswith("Managed by Home Assistant")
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
    assert "not verified" in page.inner_text("#status-tesla")
    assert page.is_hidden("#tesla-token")
    assert _states(page)["register"] == "manual"

    page.fill("#domain-input", "ok.example.com")
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.getElementById('status-tesla')"
                     ".textContent.includes('Publication ready')")
    assert _states(page)["register"] == "manual"
    assert page.input_value("#tesla-token") == ""

    page.click("#tesla-advanced summary")
    page.select_option("#tesla-region", "eu")
    token = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig"
    page.fill("#tesla-token", token)
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('status-tesla')"
                     ".textContent.includes('Advanced check confirmed')")
    assert _states(page)["register"] == "done"
    assert page.input_value("#tesla-token") == ""
    assert token not in page.evaluate("JSON.stringify(localStorage)")
    assert token not in page.content()

    page.fill("#domain-input", "other.example.com")
    assert "not verified" in page.inner_text("#status-tesla")
    assert _states(page)["register"] == "manual"
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.getElementById('status-tesla')"
                     ".textContent.includes('Publication ready')")
    page.fill("#tesla-token", token)
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('status-tesla').textContent.includes('another key')")
    assert _states(page)["register"] == "problem"
    ha_path.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    wait_until(page, "document.getElementById('status-tesla')"
                     ".textContent.includes('Publication ready')", 15)
    assert _states(page)["register"] == "manual"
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
    for _ in range(40):
        page.keyboard.press("Tab")
        focused.append(page.evaluate("document.activeElement.id || "
                                     "document.activeElement.getAttribute('href') || ''"))
    for target in ("#key-section", "key-source-mode", "domain-input",
                   "btn-save-domain", "btn-test"):
        assert target in focused, target


def test_step_links_scroll_to_their_section(dashboard, page):
    _open(page, dashboard.start())
    page.click("[data-step=register] .tfk-steps__title")
    page.wait_for_timeout(200)
    assert page.evaluate("location.hash") == "#ha-finish-section"
    box = page.locator("#ha-finish-section").bounding_box()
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
    _use_standalone(page)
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
    page.click("#tesla-advanced summary")
    page.select_option("#tesla-region", "eu")
    page.fill("#tesla-token", "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig")
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('pair-prereq-registration')"
                     ".dataset.state === 'done'")
    assert not page.is_hidden("#pair-ready")
    assert page.errors == []


def test_pairing_is_blocked_when_tesla_has_another_key(dashboard, page):
    _open(page, dashboard.start())
    _use_standalone(page)
    page.click("#btn-generate")
    page.fill("#domain-input", "missing.example.com")
    page.click("#btn-save-domain")
    wait_until(page, "!document.getElementById('pair-ready').hidden")
    page.click("#tesla-advanced summary")
    page.select_option("#tesla-region", "eu")
    page.fill("#tesla-token", "eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.sig")
    page.click("#btn-tesla-check")
    wait_until(page, "document.getElementById('pair-ready').hidden")
    assert "another key" in page.inner_text("#pair-blocked")
    assert _states(page)["register"] == "problem"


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

    page.focus("#btn-qr-large")
    page.keyboard.press("Enter")
    assert page.is_visible("#modal-qr")
    assert page.get_attribute("#modal-qr", "role") == "dialog"
    page.keyboard.press("Escape")
    assert _active_id(page) == "btn-qr-large"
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
        "status": page.inner_text("#status-url"),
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
        "status": page.inner_text("#status-url"),
        "step": page.inner_text("[data-step=key] .tfk-steps__state"),
    }
    for name in before:
        assert after[name] != before[name], name
    assert after["step"] == "Fait"
    assert page.get_attribute("#qr-image", "alt").startswith("QR code de l")
    assert page.get_attribute("#lang-switch", "aria-label") == "Langue du tableau de bord"
    # Screen readers get the diagnostic status in words, not only as an icon.
    assert page.locator("#diag-steps .tfk-sr-only").first.inner_text().strip() in (
        "Réussi :", "Avertissement :", "Échec :", "Non vérifié :")
    assert page.errors == []


def _axe_violations(page) -> list:
    axe = pytest.importorskip("axe_playwright_python")
    page.evaluate((Path(axe.__file__).parent / "axe.min.js").read_text(encoding="utf-8"))
    return page.evaluate(
        "async () => (await axe.run(document, {resultTypes: ['violations']}))"
        ".violations.map(v => v.id + ': ' + v.nodes.map(n => n.target.join(' ')).join(', '))")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_axe_audit_has_no_violations(dashboard, browser, scheme):
    pytest.importorskip("axe_playwright_python")
    context = browser.new_context(color_scheme=scheme, locale="fr-FR")
    page = context.new_page()
    page.goto(dashboard.start().url)
    page.wait_for_load_state("networkidle")
    assert _axe_violations(page) == []  # first install

    _use_standalone(page)
    page.click("#btn-generate")
    page.fill("#domain-input", "missing.example.com")
    page.click("#btn-save-domain")
    page.click("#btn-test")
    wait_until(page, "document.querySelectorAll('#diag-steps li').length > 0")
    page.fill("#pair-vin", "BAD")
    assert _axe_violations(page) == []  # results, warnings and errors shown

    for button in ("#btn-regenerate", "#btn-import", "#btn-qr-large"):
        page.click(button)
        assert _axe_violations(page) == [], button
        page.keyboard.press("Escape")
    context.close()
