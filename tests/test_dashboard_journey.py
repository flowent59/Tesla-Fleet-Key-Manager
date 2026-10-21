"""The recommended first-run dashboard must guide HA key ownership (#62)."""

from __future__ import annotations

import re

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import keys


def _opening_tag(html: str, element_id: str) -> str:
    match = re.search(rf"<[^>]+\bid=\"{re.escape(element_id)}\"[^>]*>", html)
    assert match, element_id
    return match.group()


def test_first_run_explains_ha_flow_without_offering_key_generation(admin_client):
    html = admin_client.get("/").text
    assert "https://www.home-assistant.io/integrations/tesla_fleet/" in html
    assert "id=\"developer-section\"" in html
    assert "id=\"ha-integration-section\"" in html
    assert "id=\"ha-finish-section\"" in html
    assert "id=\"ha-registration-help\"" in html
    assert "id=\"tesla-advanced\"" in html
    assert "partner token is not needed" in html
    assert "hidden" in _opening_tag(html, "btn-generate")
    assert "hidden" in _opening_tag(html, "backups-section")
    assert html.index('data-step="domain"') < html.index('data-step="developer"')
    assert html.index('data-step="developer"') < html.index('data-step="integration"')
    assert html.index('data-step="integration"') < html.index('data-step="key"')


def test_explicit_standalone_keeps_advanced_key_actions(admin_client):
    keys.set_source_mode(keys.SOURCE_STANDALONE)
    html = admin_client.get("/").text
    assert "hidden" not in _opening_tag(html, "btn-generate")
    assert "hidden" not in _opening_tag(html, "backups-section")
    assert "hidden" not in _opening_tag(html, "btn-import")


def test_ha_key_at_startup_is_read_only_in_dashboard(admin_client):
    private = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    keys.HOME_ASSISTANT_KEY_PATH.write_bytes(private)
    html = admin_client.get("/").text
    assert '"source": "home_assistant"' in html
    assert "hidden" in _opening_tag(html, "btn-generate")
    assert "hidden" in _opening_tag(html, "btn-import")
    assert private.decode("ascii") not in html
