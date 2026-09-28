"""Vehicle pairing link and QR code (#17)."""
from __future__ import annotations

import io
import re
from urllib.parse import parse_qs, urlsplit

import pytest
import qrcode

import i18n
import main
import pairing
import preferences
from conftest import APP_DIR

VIN = "5YJ3E1EA7KF000316"
APP_JS = (APP_DIR / "static" / "js" / "app.js").read_text(encoding="utf-8")
TEMPLATE = (APP_DIR / "templates" / "dashboard.html").read_text(encoding="utf-8")


@pytest.mark.parametrize(("domain", "vin", "expected"), [
    ("ha.example.com", None, "https://tesla.com/_ak/ha.example.com"),
    ("https://HA.Example.com/", "", "https://tesla.com/_ak/ha.example.com"),
    ("ha.example.com", VIN, f"https://tesla.com/_ak/ha.example.com?vin={VIN}"),
    ("ha.example.com", " " + VIN.lower() + " ", f"https://tesla.com/_ak/ha.example.com?vin={VIN}"),
    ("bücher.example.de", None, "https://tesla.com/_ak/xn--bcher-kva.example.de"),
])
def test_link(domain, vin, expected):
    link = pairing.pairing_link(domain, vin)
    assert link == expected
    parts = urlsplit(link)
    assert (parts.scheme, parts.netloc) == ("https", "tesla.com")
    assert parts.path.startswith("/_ak/")
    assert set(parse_qs(parts.query)) <= {"vin"}
    assert not parts.fragment


@pytest.mark.parametrize("vin", [
    "5YJ3E1EA7KF00031",  # 16
    "5YJ3E1EA7KF0003160",  # 18
    "5YJ3E1EA7KF00031I",  # I, O and Q are not used in VINs
    "5YJ3E1EA7KF00031O",
    "5YJ3E1EA7KF00031Q",
    "5YJ3E1EA7KF0003&x",
    "5YJ3E1EA7KF00/../",
    "5YJ3E1EA7KF0 0316",
    "5YJ3E1EA7KF00031é",
    "5YJ3E1EA7KF00031#",
])
def test_invalid_vin(vin):
    with pytest.raises(pairing.PairingError) as exc:
        pairing.pairing_link("ha.example.com", vin)
    assert exc.value.reason == "invalid_vin"


@pytest.mark.parametrize(("domain", "reason"), [
    ("", "no_domain"),
    ("  ", "no_domain"),
    ("http://ha.example.com", "invalid_domain"),
    ("ha.example.com/path", "invalid_domain"),
    ("ha.example.com?x=1", "invalid_domain"),
    ("10.0.0.1", "invalid_domain"),
    ("homeassistant.local", "forbidden_address"),
])
def test_invalid_domain(domain, reason):
    with pytest.raises(pairing.PairingError) as exc:
        pairing.pairing_link(domain)
    assert exc.value.reason == reason


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def test_api_uses_the_saved_domain(admin_client, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "option.example.com")
    assert admin_client.get("/api/pairing").json()["link"] == \
        "https://tesla.com/_ak/option.example.com"
    preferences.update(domain="saved.example.com")
    data = admin_client.get("/api/pairing", params={"vin": VIN.lower()}).json()
    assert data == {"ok": True, "link": f"https://tesla.com/_ak/saved.example.com?vin={VIN}",
                    "domain": "saved.example.com", "vin": VIN}


@pytest.mark.parametrize(("params", "reason"), [
    ({}, "no_domain"),
    ({"vin": "12345"}, "no_domain"),
])
def test_api_errors_without_domain(admin_client, monkeypatch, params, reason):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "")
    resp = admin_client.get("/api/pairing", params=params)
    assert (resp.status_code, resp.json()["reason"]) == (400, reason)


def test_api_invalid_vin(admin_client, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "ha.example.com")
    resp = admin_client.get("/api/pairing", params={"vin": "5YJ3E1EA7KF0003&x"})
    assert (resp.status_code, resp.json()["reason"]) == (400, "invalid_vin")
    assert admin_client.get("/api/pairing", params={"vin": "x" * 40}).status_code == 422


def _png(text: str) -> bytes:
    buf = io.BytesIO()
    qrcode.make(text).save(buf, format="PNG")
    return buf.getvalue()


def test_qr_encodes_exactly_the_link(admin_client, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "ha.example.com")
    resp = admin_client.get("/api/qr/pairing", params={"vin": VIN})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == _png(f"https://tesla.com/_ak/ha.example.com?vin={VIN}")


def test_qr_scans_to_the_link(admin_client, monkeypatch):
    """Decode the PNG like a phone would (OpenCV, when installed)."""
    cv2 = pytest.importorskip("cv2")
    numpy = pytest.importorskip("numpy")
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "ha.example.com")
    for vin, expected in ((None, "https://tesla.com/_ak/ha.example.com"),
                          (VIN, f"https://tesla.com/_ak/ha.example.com?vin={VIN}")):
        params = {"vin": vin} if vin else {}
        png = admin_client.get("/api/qr/pairing", params=params).content
        image = cv2.imdecode(numpy.frombuffer(png, numpy.uint8), cv2.IMREAD_GRAYSCALE)
        text, _, _ = cv2.QRCodeDetector().detectAndDecode(image)
        assert text == expected


def test_qr_is_never_built_from_invalid_input(admin_client, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "ha.example.com")
    resp = admin_client.get("/api/qr/pairing", params={"vin": "javascript:alert(1)"})
    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("application/json")
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "")
    assert admin_client.get("/api/qr/pairing").status_code == 400


def test_pairing_is_ingress_only(admin_client_from, monkeypatch):
    monkeypatch.setattr(main, "PUBLIC_DOMAIN", "ha.example.com")
    client = admin_client_from("192.168.1.50")
    assert client.get("/api/pairing").status_code == 403
    assert client.get("/api/qr/pairing").status_code == 403


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
def test_pairing_card_and_step_link():
    assert 'id="pair-section"' in TEMPLATE
    assert 'data-step="pair"' in TEMPLATE
    assert 'href="#pair-section" data-i18n="step_pair_title"' in TEMPLATE
    # The only secret field is the optional partner token (#18): never a Tesla password.
    assert TEMPLATE.count('type="password"') == 1
    assert re.search(r'id="tesla-token"[^>]*type="password"', TEMPLATE)


def test_every_pairing_text_is_translated():
    block = APP_JS[APP_JS.index("function pairingBlockReason"):]
    block = block[:block.index("\n    }\n")]
    reasons = set(re.findall(r'return "(\w+)"', block)) | {"error"}
    keys = {f"pair_blocked_{r}" for r in reasons}
    keys |= {f"pair_state_{s}" for s in ("done", "problem", "unverified", "manual")}
    keys |= set(re.findall(r'data-i18n="(pair_\w+|section_pair|qr_url_note)"', TEMPLATE))
    keys |= {"pair_qr_alt"}
    for lang in i18n.SUPPORTED_LANGS:
        translations = i18n.load_language(lang)
        missing = keys - set(translations)
        assert not missing, (lang, missing)
