"""
Minimal public HTTP server serving only the Tesla well-known endpoint.

Listens on port 8099 (mapped publicly by the add-on) and responds to:
    GET constants.WELL_KNOWN_PATH  (the Tesla-mandated well-known path)

Any other path returns 404. No auth, no redirects, no caching, no CORS.
Every response carries ``security.PUBLIC_HEADERS``; an unexpected error
answers a generic 500 with a diagnostic id (details in the log only).
"""
from __future__ import annotations

import logging
import os

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import PlainTextResponse

import keys as keys_module
import security
from constants import WELL_KNOWN_PATH

LOG_LEVEL = os.environ.get("LOG_LEVEL", "info").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL if LOG_LEVEL != "TRACE" else "DEBUG", logging.INFO),
    format="[%(levelname)s] public-server: %(message)s",
)
logger = logging.getLogger("tesla_fleet.public")

app = FastAPI(
    title="Tesla Fleet Public Key Endpoint",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
security.harden(app, security.PUBLIC_HEADERS, json_errors=False)


# Plain `def`: it may wait for the key-store lock, which must not block /health.
@app.get(WELL_KNOWN_PATH)
def serve_public_key() -> Response:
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
