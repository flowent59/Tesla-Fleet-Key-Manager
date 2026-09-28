"""Optional check of the key registered with Tesla (#18).

Every Tesla answer is mocked: no request ever reaches a real Tesla account.
Tokens are fake JWTs built here.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import main
import tesla_registration as reg
from conftest import APP_DIR

EU = reg.REGION_SERVERS["eu"]
DOMAIN = "ha.example.com"


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def fake_token(aud=EU, secret="SeCrEtSiGnAtUrE") -> str:
    payload = {"sub": "partner", "exp": 4102444800}
    if aud is not None:
        payload["aud"] = aud
    return f"{_b64({'alg': 'RS256'})}.{_b64(payload)}.{secret}"


def _point_hex(key: ec.EllipticCurvePublicKey) -> str:
    return key.public_bytes(serialization.Encoding.X962,
                            serialization.PublicFormat.UncompressedPoint).hex()


@pytest.fixture
def local_pem(generated_key, key_dir) -> bytes:
    return (key_dir / "public.pem").read_bytes()


@pytest.fixture
def local_key(local_pem):
    return serialization.load_pem_public_key(local_pem)


@pytest.fixture
def tesla(monkeypatch):
    """Mocked Tesla Fleet API; records every request."""
    state = {"handler": lambda request: httpx.Response(404)}
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return state["handler"](request)

    monkeypatch.setattr(reg, "_transport", httpx.MockTransport(handler))
    return state, seen


def _answer(public_key, status=200):
    return lambda request: httpx.Response(status, json={"response": {"public_key": public_key}})


def check(token=None, region="eu", domain=DOMAIN, pem=None):
    return asyncio.run(reg.check_registration(domain, region, token or fake_token(), pem))


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------
def test_confirmed_when_tesla_has_our_key(tesla, local_pem, local_key, generated_key):
    tesla[0]["handler"] = _answer(_point_hex(local_key))
    result = check(pem=local_pem)
    assert (result.status, result.code) == ("confirmed", "confirmed")
    assert result.registered_fingerprint == result.local_fingerprint == generated_key.fingerprint
    request = tesla[1][0]
    assert str(request.url) == f"{EU}/api/1/partner_accounts/public_key?domain={DOMAIN}"
    assert request.method == "GET"
    assert request.headers["authorization"] == f"Bearer {fake_token()}"


@pytest.mark.parametrize("variant", ["upper", "pem"])
def test_other_encodings_of_our_key_are_confirmed(tesla, local_pem, local_key, variant):
    value = _point_hex(local_key).upper() if variant == "upper" else local_pem.decode()
    tesla[0]["handler"] = _answer(value)
    assert check(pem=local_pem).status == "confirmed"


def test_mismatch_names_both_fingerprints(tesla, local_pem, generated_key):
    other = ec.generate_private_key(ec.SECP256R1()).public_key()
    tesla[0]["handler"] = _answer(_point_hex(other))
    result = check(pem=local_pem)
    assert (result.status, result.code) == ("mismatch", "mismatch")
    assert result.local_fingerprint == generated_key.fingerprint
    assert result.registered_fingerprint not in (None, generated_key.fingerprint)


@pytest.mark.parametrize("value", [None, ""])
def test_empty_answer_means_not_registered(tesla, local_pem, value):
    tesla[0]["handler"] = _answer(value)
    assert check(pem=local_pem).status == "not_registered"


@pytest.mark.parametrize(("status", "code", "outcome"), [
    (404, "not_registered", "not_registered"),
    (401, "token_rejected", "error"),
    (403, "forbidden", "error"),
    (412, "precondition_failed", "error"),
    (421, "wrong_region", "error"),
    (429, "rate_limited", "error"),
    (500, "unexpected_status", "error"),
    (302, "unexpected_status", "error"),
])
def test_http_errors(tesla, local_pem, status, code, outcome):
    tesla[0]["handler"] = lambda request: httpx.Response(
        status, headers={"location": "https://evil.example"}, json={"error": "x"})
    result = check(pem=local_pem)
    assert (result.code, result.status, result.http_status) == (code, outcome, status)
    assert len(tesla[1]) == 1  # redirects are not followed


@pytest.mark.parametrize("body", [
    b"not json",
    b'{"response": null}',
    b'{"response": {"public_key": "zz"}}',
    b'{"response": {"public_key": "04' + b"00" * 64 + b'"}}',  # not on the curve
    b"[]",
])
def test_unreadable_answers(tesla, local_pem, body):
    tesla[0]["handler"] = lambda request: httpx.Response(200, content=body)
    assert check(pem=local_pem).code == "invalid_response"


def test_other_curve_is_unreadable(tesla, local_pem):
    p384 = ec.generate_private_key(ec.SECP384R1()).public_key()
    pem = p384.public_bytes(serialization.Encoding.PEM,
                            serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    tesla[0]["handler"] = _answer(pem)
    assert check(pem=local_pem).code == "invalid_response"


def test_answer_size_is_bounded(tesla, local_pem):
    tesla[0]["handler"] = lambda request: httpx.Response(
        200, content=b"x" * (reg.MAX_RESPONSE_BYTES + 1))
    assert check(pem=local_pem).code == "invalid_response"


@pytest.mark.parametrize(("exc", "code"), [
    (httpx.ConnectTimeout("t"), "timeout"),
    (httpx.ReadTimeout("t"), "timeout"),
    (httpx.ConnectError("secret-detail"), "unreachable"),
])
def test_transport_errors(tesla, local_pem, caplog, exc, code):
    def boom(request):
        raise exc

    tesla[0]["handler"] = boom
    result = check(pem=local_pem)
    assert result.code == code
    assert "secret-detail" not in json.dumps(result.as_dict()) + caplog.text


# ---------------------------------------------------------------------------
# Token and region: refused before any request
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("token", [
    "not a token", "Bearer abc.def.ghi", "abc", "a.b.c\nX-Injected: 1", "a..b",
    "x" * (reg.MAX_TOKEN_LENGTH + 1),
])
def test_malformed_token_is_never_sent(tesla, local_pem, token):
    result = asyncio.run(reg.check_registration(DOMAIN, "eu", token, local_pem))
    assert result.code == "token_malformed"
    assert tesla[1] == []


def test_token_for_another_region(tesla, local_pem):
    result = check(token=fake_token(aud=[reg.REGION_SERVERS["na"]]), pem=local_pem)
    assert result.code == "token_other_region"
    assert tesla[1] == []


@pytest.mark.parametrize("aud", [None, "https://something-else.example", [EU + "/"],
                                 ["https://auth.tesla.com/x", EU]])
def test_token_audience_does_not_block_otherwise(tesla, local_pem, local_key, aud):
    tesla[0]["handler"] = _answer(_point_hex(local_key))
    assert check(token=fake_token(aud=aud), pem=local_pem).status == "confirmed"


@pytest.mark.parametrize("region", ["", "us", "https://evil.example", "eu "])
def test_only_known_regions(tesla, local_pem, region):
    assert check(region=region, pem=local_pem).code == "invalid_region"
    assert tesla[1] == []


def test_only_official_hosts():
    for url in reg.REGION_SERVERS.values():
        assert url.startswith("https://fleet-api.prd.")
        assert url.endswith((".vn.cloud.tesla.com", ".vn.cloud.tesla.cn"))


def test_one_check_at_a_time(local_pem):
    async def scenario():
        await reg._lock.acquire()
        try:
            with pytest.raises(reg.RegistrationCheckBusy):
                await reg.check_registration(DOMAIN, "eu", fake_token(), local_pem)
        finally:
            reg._lock.release()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# The token never leaks
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("status", [200, 401, 500])
def test_token_is_never_logged_or_returned(admin_client, tesla, local_key, caplog, status):
    caplog.set_level(logging.DEBUG)
    token = fake_token(secret="TOPSECRETSIGNATURE")
    tesla[0]["handler"] = (_answer(_point_hex(local_key)) if status == 200
                           else lambda request: httpx.Response(status))
    resp = admin_client.post("/api/tesla/registration",
                             json={"domain": DOMAIN, "region": "eu", "token": token})
    assert resp.status_code == 200
    assert "TOPSECRETSIGNATURE" not in resp.text
    assert "TOPSECRETSIGNATURE" not in caplog.text
    assert resp.headers["cache-control"] == "no-store"


def test_invalid_payload_does_not_echo_the_token(admin_client, generated_key):
    token = "A" * (reg.MAX_TOKEN_LENGTH + 1)
    resp = admin_client.post("/api/tesla/registration", json={"region": "eu", "token": token})
    assert resp.status_code in (413, 422)
    assert "AAAAAAAA" not in resp.text
    resp = admin_client.post("/api/tesla/registration", json={"region": "eu"})
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def test_api_confirmed_with_normalised_domain(admin_client, tesla, local_key):
    tesla[0]["handler"] = _answer(_point_hex(local_key))
    resp = admin_client.post("/api/tesla/registration", json={
        "domain": "https://HA.Example.com/", "region": "eu", "token": fake_token()})
    data = resp.json()
    assert data["ok"] is True and data["status"] == "confirmed"
    assert data["domain"] == DOMAIN
    assert tesla[1][0].url.params["domain"] == DOMAIN


def test_api_refuses_invalid_domain_without_calling_tesla(admin_client, tesla, generated_key):
    resp = admin_client.post("/api/tesla/registration",
                             json={"domain": "http://10.0.0.1", "region": "eu",
                                   "token": fake_token()})
    assert (resp.status_code, resp.json()["reason"]) == (400, "invalid_domain")
    assert tesla[1] == []


def test_api_uses_configured_domain(admin_client, tesla, local_key, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "configured.example.com")
    tesla[0]["handler"] = _answer(_point_hex(local_key))
    admin_client.post("/api/tesla/registration", json={"region": "eu", "token": fake_token()})
    assert tesla[1][0].url.params["domain"] == "configured.example.com"


def test_api_without_key(admin_client, tesla):
    resp = admin_client.post("/api/tesla/registration",
                             json={"domain": DOMAIN, "region": "eu", "token": fake_token()})
    assert (resp.status_code, resp.json()["reason"]) == (400, "no_key")
    assert tesla[1] == []


def test_api_busy(admin_client, generated_key, monkeypatch):
    async def busy(*args):
        raise reg.RegistrationCheckBusy

    monkeypatch.setattr(reg, "check_registration", busy)
    resp = admin_client.post("/api/tesla/registration",
                             json={"domain": DOMAIN, "region": "eu", "token": fake_token()})
    assert (resp.status_code, resp.json()["reason"]) == (429, "busy")


def test_api_is_ingress_only(admin_client_from, tesla, generated_key):
    resp = admin_client_from("172.30.33.7").post(
        "/api/tesla/registration", json={"domain": DOMAIN, "region": "eu",
                                         "token": fake_token()})
    assert resp.status_code == 403
    assert tesla[1] == []


def test_public_server_has_no_registration_route(public_client):
    assert public_client.post("/api/tesla/registration", json={}).status_code == 404


def test_every_result_is_translated():
    import re

    source = (APP_DIR / "tesla_registration.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'code = "(\w+)"', source))
    codes |= set(reg._STATUS_CODES.values()) | {"confirmed", "mismatch", "not_registered"}
    codes |= {"invalid_domain", "no_key", "busy", "unknown"}  # API-level reasons
    for lang in ("en", "fr"):
        translations = json.loads((APP_DIR / "translations" / f"{lang}.json").read_text())
        for code in codes:
            assert f"tesla_reg_{code}" in translations, (lang, code)
        for key in ("status_tesla_unknown", "status_tesla_confirmed", "status_tesla_mismatch",
                    "status_tesla_not_registered"):
            assert key in translations
