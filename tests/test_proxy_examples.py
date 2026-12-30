"""Reverse-proxy examples: minimal, correct and identical everywhere (#5).

The behaviour of each example is verified against the real proxies by
tests/proxy/smoke.py (CI job "Reverse-proxy smoke tests").
"""
from __future__ import annotations

import html
import re

import pytest
import yaml

import constants
import main
from conftest import ADDON_DIR, REPO_ROOT

EXAMPLES = main.PROXY_EXAMPLES
DOCS = {
    "CONFIGURATION.md": (REPO_ROOT / "CONFIGURATION.md").read_text(encoding="utf-8"),
    "DOCS.md": (ADDON_DIR / "DOCS.md").read_text(encoding="utf-8"),
    "reference.md": (REPO_ROOT / "docs" / "reference.md").read_text(encoding="utf-8"),
}
UPSTREAM = "192.168.1.10:8099"


def test_all_proxies_have_an_example():
    assert set(EXAMPLES) == {"nginx", "caddy", "traefik", "cloudflared"}


@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_example_targets_the_public_port_only(name):
    text = EXAMPLES[name]
    assert UPSTREAM in text
    assert "8100" not in text
    assert "homeassistant:" not in text
    for legacy in constants.LEGACY_WELL_KNOWN_PATHS:
        assert legacy not in text


def test_nginx_uses_exact_match_without_rewrite():
    text = EXAMPLES["nginx"]
    assert f"location = {constants.WELL_KNOWN_PATH} {{" in text
    # proxy_pass without URI part: the original path is forwarded unchanged
    assert re.search(r"proxy_pass http://192\.168\.1\.10:8099;", text)
    assert "location / { return 404; }" in text
    assert "auth_basic off;" in text


def test_caddy_keeps_the_prefix():
    text = EXAMPLES["caddy"]
    assert f"handle {constants.WELL_KNOWN_PATH} {{" in text
    assert not re.search(r"^\s*handle_path\b", text, re.M)
    assert "uri strip_prefix" not in text
    assert "*" not in text
    assert "respond 404" in text
    assert "reverse_proxy 192.168.1.10:8123" not in text


def test_traefik_matches_the_exact_path():
    config = yaml.safe_load(EXAMPLES["traefik"])
    router = config["http"]["routers"]["tesla-fleet-key"]
    assert f"Path(`{constants.WELL_KNOWN_PATH}`)" in router["rule"]
    assert "PathPrefix" not in router["rule"]
    assert "Host(`tesla-key.example.com`)" in router["rule"]
    assert len(config["http"]["routers"]) == 1
    assert "middlewares" not in router
    assert router["tls"] == {}
    servers = config["http"]["services"]["tesla-fleet-key"]["loadBalancer"]["servers"]
    assert servers == [{"url": f"http://{UPSTREAM}"}]


def test_cloudflared_path_is_an_anchored_regex():
    rules = yaml.safe_load(EXAMPLES["cloudflared"])["ingress"]
    tesla = [r for r in rules if r.get("service") == f"http://{UPSTREAM}"]
    assert len(tesla) == 1
    pattern = tesla[0]["path"]
    assert pattern.startswith("^") and pattern.endswith("$")
    assert re.fullmatch(pattern.strip("^$"), constants.WELL_KNOWN_PATH)
    assert not re.search(pattern, constants.WELL_KNOWN_PATH + ".bak")
    assert not re.search(pattern, "/.well-known/appspecific/comXtesla.3p.public-key.pem")
    assert rules[1] == {"hostname": "tesla-key.example.com", "service": "http_status:404"}
    assert rules[-1] == {"service": "http_status:404"}


@pytest.mark.parametrize("doc", sorted(DOCS))
@pytest.mark.parametrize("name", sorted(EXAMPLES))
def test_docs_show_the_tested_example_verbatim(doc, name):
    assert EXAMPLES[name] in DOCS[doc], f"{doc} is out of sync with proxy_examples ({name})"


@pytest.mark.parametrize("doc", sorted(DOCS))
def test_docs_have_no_outdated_proxy_advice(doc):
    text = DOCS[doc]
    assert "handle_path /" not in text
    assert "PathPrefix(`" not in text
    assert "location /.well-known/appspecific/ {" not in text
    assert "curl -I" not in text


def test_dashboard_renders_every_example(admin_client):
    page = html.unescape(admin_client.get("/").text)
    for name, text in EXAMPLES.items():
        assert text in page, name
        assert f'data-tab="{name}"' in page
        assert f'id="tab-{name}"' in page


def test_example_files_ship_with_the_addon():
    dockerfile = (ADDON_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY app /app" in dockerfile
    assert main.PROXY_EXAMPLES_DIR.parent.name == "app"
