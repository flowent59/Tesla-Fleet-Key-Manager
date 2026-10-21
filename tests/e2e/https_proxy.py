"""Local HTTPS reverse proxy for browser tests; forwards only Tesla's PEM path."""

from __future__ import annotations

import os

import httpx

from constants import WELL_KNOWN_PATH

PUBLIC_URL = f"http://127.0.0.1:{os.environ['TFKM_E2E_PUBLIC_PORT']}"


async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    path = scope["path"]
    if path == "/health":
        status, body, content_type = 200, b"ok", b"text/plain"
    elif path == WELL_KNOWN_PATH and scope["method"] == "GET":
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(PUBLIC_URL + path, timeout=5)
        status = response.status_code
        body = response.content
        content_type = response.headers.get("content-type", "text/plain").encode()
    else:
        status, body, content_type = 404, b"not found", b"text/plain"
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", content_type)]})
    await send({"type": "http.response.body", "body": body})
