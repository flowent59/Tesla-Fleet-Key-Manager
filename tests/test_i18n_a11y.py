"""Internationalisation and accessibility of the dashboard (#19).

Static checks on the rendered page, the translation files and the script;
the behaviour in a real browser (dialogs, language switch, axe-core audit)
is covered by ``tests/e2e/test_dashboard_e2e.py``.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest

import i18n
import main
from conftest import APP_DIR

TEMPLATE = (APP_DIR / "templates" / "dashboard.html").read_text(encoding="utf-8")
APP_JS = (APP_DIR / "static" / "js" / "app.js").read_text(encoding="utf-8")
CSS = (APP_DIR / "static" / "css" / "style.css").read_text(encoding="utf-8")

# Visible texts that are the same in every language on purpose.
LANGUAGE_NEUTRAL = {
    "EN", "FR", "—", "·", "✓", "Tesla", "Home Assistant", "Nginx Proxy Manager", "NGINX",
    "Caddy", "Traefik", "Cloudflare Tunnel", "Cloudflare", "HACS", "GitHub", "VIN", "PEM",
    "SHA-256", "prime256v1", "public.pem", "private.pem", "RESET", "OAuth",
    "Tesla Fleet Key Manager", "Nginx / NPMPlus",
    "Reverse proxy", "Documentation", "Publication", "Source",  # same word in French
    "OAuth Grant Types", "Authorization Code + Machine-to-Machine", "Allowed Origin URL",
    "Allowed Redirect URI", "https://my.home-assistant.io/redirect/oauth", "Scopes",
    "Vehicle Information, Vehicle Location, Vehicle Commands", "developer.tesla.com",
    "Google", "Quad9", "tesla-key.example.com",
}


class _VisibleText(HTMLParser):
    """Text nodes and the attributes read by assistive technologies."""

    ATTRS = ("alt", "aria-label", "placeholder", "title")

    def __init__(self):
        super().__init__()
        self.skip = 0
        self.texts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "pre", "code"):
            self.skip += 1
        for name, value in attrs:
            if name in self.ATTRS and value and value.strip():
                self.texts.append(" ".join(value.split()))

    def handle_endtag(self, tag):
        if tag in ("script", "style", "pre", "code"):
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.texts.append(" ".join(data.split()))


def _render(client, monkeypatch, lang: str) -> str:
    monkeypatch.setattr(main, "LANGUAGE", lang)
    return client.get("/").text


def _visible(html: str) -> list[str]:
    parser = _VisibleText()
    parser.feed(html)
    return parser.texts


# ---------------------------------------------------------------------------
# Language resolution
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("header", "expected"), [
    ("de-CH, fr;q=0.8, en;q=0.9, *;q=0.1", ["de", "en", "fr"]),
    ("en;q=0.1, fr;q=0.9", ["fr", "en"]),
    ("fr;q=0, en", ["en"]),  # q=0 means "not acceptable"
    ("FR-be", ["fr"]),
    ("en-US,en;q=0.9", ["en"]),
    ("*", []),
    ("", []),
    (None, []),
    ("fr;q=abc, en;q=2, <script>, de;q=0.5", ["de"]),
])
def test_parse_accept_language(header, expected):
    assert i18n.parse_accept_language(header) == expected


def test_accept_language_is_bounded():
    header = ",".join(["de"] * 100 + ["fr"])
    assert i18n.parse_accept_language(header) == ["de"]


@pytest.mark.parametrize(("header", "expected"), [
    ("en;q=0.1, fr;q=0.9", "fr"),  # weights, not the order
    ("de-DE, fr;q=0.5", "fr"),  # first supported language
    ("de-DE, it", "en"),
    ("fr;q=0, en;q=0.1", "en"),
])
def test_resolve_language_uses_weights(header, expected):
    assert i18n.resolve_language("auto", header) == expected


def test_missing_translation_falls_back_to_default_language(monkeypatch):
    real = i18n._read.__wrapped__

    def partial(code):
        data = real(code)
        if code == "fr":
            data = {k: v for k, v in data.items() if k != "section_key"}
        return data

    monkeypatch.setattr(i18n, "_read", partial)
    fr = i18n.load_language("fr")
    assert fr["section_key"] == i18n.load_language("en")["section_key"]
    assert fr["section_status"] == real("fr")["section_status"]


# ---------------------------------------------------------------------------
# No text left in the other language
# ---------------------------------------------------------------------------
def test_page_has_no_hardcoded_visible_text(admin_client, monkeypatch):
    """Every visible text differs between English and French, except names."""
    en = _visible(_render(admin_client, monkeypatch, "en"))
    fr = _visible(_render(admin_client, monkeypatch, "fr"))
    assert len(en) > 100  # the parser really sees the page
    same = {text for text in set(en) & set(fr)
            if re.search(r"[A-Za-zÀ-ÿ]{2}", text) and text not in LANGUAGE_NEUTRAL
            and not re.fullmatch(r"Tesla Fleet Key Manager · v[\w.+-]+ ·", text)}  # footer
    assert not same


def test_script_builds_no_literal_text():
    """Texts set by the script come from the translations (t()/fmt()), never a literal."""
    literal = re.findall(
        r'\.(?:textContent|innerText|alt|placeholder)\s*=\s*"([^"]*[A-Za-z][^"]*)"', APP_JS)
    assert literal == []
    assert "innerHTML" not in APP_JS


@pytest.mark.parametrize("lang", i18n.SUPPORTED_LANGS)
def test_translated_attributes_exist(lang):
    translations = i18n.load_language(lang)
    for attr in ("data-i18n", "data-i18n-alt", "data-i18n-aria-label", "data-i18n-placeholder"):
        for key in re.findall(attr + r'="([a-z_]+)"', TEMPLATE):
            assert key in translations, (lang, attr, key)
    for status in ("ok", "warn", "fail", "skipped"):
        assert f"diag_status_{status}" in translations


def test_dates_follow_the_page_language():
    assert "Intl.DateTimeFormat(currentLang" in APP_JS
    assert 'replace("+00:00", " UTC")' not in APP_JS


# ---------------------------------------------------------------------------
# Accessibility markup
# ---------------------------------------------------------------------------
def test_html_lang_matches_the_language(admin_client, monkeypatch):
    assert '<html lang="fr">' in _render(admin_client, monkeypatch, "fr")
    assert '<html lang="en">' in _render(admin_client, monkeypatch, "en")


def test_dialogs_are_announced_as_modal_dialogs():
    dialogs = re.findall(r'<div class="tfk-modal"([^>]*)>', TEMPLATE)
    assert len(dialogs) == 2
    for attrs in dialogs:
        assert 'role="dialog"' in attrs and 'aria-modal="true"' in attrs
        assert " hidden" in attrs  # closed dialogs are out of the reading order
        title = re.search(r'aria-labelledby="([\w-]+)"', attrs).group(1)
        assert f'id="{title}"' in TEMPLATE


def test_status_messages_are_live_regions():
    for element_id in ("toast", "test-result", "tesla-result", "key-problem", "pair-blocked",
                       "domain-state"):
        tag = re.search(rf'<[^>]*id="{element_id}"[^>]*>', TEMPLATE).group(0)
        assert 'role="status"' in tag or 'aria-live="polite"' in tag, element_id


def test_images_have_translated_alternatives():
    """Informative images have a translated alt; the decorative logo an empty one."""
    for tag in re.findall(r"<img[^>]*>", TEMPLATE):
        if 'class="tfk-header__logo"' in tag:
            assert 'alt=""' in tag
        else:
            assert re.search(r'alt="[^"]+"', tag) and "data-i18n-alt=" in tag, tag


def test_decorative_emojis_are_hidden_from_screen_readers():
    for heading in re.findall(r"<h2[^>]*>(.*?)</h2>", TEMPLATE, re.S):
        emoji = re.search(r"[\U0001F300-\U0001FAFFℹ☀-➿]", heading)
        if emoji:
            assert f'<span aria-hidden="true">{emoji.group(0)}' in heading, heading


def test_every_landmark_content_is_inside_main(admin_client):
    html = admin_client.get("/").text
    body = html.split("<main", 1)[1]
    assert 'id="toast"' in body.split("</main>", 1)[0]


def test_focus_is_visible():
    assert re.search(r":focus-visible\s*{[^}]*outline:\s*[1-9]", CSS)


def _luminance(hex_color: str) -> float:
    rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--tfk-[\w-]+):\s*(#[0-9A-Fa-f]{6})", block))


def test_text_colours_meet_wcag_aa():
    """Coloured texts reach 4.5:1 on the cards, in light and dark themes."""
    light = _tokens(CSS.split(":root", 1)[1].split("}", 1)[0])
    dark_block = CSS.split("@media (prefers-color-scheme: dark)", 1)[1].split("}", 1)[0]
    dark = {**light, **_tokens(dark_block)}
    for theme in (light, dark):
        for name in ("--tfk-success-text", "--tfk-warning-text", "--tfk-error-text",
                     "--tfk-red-text", "--tfk-gray-500"):
            assert _contrast(theme[name], theme["--tfk-card"]) >= 4.5, (name, theme[name])
