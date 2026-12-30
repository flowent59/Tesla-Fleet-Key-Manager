"""Dashboard as seen through Home Assistant Ingress, with a fake Internet.

Only for browser tests: requests appear to come from Ingress. DNS resolves to
a synthetic public address; the HTTP transport forwards to a local HTTPS proxy
in front of the real public-key server. Tesla is always mocked.
"""
import os
import ssl

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import diagnostic
import domain_check
import keys
import main
import tesla_registration

PUBLIC_IP = "93.184.215.14"
INGRESS_PREFIX = "/api/hassio_ingress/test-session/"
PUBLIC_URL = f"http://127.0.0.1:{os.environ['TFKM_E2E_PUBLIC_PORT']}"
PROXY_URL = f"https://127.0.0.1:{os.environ['TFKM_E2E_PROXY_PORT']}"
PROXY_CERT = os.environ["TFKM_E2E_PROXY_CERT"]


async def _resolve(host, port):
    if host.startswith("split."):
        return ["192.168.1.10"]  # local DNS override; no NAT loopback, see _web
    if host.endswith(".example.com"):
        return [PUBLIC_IP]
    raise OSError("unknown host")


def _web(request):
    if request.url.host == "1.1.1.1":  # public DNS, asked for split.example.com only
        records = [{"type": 1, "data": PUBLIC_IP}] if request.url.params["type"] == "A" else []
        return httpx.Response(200, json={"Status": 0, "Answer": records})
    if request.headers["host"].startswith("split."):
        raise httpx.ConnectTimeout("no NAT loopback")
    if request.headers["host"].startswith("missing."):
        return httpx.Response(404, content=b"not found")
    if request.url.path == "/health" and not request.headers["host"].startswith("open."):
        return httpx.Response(404)  # /health of the proxy itself, used to wait for its start
    with httpx.Client(verify=ssl.create_default_context(cafile=PROXY_CERT),
                      trust_env=False) as client:
        response = client.get(PROXY_URL + request.url.path, timeout=5)
    return httpx.Response(response.status_code, content=response.content,
                          headers=response.headers, extensions=response.extensions)


def _local(request):
    with httpx.Client(trust_env=False) as client:
        response = client.get(PUBLIC_URL + request.url.path, timeout=5)
    return httpx.Response(response.status_code, content=response.content,
                          headers=response.headers)


async def _query_dns_server(server, host):
    if server == "192.0.2.53":
        raise domain_check.DomainCheckError("dns_server_unreachable")
    return await _resolve(host, 443)


domain_check._resolve = _resolve
domain_check._query_dns_server = _query_dns_server
domain_check._transport = httpx.MockTransport(_web)
diagnostic._local_transport = httpx.MockTransport(_local)


def _tesla(request):
    """Tesla has our key for ok.example.com, another key for any other domain."""
    domain = request.url.params.get("domain")
    if domain == "unauthorized.example.com":
        return httpx.Response(401)
    if domain == "forbidden.example.com":
        return httpx.Response(403)
    if domain == "limited.example.com":
        return httpx.Response(429)
    if domain == "timeout.example.com":
        raise httpx.ReadTimeout("simulated timeout")
    if domain == "ok.example.com":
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
        if scope["path"].startswith(INGRESS_PREFIX):
            path = "/" + scope["path"][len(INGRESS_PREFIX):]
            scope["path"] = path
            scope["raw_path"] = path.encode("utf-8")
    await main.app(scope, receive, send)
