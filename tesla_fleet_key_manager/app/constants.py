"""Single source of truth for Tesla-mandated values.

Reference: Tesla Fleet API developer guide (virtual keys) — the public key must
be reachable at ``https://<app domain>/.well-known/appspecific/com.tesla.3p.public-key.pem``.
The same path is used by Home Assistant's official ``tesla_fleet`` integration.
"""
from __future__ import annotations

# Add-on version shown in the dashboard and the API; must equal config.yaml
# (checked by tests/test_manifests.py).
VERSION = "0.9.0"

WELL_KNOWN_PATH = "/.well-known/appspecific/com.tesla.3p.public-key.pem"

# Paths announced by earlier versions of this add-on. They are *not* served
# (404): Tesla never reads them, and answering there would hide a proxy that
# is still configured for the wrong path.
LEGACY_WELL_KNOWN_PATHS = ("/.well-known/appspecific/com.tesla.public-key.pem",)
