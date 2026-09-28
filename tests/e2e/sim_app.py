"""Dashboard as seen through Home Assistant Ingress, with a fake Internet.

Only for the browser tests: every request appears to come from the Ingress
proxy, DNS and HTTPS answers are simulated (no network access) and the add-on's
own public server and Tesla are mocked. Domains: ``ok.example.com`` serves the
local key (and Tesla has it registered), ``missing.example.com`` answers 404
(and Tesla has another key).
"""
import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import diagnostic
import domain_check
import keys
import main
import tesla_registration

PUBLIC_IP = "93.184.215.14"


async def _resolve(host, port):
    if host.endswith(".example.com"):
        return [PUBLIC_IP]
    raise OSError("unknown host")


def _web(request):
    if request.headers["host"].startswith("missing."):
        return httpx.Response(404, content=b"not found")
    return httpx.Response(200, content=keys.read_public_pem_bytes() or b"",
                          headers={"content-type": "application/x-pem-file"})


domain_check._resolve = _resolve
domain_check._transport = httpx.MockTransport(_web)
diagnostic._local_transport = httpx.MockTransport(
    lambda request: httpx.Response(200, content=keys.read_public_pem_bytes() or b""))


def _tesla(request):
    """Tesla has our key for ok.example.com, another key for any other domain."""
    if request.url.params.get("domain") == "ok.example.com":
        key = serialization.load_pem_public_key(keys.read_public_pem_bytes())
    else:
        key = ec.generate_private_key(ec.SECP256R1()).public_key()
    point = key.public_bytes(serialization.Encoding.X962,
                             serialization.PublicFormat.UncompressedPoint).hex()
    return httpx.Response(200, json={"response": {"public_key": point}})


tesla_registration._transport = httpx.MockTransport(_tesla)


async def app(scope, receive, send):
    if scope["type"] in ("http", "websocket"):
        scope = dict(scope, client=("172.30.32.2", 40000))
    await main.app(scope, receive, send)
