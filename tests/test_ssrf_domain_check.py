"""/api/test must not be usable to reach internal resources (SSRF, #4)."""
from __future__ import annotations

import asyncio
import json
import re
import socket

import httpx
import pytest

import constants
import domain_check
import main
from conftest import APP_DIR

PUBLIC_V4 = "93.184.215.14"
PUBLIC_V6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def dns(monkeypatch):
    """Fake resolver: {host: [addresses]} and a log of every lookup."""
    table: dict[str, list[str]] = {}
    calls: list[str] = []

    async def resolver(host, port):
        calls.append(host)
        assert port == 443
        if host not in table:
            raise socket.gaierror("no such host")
        return list(table[host])

    monkeypatch.setattr(domain_check, "_resolve", resolver)
    return table, calls


@pytest.fixture
def web(monkeypatch):
    """Fake HTTPS server (httpx.MockTransport) recording each request."""
    seen: list[httpx.Request] = []
    state = {"handler": lambda request: httpx.Response(404)}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return state["handler"](request)

    monkeypatch.setattr(domain_check, "_transport", httpx.MockTransport(handler))
    return state, seen


# ---------------------------------------------------------------------------
# Domain normalisation
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ha.example.com", "ha.example.com"),
        ("  HA.Example.COM  ", "ha.example.com"),
        ("ha.example.com.", "ha.example.com"),
        ("ha.example.com/", "ha.example.com"),
        ("https://ha.example.com", "ha.example.com"),
        ("https://ha.example.com/", "ha.example.com"),
        ("HTTPS://ha.example.com:443", "ha.example.com"),
        ("bücher.example.de", "xn--bcher-kva.example.de"),
        ("xn--bcher-kva.example.de", "xn--bcher-kva.example.de"),
    ],
)
def test_normalize_accepts_public_hostnames(raw, expected):
    assert domain_check.normalize_domain(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        None,
        42,
        "http://ha.example.com",
        "ftp://ha.example.com",
        "file:///etc/passwd",
        "gopher://ha.example.com",
        "https://user@ha.example.com",
        "https://user:pass@ha.example.com",
        "user@ha.example.com",
        "evil.example@ha.example.com",
        "ha.example.com:8123",
        "https://ha.example.com:8443",
        "https://ha.example.com:0",
        "https://ha.example.com:99999",
        "https://ha.example.com/admin",
        "https://ha.example.com/.well-known/appspecific/com.tesla.3p.public-key.pem",
        "ha.example.com/path",
        "https://ha.example.com/?q=1",
        "https://ha.example.com#frag",
        "ha.example.com?x",
        "ha.example.com\r\nHost: evil",
        "ha example.com",
        "ha.example.com\\@evil.com",
        "ha%2eexample.com",
        "127.0.0.1",
        "https://127.0.0.1",
        "10.0.0.1",
        "[::1]",
        "https://[::1]/",
        "::1",
        "2130706433",
        "0x7f.1",
        "127.1",
        "a..example.com",
        "-bad.example.com",
        "bad-.example.com",
        "under_score.example.com",
        f"{'a' * 64}.example.com",
        ".".join(["a" * 60] * 5),
        "com",
        "x" * 400,
    ],
)
def test_normalize_rejects_invalid_input(raw):
    with pytest.raises(domain_check.DomainCheckError) as err:
        domain_check.normalize_domain(raw)
    assert err.value.reason == "invalid_domain"


@pytest.mark.parametrize(
    "raw",
    ["localhost", "foo.localhost", "homeassistant.local", "db.internal", "1.0.0.127.in-addr.arpa"],
)
def test_normalize_rejects_local_names(raw):
    with pytest.raises(domain_check.DomainCheckError) as err:
        domain_check.normalize_domain(raw)
    assert err.value.reason == "forbidden_address"


# ---------------------------------------------------------------------------
# Address classification
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "127.1.2.3", "0.0.0.0", "10.1.2.3", "172.16.0.1", "172.30.32.2",
        "192.168.1.10", "169.254.169.254", "100.64.0.1", "192.0.0.1", "192.0.2.1",
        "198.18.0.1", "224.0.0.1", "239.255.255.250", "240.0.0.1", "255.255.255.255",
        "::", "::1", "fe80::1", "fe80::1%eth0", "fc00::1", "fd12:3456::1", "ff02::1",
        "::ffff:127.0.0.1", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "64:ff9b::a00:1",
        "64:ff9b:1::a00:1", "2002:7f00:1::", "2002:c0a8:101::", "2001:0::1",
        "2001:db8::1", "not-an-ip", "",
    ],
)
def test_non_public_addresses_are_rejected(address):
    assert domain_check.is_public_ip(address) is False


@pytest.mark.parametrize(
    "address", ["8.8.8.8", "1.1.1.1", PUBLIC_V4, "2606:4700:4700::1111", PUBLIC_V6,
                "64:ff9b::808:808", "::ffff:8.8.8.8"],
)
def test_public_addresses_are_accepted(address):
    assert domain_check.is_public_ip(address) is True


# ---------------------------------------------------------------------------
# DNS resolution
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "answers",
    [["127.0.0.1"], ["10.0.0.5"], ["::1"], ["fd00::1"], [PUBLIC_V4, "192.168.1.1"],
     ["169.254.169.254"], [PUBLIC_V6, "::ffff:127.0.0.1"]],
)
def test_domain_resolving_to_internal_address_is_refused(dns, web, answers):
    table, _ = dns
    table["ha.example.com"] = answers
    _, seen = web

    result = run(domain_check.check_public_key("ha.example.com", b"PEM"))

    assert result.reason == "forbidden_address"
    assert result.ok is False
    assert seen == []  # no connection attempted at all


def test_dns_failure(dns, web):
    result = run(domain_check.check_public_key("nowhere.example.com", b"PEM"))
    assert result.reason == "dns_error"
    assert web[1] == []


def test_empty_dns_answer(dns, web):
    dns[0]["ha.example.com"] = []
    assert run(domain_check.check_public_key("ha.example.com", b"PEM")).reason == "dns_error"


def test_dns_timeout(monkeypatch, web):
    async def slow(host, port):
        raise TimeoutError

    monkeypatch.setattr(domain_check, "_resolve", slow)
    assert run(domain_check.check_public_key("ha.example.com", b"PEM")).reason == "dns_error"


def test_invalid_domain_never_reaches_dns(dns, web):
    result = run(domain_check.check_public_key("http://127.0.0.1:8100/api/key/regenerate", b"X"))
    assert result.reason == "invalid_domain"
    assert dns[1] == []
    assert web[1] == []


# ---------------------------------------------------------------------------
# HTTP fetch
# ---------------------------------------------------------------------------
def test_valid_https_domain_matches(dns, web, generated_key, key_dir):
    pem = (key_dir / "public.pem").read_bytes()
    dns[0]["ha.example.com"] = [PUBLIC_V4]
    web[0]["handler"] = lambda request: httpx.Response(200, content=pem)

    result = run(domain_check.check_public_key("https://ha.example.com/", pem))

    assert result.ok is True
    assert result.reason == "match"
    assert result.url == f"https://ha.example.com{constants.WELL_KNOWN_PATH}"
    request = web[1][0]
    # Connection pinned to the validated address; name kept for Host + TLS (SNI).
    assert request.url.scheme == "https"
    assert request.url.host == PUBLIC_V4
    assert request.url.port in (None, 443)
    assert request.url.path == constants.WELL_KNOWN_PATH
    assert request.headers["host"] == "ha.example.com"
    assert request.extensions["sni_hostname"] == "ha.example.com"
    assert request.method == "GET"


def test_ipv6_target(dns, web):
    dns[0]["ha.example.com"] = [PUBLIC_V6]
    web[0]["handler"] = lambda request: httpx.Response(200, content=b"PEM")
    assert run(domain_check.check_public_key("ha.example.com", b"PEM")).ok is True
    assert web[1][0].url.host == PUBLIC_V6


def test_dns_rebinding_cannot_switch_target(monkeypatch, web):
    """First answer public, later answers internal: only one lookup, pinned target."""
    answers = iter([[PUBLIC_V4], ["127.0.0.1"], ["127.0.0.1"]])
    calls = []

    async def rebinding(host, port):
        calls.append(host)
        return next(answers)

    monkeypatch.setattr(domain_check, "_resolve", rebinding)
    web[0]["handler"] = lambda request: httpx.Response(200, content=b"PEM")

    assert run(domain_check.check_public_key("rebind.example.com", b"PEM")).ok is True
    assert calls == ["rebind.example.com"]
    assert [r.url.host for r in web[1]] == [PUBLIC_V4]


def test_wrong_content(dns, web):
    dns[0]["ha.example.com"] = [PUBLIC_V4]
    web[0]["handler"] = lambda request: httpx.Response(200, content=b"<html>Home Assistant</html>")
    result = run(domain_check.check_public_key("ha.example.com", b"PEM"))
    assert (result.ok, result.reason, result.status_code) == (False, "wrong_content", 200)


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_not_followed(dns, web, status):
    dns[0]["ha.example.com"] = [PUBLIC_V4]
    web[0]["handler"] = lambda request: httpx.Response(
        status, headers={"Location": "http://127.0.0.1:8100/api/key/regenerate"}
    )
    result = run(domain_check.check_public_key("ha.example.com", b"PEM"))
    assert (result.reason, result.status_code) == ("redirect", status)
    assert len(web[1]) == 1


@pytest.mark.parametrize("status", [401, 403, 404, 500, 502])
def test_http_error_status(dns, web, status):
    dns[0]["ha.example.com"] = [PUBLIC_V4]
    web[0]["handler"] = lambda request: httpx.Response(status, content=b"nope")
    result = run(domain_check.check_public_key("ha.example.com", b"PEM"))
    assert (result.reason, result.status_code) == ("unreachable", status)


def test_response_size_is_bounded(dns, web):
    dns[0]["ha.example.com"] = [PUBLIC_V4]
    big = b"A" * (domain_check.MAX_BODY_BYTES + 1)
    web[0]["handler"] = lambda request: httpx.Response(200, content=big)
    assert run(domain_check.check_public_key("ha.example.com", big)).reason == "too_large"


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (httpx.ConnectTimeout("t"), "timeout"),
        (httpx.ReadTimeout("t"), "timeout"),
        (httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] secret-detail"), "unreachable"),
        (httpx.RemoteProtocolError("secret-detail"), "unreachable"),
    ],
)
def test_transport_errors_are_opaque(dns, web, exc, reason, caplog):
    dns[0]["ha.example.com"] = [PUBLIC_V4]

    def boom(request):
        raise exc

    web[0]["handler"] = boom
    result = run(domain_check.check_public_key("ha.example.com", b"PEM"))
    assert result.reason == reason
    assert "secret-detail" not in json.dumps(result.as_dict())
    assert "secret-detail" not in caplog.text


def test_client_ignores_environment_proxies_and_redirects(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setattr(domain_check, "_transport", None)

    async def inspect():
        async with domain_check.make_client() as client:
            return client.trust_env, client.follow_redirects, client.timeout

    trust_env, follow, timeout = run(inspect())
    assert trust_env is False
    assert follow is False
    assert timeout.connect <= 5 and timeout.read <= 10


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def test_api_valid_domain(admin_client, dns, web, generated_key, key_dir):
    pem = (key_dir / "public.pem").read_bytes()
    dns[0]["ha.example.com"] = [PUBLIC_V4]
    web[0]["handler"] = lambda request: httpx.Response(200, content=pem)

    data = admin_client.post("/api/test", json={"domain": "ha.example.com"}).json()

    assert data == {
        "ok": True,
        "reason": "match",
        "url": f"https://ha.example.com{constants.WELL_KNOWN_PATH}",
        "status_code": 200,
    }


def test_api_uses_configured_domain_by_default(admin_client, dns, web, generated_key, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "configured.example.com")
    dns[0]["configured.example.com"] = [PUBLIC_V4]
    admin_client.post("/api/test", json={})
    assert dns[1] == ["configured.example.com"]


@pytest.mark.parametrize(
    "domain",
    ["http://127.0.0.1:8100", "localhost", "169.254.169.254", "https://ha.example.com:8123",
     "[::1]", "internal.example.com"],
)
def test_api_refuses_internal_targets(admin_client, dns, web, generated_key, domain):
    dns[0]["internal.example.com"] = ["192.168.1.2"]
    resp = admin_client.post("/api/test", json={"domain": domain})
    assert resp.status_code == 400
    assert resp.json()["ok"] is False
    assert resp.json()["reason"] in ("invalid_domain", "forbidden_address")
    assert web[1] == []


def test_api_response_has_no_error_details(admin_client, dns, web, generated_key):
    dns[0]["ha.example.com"] = [PUBLIC_V4]

    def boom(request):
        raise httpx.ConnectError("internal detail 10.0.0.7")

    web[0]["handler"] = boom
    data = admin_client.post("/api/test", json={"domain": "ha.example.com"}).json()
    assert set(data) == {"ok", "reason", "url", "status_code"}
    assert "10.0.0.7" not in json.dumps(data)


def test_api_rejects_oversized_or_non_string_domain(admin_client, generated_key):
    assert admin_client.post("/api/test", json={"domain": "a" * 1000}).status_code == 422
    assert admin_client.post("/api/test", json={"domain": ["x"]}).status_code == 422


def test_ui_has_a_message_for_every_reason():
    translations = json.loads((APP_DIR / "translations" / "en.json").read_text(encoding="utf-8"))
    app_js = (APP_DIR / "static" / "js" / "app.js").read_text(encoding="utf-8")
    block = re.search(r"TEST_FAILURE_KEYS = \{(.*?)\};", app_js, re.S).group(1)
    mapping = dict(re.findall(r'(\w+): "(\w+)"', block))
    for reason in ("invalid_domain", "forbidden_address", "dns_error", "redirect", "timeout",
                   "too_large", "wrong_content", "no_domain", "no_key"):
        assert reason in mapping, reason
        assert mapping[reason] in translations, mapping[reason]
    assert "data.error" not in app_js
