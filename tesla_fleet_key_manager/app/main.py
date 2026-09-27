"""
Tesla Fleet Key Manager — FastAPI application (UI + Ingress).

Dashboard served on port 8100 (behind Home Assistant ingress auth).
The public Tesla well-known endpoint is served by ``public_server.py``
on port 8099 so that the reverse proxy can forward it over HTTPS.
"""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path

import httpx
import qrcode
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import i18n
import keys as keys_module

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_LEVEL = os.environ.get("LOG_LEVEL", "info").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL if LOG_LEVEL != "TRACE" else "DEBUG", logging.INFO),
    format="[%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("tesla_fleet")

# ---------------------------------------------------------------------------
# Paths / config
# ---------------------------------------------------------------------------
APP_DIR = Path(__file__).parent
STATIC_DIR = APP_DIR / "static"
TEMPLATES_DIR = APP_DIR / "templates"

PUBLIC_DOMAIN = os.environ.get("PUBLIC_DOMAIN", "").strip()
LANGUAGE = os.environ.get("LANGUAGE", "auto").strip().lower()
DEBUG = os.environ.get("DEBUG", "false").lower() == "true"

WELL_KNOWN_PATH = "/.well-known/appspecific/com.tesla.public-key.pem"

# Content-Security-Policy for the dashboard. Every script, stylesheet, image
# and API call must come from the add-on itself (the Ingress origin): no
# third-party JavaScript can be loaded. Inline style attributes are still used
# by the template, hence 'unsafe-inline' for styles only (never for scripts).
DASHBOARD_CSP = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'self'",
    )
)

# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(
    title="Tesla Fleet Key Manager",
    description="Tesla Fleet setup made simple",
    version="1.0.0",
    docs_url="/api/docs" if DEBUG else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if DEBUG else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


@app.on_event("startup")
async def _on_startup() -> None:
    keys_module.ensure_data_dir()
    info = keys_module.read_key_info()
    logger.info(
        "Dashboard ready — key exists=%s, domain=%s, language=%s, debug=%s",
        info.exists,
        PUBLIC_DOMAIN or "<none>",
        LANGUAGE,
        DEBUG,
    )


# ===========================================================================
# PUBLIC endpoint — also served here as a fallback (useful if the user points
# their proxy at port 8100 too). The main public endpoint is on port 8099.
# ===========================================================================
@app.get(WELL_KNOWN_PATH, include_in_schema=False)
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


# ===========================================================================
# Home Assistant ingress — dashboard UI
# ===========================================================================
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard(request: Request) -> HTMLResponse:
    lang = i18n.resolve_language(LANGUAGE, request.headers.get("accept-language"))
    translations = i18n.load_language(lang)
    key_info = keys_module.read_key_info()

    public_url = _compute_public_url(PUBLIC_DOMAIN)

    context = {
        "request": request,
        "t": translations,
        "lang": lang,
        "available_langs": i18n.available_languages(),
        "key": key_info,
        "public_domain": PUBLIC_DOMAIN,
        "public_url": public_url,
        "well_known_path": WELL_KNOWN_PATH,
        "version": "1.0.0",
    }
    response = templates.TemplateResponse("dashboard.html", context)
    response.headers["Content-Security-Policy"] = DASHBOARD_CSP
    return response


# ===========================================================================
# REST API (consumed by the frontend JS)
# ===========================================================================
@app.get("/api/status")
async def api_status() -> JSONResponse:
    key_info = keys_module.read_key_info()
    return JSONResponse(
        {
            "addon": {"running": True, "version": "1.0.0", "debug": DEBUG},
            "key": {
                "exists": key_info.exists,
                "created_at": key_info.created_at,
                "fingerprint": key_info.fingerprint,
                "public_pem": key_info.public_pem,
            },
            "domain": PUBLIC_DOMAIN,
            "public_url": _compute_public_url(PUBLIC_DOMAIN),
            "well_known_path": WELL_KNOWN_PATH,
        }
    )


@app.post("/api/key/generate")
async def api_generate_key() -> JSONResponse:
    info = keys_module.generate_keypair(force=False)
    return JSONResponse(_key_info_to_dict(info))


@app.post("/api/key/regenerate")
async def api_regenerate_key() -> JSONResponse:
    info = keys_module.generate_keypair(force=True)
    return JSONResponse(_key_info_to_dict(info))


@app.get("/api/key/public.pem")
async def api_download_public() -> Response:
    data = keys_module.read_public_pem_bytes()
    if not data:
        raise HTTPException(status_code=404, detail="No public key available")
    return Response(
        content=data,
        media_type="application/x-pem-file",
        headers={"Content-Disposition": 'attachment; filename="public.pem"'},
    )


@app.post("/api/test")
async def api_test(payload: dict) -> JSONResponse:
    """Test the public URL and verify it returns the exact public key."""
    domain: str = (payload.get("domain") or PUBLIC_DOMAIN or "").strip()
    if not domain:
        return JSONResponse({"ok": False, "reason": "no_domain"}, status_code=400)

    url = _compute_public_url(domain)
    local_pem = keys_module.read_public_pem_bytes()
    if not local_pem:
        return JSONResponse({"ok": False, "reason": "no_key"}, status_code=400)

    result: dict = {"url": url, "ok": False}
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            resp = await client.get(url)
        result["status_code"] = resp.status_code
        if resp.status_code != 200:
            result["reason"] = "unreachable"
            return JSONResponse(result)

        remote = resp.content.strip()
        if remote == local_pem.strip():
            result["ok"] = True
            result["reason"] = "match"
        else:
            result["reason"] = "wrong_content"
    except Exception as exc:
        logger.warning("Test failed: %s", exc)
        result["reason"] = "unreachable"
        result["error"] = str(exc)
    return JSONResponse(result)


@app.get("/api/qr")
async def api_qr(payload: str | None = None) -> StreamingResponse:
    """Return a PNG QR code for the given payload (defaults to the public URL)."""
    if not payload:
        payload = _compute_public_url(PUBLIC_DOMAIN) or "https://tesla.com"

    img = qrcode.make(payload)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/translations/{lang}")
async def api_translations(lang: str) -> JSONResponse:
    return JSONResponse(i18n.load_language(lang))


@app.get("/api/health", include_in_schema=False)
async def api_health() -> PlainTextResponse:
    return PlainTextResponse("ok")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _compute_public_url(domain: str) -> str:
    if not domain:
        return ""
    domain = domain.strip().rstrip("/")
    if not domain.startswith(("http://", "https://")):
        domain = f"https://{domain}"
    return f"{domain}{WELL_KNOWN_PATH}"


def _key_info_to_dict(info) -> dict:
    return {
        "exists": info.exists,
        "created_at": info.created_at,
        "fingerprint": info.fingerprint,
        "public_pem": info.public_pem,
    }
