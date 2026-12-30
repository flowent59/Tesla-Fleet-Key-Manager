"""Detailed, safe publication diagnostic (#16).

DNS and HTTPS are mocked, except the TLS tests at the end, which run real
TLS handshakes against a local HTTPS server with certificates generated
during the test (no key or certificate is stored in the repository).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import http.server
import json
import re
import socket
import ssl
import threading
from pathlib import Path

import dns.message as dns_message
import dns.rcode as dns_rcode
import dns.resolver as dns_resolver
import dns.rrset as dns_rrset
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import constants
import diagnostic
import domain_check
import keys as keys_module
import main
from conftest import APP_DIR

PUBLIC_V4 = "93.184.215.14"
HOST = "ha.example.com"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def pem(generated_key, key_dir) -> bytes:
    return (key_dir / "public.pem").read_bytes()


@pytest.fixture
def local(monkeypatch, pem):
    """The add-on's own public server (127.0.0.1:8099), mocked."""
    state = {"handler": lambda request: httpx.Response(200, content=pem)}
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return state["handler"](request)

    monkeypatch.setattr(diagnostic, "_local_transport", httpx.MockTransport(handler))
    return state, seen


@pytest.fixture
def dns(monkeypatch):
    table: dict[str, list[str]] = {HOST: [PUBLIC_V4]}

    async def resolver(host, port):
        if host not in table:
            raise socket.gaierror("no such host")
        return list(table[host])

    monkeypatch.setattr(domain_check, "_resolve", resolver)
    return table


class FakeSSL:
    def __init__(self, days_left=60):
        self.not_after = (dt.datetime.now(dt.UTC) + dt.timedelta(days=days_left, hours=1))

    def version(self):
        return "TLSv1.3"

    def getpeercert(self):
        return {"notAfter": self.not_after.strftime("%b %d %H:%M:%S %Y GMT"),
                "issuer": ((("organizationName", "Let's Encrypt"),),)}


class FakeStream:
    def __init__(self, ssl_object):
        self.ssl_object = ssl_object

    def get_extra_info(self, name):
        return self.ssl_object if name == "ssl_object" else None


@pytest.fixture
def web(monkeypatch, pem):
    """Public HTTPS endpoint, mocked; responses carry a fake TLS session."""
    state = {"response": lambda request: httpx.Response(
        200, content=pem, headers={"content-type": "application/x-pem-file"}),
        "tls": FakeSSL()}
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        response = state["response"](request)
        response.extensions["network_stream"] = FakeStream(state["tls"])
        return response

    monkeypatch.setattr(domain_check, "_transport", httpx.MockTransport(handler))
    return state, seen


def _steps(result) -> dict[str, dict]:
    return {s["id"]: s for s in result["steps"]}


def _diag(domain=HOST, dns_server=""):
    info = keys_module.read_key_info()
    result = run(diagnostic.run(domain, info, keys_module.read_public_pem_bytes(),
                                dns_server))
    # Every reported code is declared, hence translated (see the i18n test).
    assert {s["code"] for s in result["steps"]} <= diagnostic.CODES
    return result


# ---------------------------------------------------------------------------
# Nominal case
# ---------------------------------------------------------------------------
def test_everything_ok(local, dns, web, generated_key):
    result = _diag()
    steps = _steps(result)
    assert result["ok"] is True
    assert result["verdict"] == "published_from_ha"
    assert result["scope"] == "from_home_assistant"
    assert result["url"] == f"https://{HOST}{constants.WELL_KNOWN_PATH}"
    assert result["fingerprint"] == generated_key.fingerprint
    assert [s["id"] for s in result["steps"]] == list(diagnostic.STEP_IDS)
    assert all(s["status"] == "ok" for s in result["steps"])
    assert steps["dns"]["params"] == {"addresses": PUBLIC_V4, "count": 1}
    assert steps["tls"]["params"]["issuer"] == "Let's Encrypt"
    assert steps["tls"]["params"]["days_left"] >= 59
    assert steps["tls"]["params"]["version"] == "TLSv1.3"
    assert steps["http"]["params"] == {"status": 200}
    # Only the fixed local port and the validated public address are contacted.
    assert [r.url.host for r in local[1]] == ["127.0.0.1"]
    assert [(r.url.host, r.url.path) for r in web[1]] == [
        (PUBLIC_V4, constants.WELL_KNOWN_PATH), (PUBLIC_V4, "/health")]
    assert {r.headers["host"] for r in web[1]} == {HOST}


def _with_health(web, pem, health):
    def response(request):
        if request.url.path == "/health":
            return health(request)
        return httpx.Response(200, content=pem,
                              headers={"content-type": "application/x-pem-file"})
    web[0]["response"] = response


def test_whole_port_forwarded_is_a_warning(local, dns, web, pem):
    _with_health(web, pem, lambda r: httpx.Response(200, content=b"ok\n"))
    result = _diag()
    step = _steps(result)["exposure"]
    assert (step["status"], step["code"]) == ("warn", "exposure_whole_port")
    assert result["ok"] and result["public_ok"]


def test_unknown_exposure_changes_nothing(local, dns, web, pem):
    def broken(request):
        raise httpx.ReadTimeout("slow")
    _with_health(web, pem, broken)
    result = _diag()
    assert _steps(result)["exposure"]["status"] == "skipped"
    assert result["ok"] and result["public_ok"]


def test_exposure_is_not_checked_without_the_key(local, dns, web):
    web[0]["response"] = lambda r: httpx.Response(404)
    assert _steps(_diag())["exposure"]["status"] == "skipped"
    assert len(web[1]) == 1


def test_same_key_with_other_formatting_is_a_match(local, dns, web, pem):
    web[0]["response"] = lambda r: httpx.Response(
        200, content=pem.replace(b"\n", b"\r\n") + b"\n\n", headers={"content-type": "text/plain"})
    step = _steps(_diag())["key_match"]
    assert (step["status"], step["params"]) == ("ok", {"reformatted": 1})


# ---------------------------------------------------------------------------
# Local problems
# ---------------------------------------------------------------------------
def test_missing_key_stops_before_any_network(key_dir, dns, web, monkeypatch):
    for name in ("private.pem", "public.pem"):
        (key_dir / name).unlink()
    seen = []
    monkeypatch.setattr(diagnostic, "_local_transport",
                        httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(500)))
    result = _diag()
    steps = _steps(result)
    assert result["verdict"] == "local_problem"
    assert steps["local_key"]["code"] == "key_missing"
    assert all(s["status"] == "skipped" for s in result["steps"][1:])
    assert seen == [] and web[1] == []


@pytest.mark.parametrize(("response", "code"), [
    (lambda r: httpx.Response(404), "local_endpoint_status"),
    (lambda r: httpx.Response(200, content=b"other"), "local_endpoint_mismatch"),
])
def test_local_endpoint_problems(local, dns, web, response, code):
    local[0]["handler"] = response
    result = _diag()
    assert _steps(result)["local_endpoint"]["code"] == code
    assert result["ok"] is False
    assert result["public_ok"] is True  # the public part still ran


def test_local_endpoint_not_listening(local, dns, web):
    def refuse(request):
        raise httpx.ConnectError("refused")

    local[0]["handler"] = refuse
    step = _steps(_diag())["local_endpoint"]
    assert (step["code"], step["params"]) == ("local_endpoint_unreachable", {"port": 8099})


# ---------------------------------------------------------------------------
# Domain and DNS
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(("domain", "code"), [
    ("http://ha.example.com", "domain_invalid"),
    ("ha.example.com:8123", "domain_invalid"),
    ("10.0.0.1", "domain_invalid"),
    ("homeassistant.local", "domain_blocked"),
    ("localhost", "domain_blocked"),
])
def test_invalid_domain(local, dns, web, domain, code):
    result = _diag(domain)
    steps = _steps(result)
    assert steps["domain"]["code"] == code
    assert all(steps[s]["status"] == "skipped" for s in diagnostic.PUBLIC_STEPS[1:])
    assert web[1] == []


def test_dns_failure(local, dns, web):
    steps = _steps(_diag("unknown.example.com"))
    assert steps["dns"]["code"] == "dns_error"
    assert steps["tls"]["status"] == "skipped"


@pytest.mark.parametrize("answers", [["192.168.1.10"], [PUBLIC_V4, "10.0.0.2"], ["fd00::5"]])
def test_split_horizon_dns_checks_the_public_address(local, dns, web, public_dns, answers):
    dns[HOST] = answers
    result = _diag()
    steps = _steps(result)
    assert (steps["dns"]["status"], steps["dns"]["code"]) == ("ok", "dns_split")
    assert steps["dns"]["params"] == {"addresses": PUBLIC_V4, "count": 1}
    assert result["ok"] and result["public_ok"] and not result["inconclusive"]
    # The local addresses are never contacted.
    assert {r.url.host for r in web[1]} == {"1.1.1.1", PUBLIC_V4}


@pytest.fixture
def public_dns(web, pem):
    """Answers of the public DNS resolvers, by resolver and record type."""
    state = {"1.1.1.1": {"A": [PUBLIC_V4]}, "8.8.8.8": None, "fetch": web[0]["response"]}

    def response(request):
        if request.url.host not in ("1.1.1.1", "8.8.8.8"):
            return state["fetch"](request)
        assert request.url.params["name"] == HOST
        records = state[request.url.host]
        if records is None:
            raise httpx.ConnectError("blocked")
        kind = request.url.params["type"]
        number = {"A": 1, "AAAA": 28}[kind]
        return httpx.Response(200, json={"Status": 0, "Answer": [
            {"type": 5, "data": "proxy.example.com."},  # a CNAME comes first
            *({"type": number, "data": a} for a in records.get(kind, []))]})

    web[0]["response"] = response
    return state


def test_second_public_resolver_is_used(local, dns, web, public_dns):
    dns[HOST] = ["192.168.1.10"]
    public_dns["1.1.1.1"], public_dns["8.8.8.8"] = None, {"A": [PUBLIC_V4]}
    assert _diag()["ok"]


@pytest.mark.parametrize("records", [{}, {"A": ["192.168.1.10"]}])
def test_domain_without_public_address_is_a_failure(local, dns, web, public_dns, records):
    dns[HOST] = ["192.168.1.10"]
    public_dns["1.1.1.1"] = records
    result = _diag()
    step = _steps(result)["dns"]
    assert (step["status"], step["code"]) == ("fail", "dns_non_public")
    assert result["verdict"] == "failed" and not result["inconclusive"]


def test_split_dns_without_public_resolver_is_inconclusive(local, dns, web, public_dns):
    dns[HOST] = ["192.168.1.10"]
    public_dns["1.1.1.1"] = None
    result = _diag()
    assert _steps(result)["dns"]["code"] == "dns_split_unknown"
    assert result["verdict"] == "inconclusive" and result["inconclusive"]
    assert not result["ok"] and not result["public_ok"]


@pytest.mark.parametrize("cert_code", [None, 18, 62])
def test_split_dns_without_nat_loopback_is_inconclusive(local, dns, web, public_dns, cert_code):
    dns[HOST] = ["192.168.1.10"]
    error = _cert_error(cert_code) if cert_code else httpx.ConnectTimeout("x")
    public_dns["fetch"] = _raise(error)
    result = _diag()
    step = _steps(result)["tls"]
    assert (step["status"], step["code"]) == ("warn", "split_unreachable")
    assert result["verdict"] == "inconclusive" and not result["public_ok"]


def test_split_dns_still_reports_real_failures(local, dns, web, public_dns):
    dns[HOST] = ["192.168.1.10"]
    public_dns["fetch"] = lambda r: httpx.Response(502)
    result = _diag()
    assert _steps(result)["http"]["code"] == "http_bad_gateway"
    assert result["verdict"] == "failed" and not result["inconclusive"]


@pytest.fixture
def chosen_dns(monkeypatch):
    """The DNS server chosen by the user: 9.9.9.9, with its answers."""
    state = {"answers": [PUBLIC_V4]}

    async def query(server, host):
        assert (server, host) == ("9.9.9.9", HOST)
        if state["answers"] is None:
            raise domain_check.DomainCheckError("dns_server_unreachable")
        return state["answers"]

    monkeypatch.setattr(domain_check, "_query_dns_server", query)
    return state


def test_chosen_dns_server_replaces_the_local_one(local, dns, web, chosen_dns):
    dns[HOST] = ["192.168.1.10"]
    result = _diag(dns_server="9.9.9.9")
    step = _steps(result)["dns"]
    assert result["ok"] and step["code"] == "dns_ok_server"
    assert step["params"] == {"addresses": PUBLIC_V4, "count": 1, "server": "9.9.9.9"}


def test_chosen_dns_server_may_be_wrong(local, dns, web, public_dns, chosen_dns):
    chosen_dns["answers"] = None
    result = _diag(dns_server="9.9.9.9")
    assert _steps(result)["dns"]["code"] == "dns_server_unreachable"
    assert result["inconclusive"]
    chosen_dns["answers"] = []
    assert _steps(_diag(dns_server="9.9.9.9"))["dns"]["code"] == "dns_error"
    chosen_dns["answers"] = ["192.168.1.10"]  # a DNS server of the LAN
    assert _steps(_diag(dns_server="9.9.9.9"))["dns"]["code"] == "dns_split"


@pytest.mark.parametrize(("local_answer", "code"), [
    ("192.168.1.10", "split_unreachable"), (PUBLIC_V4, "connect_timeout")])
def test_missing_nat_loopback_is_recognised_with_a_chosen_dns(
        local, dns, web, public_dns, chosen_dns, local_answer, code):
    dns[HOST] = [local_answer]
    public_dns["fetch"] = _raise(httpx.ConnectTimeout("x"))
    result = _diag(dns_server="9.9.9.9")
    assert _steps(result)["tls"]["code"] == code
    assert result["inconclusive"] == (code == "split_unreachable")


@pytest.mark.parametrize(("rcode", "expected"), [
    ("NOERROR", [PUBLIC_V4, "2606:4700::1111"]), ("NXDOMAIN", []),
    ("SERVFAIL", "dns_server_unreachable"),
])
def test_dns_server_is_queried_over_the_network(monkeypatch, rcode, expected):
    """Real DNS packets, with a small server on 127.0.0.1."""
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                data, peer = server.recvfrom(4096)
            except OSError:
                return
            if not data:
                return
            query = dns_message.from_wire(data)
            reply = dns_message.make_response(query)
            reply.set_rcode(getattr(dns_rcode, rcode))
            question = query.question[0]
            if rcode == "NOERROR":
                kind = "A" if question.rdtype == 1 else "AAAA"
                reply.answer.append(dns_rrset.from_text(
                    question.name, 60, "IN", kind,
                    PUBLIC_V4 if kind == "A" else "2606:4700::1111"))
            server.sendto(reply.to_wire(), peer)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    original = dns_resolver.BaseResolver.reset

    def reset(self):
        original(self)
        self.port = server.getsockname()[1]

    monkeypatch.setattr(dns_resolver.BaseResolver, "reset", reset)
    monkeypatch.setattr(domain_check, "DNS_TIMEOUT", 1.0)
    try:
        if isinstance(expected, str):
            with pytest.raises(domain_check.DomainCheckError) as exc:
                run(domain_check.query_dns_server("127.0.0.1", HOST))
            assert exc.value.reason == expected
        else:
            assert run(domain_check.query_dns_server("127.0.0.1", HOST)) == expected
    finally:
        server.sendto(b"", server.getsockname())
        thread.join(5)
        server.close()


def test_other_address_is_tried_when_the_first_does_not_answer(local, dns, web, pem):
    v6 = "2606:4700::1111"
    dns[HOST] = [v6, PUBLIC_V4]
    ok = web[0]["response"]

    def response(request):
        if ":" in request.url.host:
            raise httpx.ConnectError("no route")
        return ok(request)
    web[0]["response"] = response
    assert _diag()["ok"]
    assert [r.url.host for r in web[1]] == [v6, PUBLIC_V4, PUBLIC_V4]


def test_certificate_problem_is_not_hidden_by_another_address(local, dns, web):
    dns[HOST] = ["2606:4700::1111", PUBLIC_V4]
    web[0]["response"] = _raise(_cert_error(10))
    assert _steps(_diag())["tls"]["code"] == "tls_expired"
    assert len(web[1]) == 1


# ---------------------------------------------------------------------------
# TLS and HTTP (mocked transport)
# ---------------------------------------------------------------------------
def _raise(exc):
    def handler(request):
        raise exc
    return handler


def _cert_error(code: int) -> httpx.ConnectError:
    err = ssl.SSLCertVerificationError(1, "certificate verify failed: secret-detail")
    err.verify_code = code
    wrapper = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] secret-detail")
    wrapper.__cause__ = err
    return wrapper


@pytest.mark.parametrize(("exc", "step", "code"), [
    (_cert_error(10), "tls", "tls_expired"),
    (_cert_error(62), "tls", "tls_hostname_mismatch"),
    (_cert_error(18), "tls", "tls_untrusted"),
    (_cert_error(20), "tls", "tls_untrusted"),
    (_cert_error(50), "tls", "tls_invalid"),
    (httpx.ConnectError("secret-detail"), "tls", "connect_failed"),
    (httpx.ConnectTimeout("secret-detail"), "tls", "connect_timeout"),
    (httpx.ReadTimeout("secret-detail"), "http", "http_timeout"),
    (httpx.RemoteProtocolError("secret-detail"), "http", "http_protocol_error"),
])
def test_connection_failures_are_classified_without_details(local, dns, web, caplog,
                                                             exc, step, code):
    web[0]["response"] = _raise(exc)
    result = _diag()
    steps = _steps(result)
    assert steps[step]["code"] == code
    assert steps[step]["status"] == "fail"
    assert steps["key_match"]["status"] == "skipped"
    assert "secret-detail" not in json.dumps(result)
    assert "secret-detail" not in caplog.text


def test_connection_refused_is_named(local, dns, web):
    wrapper = httpx.ConnectError("x")
    wrapper.__context__ = ConnectionRefusedError(111, "refused")
    web[0]["response"] = _raise(wrapper)
    assert _steps(_diag())["tls"]["code"] == "connect_refused"


def test_certificate_expiring_soon_is_a_warning(local, dns, web):
    web[0]["tls"] = FakeSSL(days_left=5)
    result = _diag()
    step = _steps(result)["tls"]
    assert (step["status"], step["code"]) == ("warn", "tls_expiring_soon")
    assert result["ok"] is True  # still published


@pytest.mark.parametrize(("status", "code"), [
    (404, "http_not_found"), (403, "http_forbidden"), (401, "http_forbidden"),
    (502, "http_bad_gateway"), (504, "http_bad_gateway"), (500, "http_status"),
    (429, "http_status"),
])
def test_http_errors(local, dns, web, status, code):
    web[0]["response"] = lambda r: httpx.Response(status, content=b"<html>secret-detail</html>")
    result = _diag()
    step = _steps(result)["http"]
    assert (step["code"], step["params"]["status"]) == (code, status)
    assert _steps(result)["key_match"]["status"] == "skipped"
    assert "secret-detail" not in json.dumps(result)


def test_cloudflare_is_detected(local, dns, web):
    web[0]["response"] = lambda r: httpx.Response(
        403, headers={"cf-ray": "abc", "server": "cloudflare"})
    step = _steps(_diag())["http"]
    assert step["params"] == {"status": 403, "via": "cloudflare"}


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_is_a_failure_and_shows_only_scheme_and_host(local, dns, web, status):
    web[0]["response"] = lambda r: httpx.Response(
        status, headers={"location": "http://login.example.net/path?token=secret-detail"})
    result = _diag()
    step = _steps(result)["http"]
    assert step["code"] == "http_redirect"
    assert step["params"]["location"] == "http://login.example.net"
    assert "secret-detail" not in json.dumps(result)
    assert len(web[1]) == 1  # not followed


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------
def _other_p256_pem() -> bytes:
    return ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


@pytest.mark.parametrize(("body", "code"), [
    (b"", "content_empty"),
    (b"<!DOCTYPE html><html>Home Assistant</html>", "content_html"),
    (b"not a key", "content_not_pem"),
    (b"-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----\n", "content_not_pem"),
])
def test_wrong_content(local, dns, web, body, code):
    web[0]["response"] = lambda r: httpx.Response(200, content=body)
    step = _steps(_diag())["key_match"]
    assert (step["status"], step["code"]) == ("fail", code)


def test_other_key_is_a_mismatch(local, dns, web):
    other = _other_p256_pem()
    web[0]["response"] = lambda r: httpx.Response(200, content=other)
    assert _steps(_diag())["key_match"]["code"] == "served_key_mismatch"


def test_other_curve_is_refused(local, dns, web):
    p384 = ec.generate_private_key(ec.SECP384R1()).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    web[0]["response"] = lambda r: httpx.Response(200, content=p384)
    assert _steps(_diag())["key_match"]["code"] == "content_not_p256"


def test_oversized_body(local, dns, web):
    web[0]["response"] = lambda r: httpx.Response(
        200, content=b"A" * (domain_check.MAX_BODY_BYTES + 1))
    assert _steps(_diag())["key_match"]["code"] == "content_too_large"


@pytest.mark.parametrize(("ctype", "status"), [
    ("application/x-pem-file", "ok"), ("text/plain; charset=utf-8", "ok"),
    ("text/html", "warn"), (None, "warn"),
])
def test_content_type(local, dns, web, pem, ctype, status):
    headers = {"content-type": ctype} if ctype else {}
    web[0]["response"] = lambda r: httpx.Response(200, content=pem, headers=headers)
    assert _steps(_diag())["content_type"]["status"] == status


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------
def test_total_time_is_bounded(local, dns, monkeypatch, pem):
    monkeypatch.setattr(diagnostic, "TOTAL_TIMEOUT", 0.2)

    async def slow_fetch(host, address):
        await asyncio.sleep(5)

    monkeypatch.setattr(domain_check, "fetch_public_key", slow_fetch)
    step = _steps(_diag())["tls"]
    assert (step["status"], step["code"]) == ("fail", "timeout")


def test_one_diagnostic_at_a_time(local, dns, web, generated_key):
    async def scenario():
        await diagnostic._lock.acquire()
        try:
            with pytest.raises(diagnostic.DiagnosticBusy):
                await diagnostic.run(HOST, keys_module.read_key_info(), b"x")
        finally:
            diagnostic._lock.release()

    run(scenario())


# ---------------------------------------------------------------------------
# API and UI
# ---------------------------------------------------------------------------
def test_api_diagnostic(admin_client, local, dns, web, generated_key):
    resp = admin_client.post("/api/diagnostic", json={"domain": HOST})
    assert resp.status_code == 200
    data = resp.json()
    assert data["verdict"] == "published_from_ha"
    assert "PRIVATE KEY" not in resp.text
    assert resp.headers["cache-control"] == "no-store"


def test_api_diagnostic_needs_a_domain(admin_client, generated_key, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "")
    resp = admin_client.post("/api/diagnostic", json={})
    assert (resp.status_code, resp.json()["reason"]) == (400, "no_domain")


def test_api_diagnostic_busy(admin_client, generated_key, monkeypatch):
    async def busy(*args):
        raise diagnostic.DiagnosticBusy

    monkeypatch.setattr(diagnostic, "run", busy)
    resp = admin_client.post("/api/diagnostic", json={"domain": HOST})
    assert (resp.status_code, resp.json()["reason"]) == (429, "busy")


def test_api_diagnostic_is_ingress_only(admin_client_from):
    assert admin_client_from("192.168.1.50").post(
        "/api/diagnostic", json={"domain": HOST}).status_code == 403


def test_every_code_and_step_is_translated():
    for lang in ("en", "fr"):
        translations = json.loads((APP_DIR / "translations" / f"{lang}.json").read_text())
        for code in diagnostic.CODES:
            assert f"diag_{code}" in translations, (lang, code)
        for step in diagnostic.STEP_IDS:
            assert f"diag_step_{step}" in translations, (lang, step)
        for key in ("diag_verdict_published_from_ha", "diag_verdict_failed",
                    "diag_verdict_local_problem", "diag_scope_note", "diag_stale",
                    "diag_via_cloudflare", "diag_busy"):
            assert key in translations, (lang, key)


def test_transport_error_codes_are_declared():
    source = (APP_DIR / "domain_check.py").read_text(encoding="utf-8")
    block = source[source.index("def classify_transport_error"):]
    for code in re.findall(r'return "(\w+)"', block):
        assert code in diagnostic.CODES, code


# ---------------------------------------------------------------------------
# Real TLS handshakes (local HTTPS server, certificates generated here)
# ---------------------------------------------------------------------------
def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Test CA")])


def _cert(subject_cn, issuer_name, issuer_key, key, *, days, not_before_days=-1, ca=False,
          san=None):
    now = dt.datetime.now(dt.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject_cn))
        .issuer_name(issuer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + dt.timedelta(days=not_before_days))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    # Extensions required by the strict X.509 checks of Python 3.13+.
    builder = builder.add_extension(
        x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
    ).add_extension(
        x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
        critical=False,
    ).add_extension(
        x509.KeyUsage(digital_signature=not ca, content_commitment=False,
                      key_encipherment=False, data_encipherment=False, key_agreement=False,
                      key_cert_sign=ca, crl_sign=ca, encipher_only=False, decipher_only=False),
        critical=True,
    )
    if san:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    root = tmp_path_factory.mktemp("pki")
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = _cert("Test Root", _name("Test Root"), ca_key, ca_key, days=30, ca=True)
    (root / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))

    def leaf(label, name, **kwargs):
        key = ec.generate_private_key(ec.SECP256R1())
        issuer_key = kwargs.pop("issuer_key", ca_key)
        issuer = kwargs.pop("issuer", ca.subject)
        cert = _cert(name, issuer, issuer_key, key, **kwargs)
        cert_path, key_path = root / f"{label}.crt", root / f"{label}.key"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        return cert_path, key_path

    self_key = ec.generate_private_key(ec.SECP256R1())
    return {
        "ca": root / "ca.pem",
        "valid": leaf("valid", HOST, days=20, san=HOST),
        "expired": leaf("expired", HOST, days=-1, not_before_days=-10, san=HOST),
        "wrong_name": leaf("wrong_name", "other.example.org", days=20, san="other.example.org"),
        "self_signed": leaf("self_signed", HOST, days=20, san=HOST, issuer=_name(HOST),
                            issuer_key=self_key),
    }


class _PemHandler(http.server.BaseHTTPRequestHandler):
    body = b""

    def do_GET(self):  # noqa: N802
        self.send_response(200 if self.path == constants.WELL_KNOWN_PATH else 404)
        self.send_header("Content-Type", "application/x-pem-file")
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


def _serve(cert_path: Path, key_path: Path, body: bytes):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    handler = type("Handler", (_PemHandler,), {"body": body})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


@pytest.fixture
def https(monkeypatch, pki):
    servers = []

    def start(kind, body=b"PEM"):
        server = _serve(*pki[kind], body)
        servers.append(server)
        monkeypatch.setattr(domain_check, "HTTPS_PORT", server.server_address[1])
        monkeypatch.setattr(domain_check, "_transport", None)
        monkeypatch.setattr(domain_check, "_verify",
                            ssl.create_default_context(cafile=str(pki["ca"])))
        return server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _real_fetch():
    return run(domain_check.fetch_public_key(HOST, "127.0.0.1"))


def test_real_tls_valid_certificate(https):
    https("valid", body=b"PEM-BODY")
    result = _real_fetch()
    assert result.status == 200 and result.body == b"PEM-BODY"
    assert result.content_type == "application/x-pem-file"
    assert result.tls.issuer == "Test CA"
    assert result.tls.version.startswith("TLSv1.")
    assert 18 <= result.tls.days_left <= 20


@pytest.mark.parametrize(("kind", "code"), [
    ("expired", "tls_expired"),
    ("wrong_name", "tls_hostname_mismatch"),
    ("self_signed", "tls_untrusted"),
])
def test_real_tls_bad_certificates(https, kind, code):
    https(kind)
    with pytest.raises(httpx.HTTPError) as exc:
        _real_fetch()
    assert domain_check.classify_transport_error(exc.value) == code


def test_real_connection_refused(monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(domain_check, "HTTPS_PORT", port)
    monkeypatch.setattr(domain_check, "_transport", None)
    with pytest.raises(httpx.HTTPError) as exc:
        _real_fetch()
    assert domain_check.classify_transport_error(exc.value) == "connect_refused"
