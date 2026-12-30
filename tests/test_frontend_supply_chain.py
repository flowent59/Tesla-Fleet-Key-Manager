"""The dashboard must never load third-party code (issue #1).

Static checks over every file served to the browser, plus the CSP header the
dashboard is delivered with.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest

import main
import security
from conftest import APP_DIR

TEMPLATES = sorted((APP_DIR / "templates").rglob("*.html"))
STATIC_TEXT = sorted(
    p for p in (APP_DIR / "static").rglob("*") if p.suffix in {".js", ".css", ".html"}
)
# Hosts that must never appear in browser-facing files, whatever the context.
BANNED_HOSTS = ("myninja.ai", "daytona")
# Plain navigation links (<a href>) are allowed to these hosts only.
ALLOWED_LINK_HOSTS = {"github.com", "developer.tesla.com",
                      "www.home-assistant.io", "my.home-assistant.io"}


class _ResourceCollector(HTMLParser):
    """Collect every URL the browser would fetch or execute."""

    def __init__(self) -> None:
        super().__init__()
        self.loads: list[tuple[str, str]] = []
        self.links: list[str] = []
        self.inline_scripts: list[str] = []
        self._in_exec_script = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        for attr in ("src", "href", "data", "srcset", "poster", "action", "formaction"):
            if tag != "a" and a.get(attr):
                self.loads.append((tag, a[attr]))
        if tag == "script" and not a.get("src"):
            self._in_exec_script = a.get("type", "text/javascript") in {
                "text/javascript",
                "module",
                "application/javascript",
            }
        for name in a:
            if name.startswith("on"):
                self.inline_scripts.append(f"{tag}[{name}]")

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_exec_script = False

    def handle_data(self, data):
        if self._in_exec_script and data.strip():
            self.inline_scripts.append(data.strip()[:40])


def _is_external(url: str) -> bool:
    return bool(re.match(r"^(?:[a-z][a-z0-9+.-]*:)?//", url.strip(), re.I))


def _parse(path) -> _ResourceCollector:
    collector = _ResourceCollector()
    collector.feed(path.read_text(encoding="utf-8"))
    return collector


@pytest.mark.parametrize("path", TEMPLATES + STATIC_TEXT, ids=lambda p: p.name)
def test_no_banned_host(path):
    content = path.read_text(encoding="utf-8").lower()
    for host in BANNED_HOSTS:
        assert host not in content, f"{host} referenced in {path}"


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_templates_load_only_local_resources(path):
    collector = _parse(path)
    external = [(tag, url) for tag, url in collector.loads if _is_external(url)]
    assert not external


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_templates_have_no_executable_inline_script(path):
    assert not _parse(path).inline_scripts


@pytest.mark.parametrize("path", TEMPLATES, ids=lambda p: p.name)
def test_external_links_are_allowlisted(path):
    for url in _parse(path).links:
        if _is_external(url):
            host = re.sub(r"^[a-z]+://", "", url, flags=re.I).split("/")[0]
            assert host in ALLOWED_LINK_HOSTS, url


@pytest.mark.parametrize("path", [p for p in STATIC_TEXT if p.suffix == ".css"], ids=str)
def test_css_has_no_remote_import(path):
    content = path.read_text(encoding="utf-8")
    assert "@import" not in content
    assert not re.search(r"url\(\s*['\"]?(?:[a-z]+:)?//", content, re.I)


@pytest.mark.parametrize("path", [p for p in STATIC_TEXT if p.suffix == ".js"], ids=str)
def test_js_does_not_inject_remote_code(path):
    content = path.read_text(encoding="utf-8")
    assert not re.search(r"\beval\s*\(|new\s+Function\s*\(|importScripts\s*\(", content)
    assert not re.search(r"""(?:import|fetch)\s*\(\s*['"`](?:[a-z]+:)?//""", content, re.I)


def test_dashboard_is_served_with_strict_csp(admin_client):
    resp = admin_client.get("/")
    csp = resp.headers["content-security-policy"]
    directives = {
        part.split()[0]: part.split()[1:] for part in (d.strip() for d in csp.split(";")) if part
    }
    assert directives["script-src"] == ["'self'"]
    assert directives["default-src"] == ["'self'"]
    assert directives["object-src"] == ["'none'"]
    assert csp == security.DASHBOARD_CSP


def test_rendered_dashboard_loads_no_third_party_resource(admin_client):
    collector = _ResourceCollector()
    collector.feed(admin_client.get("/").text)
    assert not [url for _, url in collector.loads if _is_external(url)]
    assert not collector.inline_scripts


def test_initial_state_is_valid_json(admin_client, monkeypatch):
    import json

    monkeypatch.setattr(main, "PUBLIC_DOMAIN", 'ha.example.com"</script><script>alert(1)')
    html = admin_client.get("/").text
    match = re.search(
        r'<script type="application/json" id="tfk-initial">(.*?)</script>', html, re.S
    )
    assert match, "initial state block missing"
    state = json.loads(match.group(1))
    assert state["public_domain"] == 'ha.example.com"</script><script>alert(1)'
    assert state["well_known_path"] == main.WELL_KNOWN_PATH
    assert "<script>alert(1)" not in html
