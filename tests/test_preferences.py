"""Saved dashboard preferences and guided setup (#15)."""
from __future__ import annotations

import json
import re
import stat

import pytest

import i18n
import keys
import main
import preferences
from conftest import APP_DIR

STEPS = ("domain", "proxy", "developer", "key", "verify", "pair")
TEMPLATE = (APP_DIR / "templates" / "dashboard.html").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def test_defaults_without_file(key_dir):
    assert preferences.load() == preferences.Preferences()
    assert preferences.path() == key_dir.parent / "preferences.json"


def test_domain_is_normalised_and_saved(key_dir):
    prefs = preferences.update(domain="  https://HA.Example.com/ ")
    assert prefs.domain == "ha.example.com"
    assert preferences.load().domain == "ha.example.com"
    path = preferences.path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {
        "domain": "ha.example.com", "language": "", "dns_server": "",
        "steps": {}}
    assert not list(path.parent.glob(".preferences.json.tmp"))


@pytest.mark.parametrize(("domain", "reason"), [
    ("http://ha.example.com", "invalid_domain"),
    ("ha.example.com:8123", "invalid_domain"),
    ("192.168.1.10", "invalid_domain"),
    ("homeassistant.local", "forbidden_address"),
    ("localhost", "forbidden_address"),
])
def test_invalid_domain_is_refused_and_nothing_changes(key_dir, domain, reason):
    preferences.update(domain="ha.example.com")
    with pytest.raises(preferences.PreferenceError) as exc:
        preferences.update(domain=domain)
    assert exc.value.reason == reason
    assert preferences.load().domain == "ha.example.com"


def test_fields_are_independent_and_resettable(key_dir):
    preferences.update(domain="ha.example.com")
    preferences.update(language="fr")
    assert preferences.load() == preferences.Preferences("ha.example.com", "fr")
    preferences.update(domain="")
    assert preferences.load() == preferences.Preferences("", "fr")
    preferences.update(language="auto")
    assert preferences.load() == preferences.Preferences("", "")


def test_unknown_language_is_refused(key_dir):
    with pytest.raises(preferences.PreferenceError) as exc:
        preferences.update(language="de")
    assert exc.value.reason == "invalid_language"


def test_dns_server_is_saved_and_checked(admin_client):
    for value, saved in ((" 9.9.9.9 ", "9.9.9.9"), ("192.168.1.1", "192.168.1.1"),
                         ("2620:FE::FE", "2620:fe::fe"), ("", "")):
        resp = admin_client.put("/api/preferences", json={"dns_server": value})
        assert resp.json()["dns_server"] == preferences.load().dns_server == saved
    admin_client.put("/api/preferences", json={"dns_server": "1.1.1.1"})
    for value in ("dns.example.com", "1.1.1.1:53", "127.0.0.1", "0.0.0.0", "224.0.0.1",
                  "169.254.1.1", "::1", "fe80::1%eth0"):
        resp = admin_client.put("/api/preferences", json={"dns_server": value})
        assert (resp.status_code, resp.json()["reason"]) == (400, "invalid_dns_server"), value
    assert preferences.load().dns_server == "1.1.1.1"
    preferences.path().write_text('{"domain": "ha.example.com", "dns_server": ["x"]}')
    assert preferences.load() == preferences.Preferences("ha.example.com")


def test_ticked_steps_follow_the_domain_and_the_key(admin_client, generated_key):
    def done():
        return set(admin_client.get("/api/status").json()["steps_done"])

    def tick(step, value=True):
        return admin_client.put(f"/api/steps/{step}", json={"done": value})

    tick("developer")  # before any domain is known
    preferences.update(domain="ha.example.com")
    assert done() == {"developer"}
    for step in ("proxy", "verify", "pair"):
        assert step in tick(step).json()["steps_done"]
    assert tick("proxy", False).json()["steps_done"] == ["developer", "verify", "pair"]
    tick("proxy")
    preferences.update(language="fr")  # other preferences keep them
    assert done() == {"developer", "proxy", "verify", "pair"}
    keys.rotate_keypair(keys.confirmation_token(keys.read_key_info()))
    assert done() == {"developer", "proxy"}
    preferences.update(domain="other.example.com")
    assert done() == {"developer"}
    for step in ("key", "domain", "nope"):
        assert tick(step).json() == {"ok": False, "reason": "invalid_step"}
    preferences.path().write_text(
        '{"steps": {"pair": 1, "nope": {}, "proxy": {"domain": "", "fingerprint": 2}}}')
    assert preferences.load() == preferences.Preferences()


@pytest.mark.parametrize("content", [
    "not json", "[]", '{"domain": 12, "language": ["fr"]}',
    '{"domain": "http://10.0.0.1", "language": "xx"}',
])
def test_damaged_file_is_ignored(key_dir, content, caplog):
    path = preferences.path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    assert preferences.load() == preferences.Preferences()


def test_options_file_is_never_written(key_dir, tmp_path, monkeypatch):
    preferences.update(domain="ha.example.com", language="fr")
    assert [p.name for p in key_dir.parent.iterdir() if p.is_file()] == ["preferences.json"]


# ---------------------------------------------------------------------------
# API and precedence
# ---------------------------------------------------------------------------
def test_api_round_trip(admin_client, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "option.example.com")
    data = admin_client.get("/api/preferences").json()
    assert data["domain"] == "" and data["effective_domain"] == "option.example.com"
    resp = admin_client.put("/api/preferences", json={"domain": "saved.example.com"})
    data = resp.json()
    assert (data["domain"], data["effective_domain"]) == ("saved.example.com", "saved.example.com")
    assert data["public_url"].startswith("https://saved.example.com/.well-known/")
    assert admin_client.get("/api/status").json()["domain"] == "saved.example.com"
    # Clearing the saved domain falls back to the option.
    data = admin_client.put("/api/preferences", json={"domain": ""}).json()
    assert data["effective_domain"] == "option.example.com"


def test_api_invalid_values(admin_client):
    resp = admin_client.put("/api/preferences", json={"domain": "http://10.0.0.1"})
    assert (resp.status_code, resp.json()["reason"]) == (400, "invalid_domain")
    resp = admin_client.put("/api/preferences", json={"language": "xx"})
    assert (resp.status_code, resp.json()["reason"]) == (400, "invalid_language")
    assert admin_client.put("/api/preferences", json={"domain": "a" * 1000}).status_code == 422


def test_api_is_ingress_only(admin_client_from):
    client = admin_client_from("192.168.1.50")
    assert client.get("/api/preferences").status_code == 403
    assert client.put("/api/preferences", json={"domain": "x.example.com"}).status_code == 403
    assert preferences.load().domain == ""


def test_dashboard_shows_the_saved_domain(admin_client, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "option.example.com")
    assert 'value="option.example.com"' in admin_client.get("/").text
    preferences.update(domain="saved.example.com")
    html = admin_client.get("/").text
    assert 'value="saved.example.com"' in html
    initial = json.loads(re.search(
        r'<script type="application/json" id="tfk-initial">(.*?)</script>', html, re.S
    ).group(1))
    assert initial["saved_domain"] == "saved.example.com"
    assert initial["public_domain"] == "saved.example.com"


@pytest.mark.parametrize(("saved", "option", "header", "expected"), [
    ("", "auto", "fr-FR,fr;q=0.9", "fr"),
    ("", "auto", "en-US", "en"),
    ("", "fr", "en-US", "fr"),  # option wins over the browser
    ("en", "fr", "fr-FR", "en"),  # the dashboard choice wins over both
    ("fr", "auto", "en-US", "fr"),
])
def test_language_precedence(admin_client, monkeypatch, saved, option, header, expected):
    monkeypatch.setattr(main, "LANGUAGE", option)
    if saved:
        preferences.update(language=saved)
    html = admin_client.get("/", headers={"Accept-Language": header}).text
    assert f'<html lang="{expected}">' in html


@pytest.mark.parametrize(("endpoint", "body"), [
    ("/api/diagnostic", {}),
    ("/api/tesla/registration", {"region": "eu", "token": "a.b.c"}),
])
def test_actions_default_to_the_saved_domain(admin_client, generated_key, monkeypatch,
                                             endpoint, body):
    seen = []

    async def fake_diag(domain, *args):
        seen.append(domain)
        return {"steps": []}

    async def fake_reg(domain, *args):
        seen.append(domain)
        raise main.tesla_registration.RegistrationCheckBusy

    monkeypatch.setattr(main.diagnostic, "run", fake_diag)
    monkeypatch.setattr(main.tesla_registration, "check_registration", fake_reg)
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "option.example.com")
    preferences.update(domain="saved.example.com")
    admin_client.post(endpoint, json=body)
    assert seen == ["saved.example.com"]


# ---------------------------------------------------------------------------
# Guided setup markup
# ---------------------------------------------------------------------------
def test_guided_setup_lists_the_steps_in_order():
    assert re.findall(r'data-step="(\w+)"', TEMPLATE) == list(STEPS)


def test_guided_setup_is_translated():
    for lang in i18n.SUPPORTED_LANGS:
        translations = i18n.load_language(lang)
        for step in STEPS:
            assert f"step_{step}_title" in translations
        for state in ("done", "todo", "problem", "unverified"):
            assert f"step_state_{state}" in translations
        for key in ("section_steps", "btn_save", "domain_saved", "error_generic",
                    "domain_state_saved", "domain_state_unsaved", "domain_state_option",
                    "domain_state_empty", "domain_err_invalid_domain",
                    "domain_err_forbidden_address"):
            assert key in translations, (lang, key)
