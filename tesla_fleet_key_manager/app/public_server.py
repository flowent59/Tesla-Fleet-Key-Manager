"""
Minimal public HTTP server serving only the Tesla well-known endpoint.

Listens on port 8099 (mapped publicly by the add-on) and responds to:
    GET /.well-known/appspecific/com.tesla.public-key.pem

Any other path returns 404. No auth, no redirects, no caching.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import PlainTextResponse

import keys as keys_module

LOG_LEVEL = os.environ.get("LOG_LEVEL", "info").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL if LOG_LEVEL != "TRACE" else "DEBUG", logging.INFO),
    format="[%(levelname)s] public-server: %(message)s",
)
logger = logging.getLogger("tesla_fleet.public")

WELL_KNOWN_PATH = "/.well-known/appspecific/com.tesla.public-key.pem"

app = FastAPI(
    title="Tesla Fleet Public Key Endpoint",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.get(WELL_KNOWN_PATH)
async def serve_public_key() -> Response:
    data = keys_module.read_public_pem_bytes()
    if not data:
        raise HTTPException(status_code=404, detail="Public key not generated yet")
    return Response(
        content=data,
        media_type="application/x-pem-file",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/health")
async def health() -> PlainTextResponse:
    return PlainTextResponse("ok")