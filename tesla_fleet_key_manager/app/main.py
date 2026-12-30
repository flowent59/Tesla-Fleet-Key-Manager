"""
Tesla Fleet Key Manager — FastAPI application (UI + Ingress).

Dashboard served on port 8100, reachable only through Home Assistant Ingress
(see ``ingress.py``). It is never published on the host nor meant to sit
behind a public reverse proxy. The public Tesla well-known endpoint is served
exclusively by ``public_server.py`` on port 8099.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import qrcode
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

import diagnostic
import domain_check
import i18n
import journal
import keys as keys_module
import monitoring
import mqtt
import pairing
import preferences
import report
import security
import tesla_registration
from constants import VERSION, WELL_KNOWN_PATH
from ingress import IngressOnlyMiddleware
from security import BodySizeLimitMiddleware

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_LEVEL = os.environ.get("LOG_LEVEL", "info").upper()
journal.setup(getattr(logging, LOG_LEVEL if LOG_LEVEL != "TRACE" else "DEBUG", logging.INFO))
logger = logging.getLogger("tesla_fleet")

# ---------------------------------------------------------------------------
# Paths / config
# ---------------------------------------------------------------------------
APP_DIR = Path(__file__).parent
STATIC_DIR = APP_DIR / "static"
TEMPLATES_DIR = APP_DIR / "templates"
PROXY_EXAMPLES_DIR = APP_DIR / "proxy_examples"

# Reverse-proxy snippets shown in the dashboard. They are the very files the CI
# smoke test runs through real Nginx, Caddy, Traefik and cloudflared.
PROXY_EXAMPLE_FILES = {
    "nginx": "nginx.conf",
    "caddy": "Caddyfile",
    "traefik": "traefik.yml",
    "cloudflared": "cloudflared.yml",
}
PROXY_EXAMPLES = {
    name: (PROXY_EXAMPLES_DIR / filename).read_text(encoding="utf-8").rstrip("\n")
    for name, filename in PROXY_EXAMPLE_FILES.items()
}

PUBLIC_DOMAIN = os.environ.get("PUBLIC_DOMAIN", "").strip()
LANGUAGE = os.environ.get("LANGUAGE", "auto").strip().lower()
DEBUG = os.environ.get("DEBUG", "false").lower() == "true"


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
def _log_start(info: keys_module.KeyInfo) -> None:
    """Say in plain words where the installation stands."""
    if info.state == keys_module.STATE_OK:
        logger.info("Key: %s", journal.text(
            "read from Home Assistant" if info.source == keys_module.SOURCE_HOME_ASSISTANT
            else "standalone key of the app"))
    elif info.state == keys_module.STATE_MISSING:
        logger.info("Key: %s", journal.text(
            "none yet (Home Assistant creates it with the Tesla Fleet integration)"))
    else:
        logger.warning("Key: %s", journal.text(
            "needs attention, open the app's page (%s)") % info.state)
    domain = effective_domain()
    logger.info("Public domain: %s", domain or journal.text(
        "not set yet (save it in the app's page)"))


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Any exception here makes uvicorn exit non-zero: run.sh then stops the
    # add-on instead of serving a dashboard that cannot reach its key store.
    keys_module.ensure_data_dir()
    info = keys_module.startup_check()
    _log_start(info)
    monitor.load()
    bridge.load()
    tasks = [asyncio.create_task(monitor.run_forever()),
             asyncio.create_task(bridge.run_forever())]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    logger.info("Dashboard stopped")


app = FastAPI(
    title="Tesla Fleet Key Manager",
    description="Tesla Fleet setup made simple",
    version=VERSION,
    # No Swagger/ReDoc pages: they load third-party scripts, which the CSP
    # forbids. With the debug option only the raw OpenAPI schema is served.
    docs_url=None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if DEBUG else None,
    lifespan=lifespan,
)

# No CORS middleware: the UI and its API share the Ingress origin, so no
# cross-origin access is needed or allowed.
# Middlewares run outermost-last-added: security headers, error ids, Ingress
# check, then the body size limit (outsiders are refused before any read).
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(IngressOnlyMiddleware)
security.harden(app, security.DASHBOARD_HEADERS, json_errors=True,
                cacheable_prefixes=("/static/",))

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))




# ===========================================================================
# Home Assistant ingress — dashboard UI
# ===========================================================================
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard(request: Request) -> HTMLResponse:
    prefs = preferences.load()
    lang = i18n.resolve_language(
        prefs.language or LANGUAGE, request.headers.get("accept-language")
    )
    translations = i18n.load_language(lang)
    key_info = keys_module.read_key_info()

    domain = effective_domain(prefs)
    public_url = _compute_public_url(domain)
    snapshot = await monitor.snapshot()
    steps_done = prefs.steps_done(domain, key_info.fingerprint)

    context = {
        "t": translations,
        "lang": lang,
        "available_langs": i18n.available_languages(),
        "key": key_info,
        "key_json": _key_info_to_dict(key_info),
        "public_domain": domain,
        "saved_domain": prefs.domain,
        "public_url": public_url,
        "dns_server": prefs.dns_server,
        "steps_done": steps_done,
        # Published (or as far as this network can tell) and paired: the setup is folded.
        "setup_done": "pair" in steps_done
        and bool(snapshot["last_ok_at"] or snapshot["inconclusive"]),
        "well_known_path": WELL_KNOWN_PATH,
        "proxy_examples": PROXY_EXAMPLES,
        "version": VERSION,
    }
    # Content-Security-Policy and the other headers: security.DASHBOARD_HEADERS.
    return templates.TemplateResponse(request, "dashboard.html", context)


# ===========================================================================
# REST API (consumed by the frontend JS)
# ===========================================================================
@app.get("/api/status")
async def api_status() -> JSONResponse:
    key_info = keys_module.read_key_info()
    prefs = preferences.load()
    domain = effective_domain(prefs)
    return JSONResponse(
        {
            "addon": {"running": True, "version": VERSION, "debug": DEBUG},
            "key": _key_info_to_dict(key_info),
            "domain": domain,
            "public_url": _compute_public_url(domain),
            "steps_done": prefs.steps_done(domain, key_info.fingerprint),
            "well_known_path": WELL_KNOWN_PATH,
        }
    )


class KeySourceUpdate(BaseModel):
    mode: str = Field(max_length=32)
    expected_ha_fingerprint: str | None = None
    expected_standalone_fingerprint: str | None = None
    expected_standalone_state: str | None = None


@app.put("/api/key/source")
def api_set_key_source(payload: KeySourceUpdate) -> JSONResponse:
    try:
        expected = None
        if payload.expected_standalone_state is not None:
            expected = (
                payload.expected_ha_fingerprint,
                payload.expected_standalone_fingerprint,
                payload.expected_standalone_state,
            )
        info = keys_module.set_source_mode(payload.mode, expected=expected)
    except keys_module.KeyStoreError as err:
        if err.reason == "source_changed":
            return JSONResponse(
                {"ok": False, "reason": err.reason,
                 "key": _key_info_to_dict(keys_module.read_key_info())},
                status_code=409,
            )
        return JSONResponse({"ok": False, "reason": err.reason}, status_code=400)
    return JSONResponse(_key_info_to_dict(info))


@app.post("/api/key/acknowledge-ha-change")
def api_acknowledge_ha_change() -> JSONResponse:
    return JSONResponse(_key_info_to_dict(keys_module.acknowledge_ha_key_change()))


# Key operations are plain `def` endpoints: they may wait on the key-store
# lock and fsync, so FastAPI runs them in its thread pool.
@app.post("/api/key/generate")
def api_generate_key() -> JSONResponse:
    try:
        info = keys_module.generate_keypair(force=False)
    except keys_module.KeyStoreError as err:
        # Existing but unhealthy key material is never overwritten implicitly.
        return _key_state_conflict(err)
    return JSONResponse(_key_info_to_dict(info))


class KeyConfirmation(BaseModel):
    # Fingerprint of the key being replaced (or restored): proves the caller
    # saw the key it is about to change. See keys.confirmation_token().
    confirm: str = Field(min_length=1, max_length=64)


@app.post("/api/key/regenerate")
def api_regenerate_key(payload: KeyConfirmation) -> JSONResponse:
    """Rotate the key pair: always backed up first, never without confirmation."""
    try:
        info, backup = keys_module.rotate_keypair(payload.confirm)
    except keys_module.KeyStoreError as err:
        return _key_state_conflict(err)
    return JSONResponse({**_key_info_to_dict(info), "backup": _backup_to_dict(backup)})


class KeyImport(BaseModel):
    # PEM text read by the browser from the files the user picked. It only
    # lives in this request: never logged, never echoed (422 bodies list field
    # names only, see security.py), never returned.
    private_pem: str = Field(min_length=1, max_length=keys_module.MAX_IMPORT_BYTES)
    public_pem: str | None = Field(default=None, max_length=keys_module.MAX_IMPORT_BYTES)
    # confirmation_token() of the key being replaced; not needed without a key.
    confirm: str | None = Field(default=None, max_length=64)


@app.post("/api/key/import")
def api_import_key(payload: KeyImport) -> JSONResponse:
    """Replace the key pair by an existing one (after confirmation and backup)."""
    try:
        info, backup, changed = keys_module.import_keypair(
            payload.private_pem.encode("utf-8"),
            payload.public_pem.encode("utf-8") if payload.public_pem is not None else None,
            payload.confirm,
        )
    except keys_module.KeyImportError as err:
        return JSONResponse(
            {"ok": False, "reason": err.reason, "problem": err.problem}, status_code=400
        )
    except keys_module.KeyStoreError as err:
        return _key_state_conflict(err)
    return JSONResponse(
        {**_key_info_to_dict(info), "changed": changed, "backup": _backup_to_dict(backup)}
    )


@app.get("/api/key/backups")
def api_list_backups() -> JSONResponse:
    backups = keys_module.list_backups()
    return JSONResponse(
        {"backups": [_backup_to_dict(b) for b in backups], "max": keys_module.MAX_BACKUPS}
    )


@app.post("/api/key/backups")
def api_create_backup() -> JSONResponse:
    try:
        backup = keys_module.create_backup("manual")
    except keys_module.KeyStoreError as err:
        return _key_state_conflict(err)
    if backup is None:
        return JSONResponse({"ok": False, "reason": "missing"}, status_code=409)
    return JSONResponse({"ok": True, "backup": _backup_to_dict(backup)})


@app.post("/api/key/backups/{backup_id}/restore")
def api_restore_backup(backup_id: str, payload: KeyConfirmation) -> JSONResponse:
    try:
        info, safety = keys_module.restore_backup(backup_id, payload.confirm)
    except keys_module.KeyStoreError as err:
        if err.reason == "backup_not_found":
            return JSONResponse({"ok": False, "reason": err.reason}, status_code=404)
        return _key_state_conflict(err)
    return JSONResponse({**_key_info_to_dict(info), "backup": _backup_to_dict(safety)})


@app.post("/api/key/repair")
def api_repair_key() -> JSONResponse:
    """Rebuild public.pem from the existing private key (no rotation)."""
    try:
        info = keys_module.repair_public_key()
    except keys_module.KeyStoreError as err:
        return _key_state_conflict(err)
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


class PublicUrlTest(BaseModel):
    domain: str | None = Field(default=None, max_length=domain_check.MAX_INPUT_LENGTH)


@app.post("/api/test")
async def api_test(payload: PublicUrlTest) -> JSONResponse:
    """Fetch the public URL and verify it returns the exact public key.

    The domain typed in the dashboard is accepted (it may not be saved in the
    add-on options yet), but only after the SSRF checks in ``domain_check``.
    """
    domain = (payload.domain or effective_domain() or "").strip()
    if not domain:
        return JSONResponse({"ok": False, "reason": "no_domain"}, status_code=400)

    local_pem = keys_module.read_public_pem_bytes()
    if not local_pem:
        return JSONResponse({"ok": False, "reason": "no_key"}, status_code=400)

    result = await domain_check.check_public_key(domain, local_pem)
    status_code = 400 if result.reason in ("invalid_domain", "forbidden_address") else 200
    return JSONResponse(result.as_dict(), status_code=status_code)


@app.post("/api/diagnostic")
async def api_diagnostic(payload: PublicUrlTest) -> JSONResponse:
    """Step-by-step check of the key publication (see diagnostic.py and its limits)."""
    domain = (payload.domain or effective_domain() or "").strip()
    if not domain:
        return JSONResponse({"ok": False, "reason": "no_domain"}, status_code=400)
    info, public_pem = keys_module.read_key_snapshot()
    try:
        result = await diagnostic.run(
            domain, info, public_pem, preferences.load().dns_server)
    except diagnostic.DiagnosticBusy:
        return JSONResponse({"ok": False, "reason": "busy"}, status_code=429)
    await monitor.record(domain, result)
    return JSONResponse(result)


@app.get("/api/monitoring")
async def api_monitoring() -> JSONResponse:
    """State and history of the automatic checks (see monitoring.py)."""
    return JSONResponse({**await monitor.snapshot(), "mqtt": bridge.status})


@app.post("/api/monitoring/check")
async def api_monitoring_check() -> JSONResponse:
    reason = await monitor.check_now()
    if reason:
        return JSONResponse({"ok": False, "reason": reason}, status_code=409)
    return JSONResponse({"ok": True, **await monitor.snapshot(), "mqtt": bridge.status})


@app.get("/api/report")
async def api_report() -> PlainTextResponse:
    """Anonymous report for a GitHub issue (see report.py for what it leaves out)."""
    prefs = await asyncio.to_thread(preferences.load)
    info, _pem = await asyncio.to_thread(keys_module.read_key_snapshot)
    return PlainTextResponse(report.build(
        info, await monitor.snapshot(), mqtt=bridge.status,
        domain_source="saved in the dashboard" if prefs.domain
        else "app option" if PUBLIC_DOMAIN else "none",
        language=prefs.language or LANGUAGE, custom_dns=bool(prefs.dns_server)))


class RegistrationCheck(BaseModel):
    domain: str | None = Field(default=None, max_length=domain_check.MAX_INPUT_LENGTH)
    region: str = Field(max_length=8)
    # Partner authentication token pasted by the user: used for one request to
    # Tesla, never stored, logged or returned (422 bodies list field names only).
    token: str = Field(min_length=1, max_length=tesla_registration.MAX_TOKEN_LENGTH)


@app.post("/api/tesla/registration")
async def api_tesla_registration(payload: RegistrationCheck) -> JSONResponse:
    """Optional: compare the key Tesla has registered for the domain with ours."""
    try:
        domain = domain_check.normalize_domain(payload.domain or effective_domain() or "")
    except domain_check.DomainCheckError:
        return JSONResponse({"ok": False, "reason": "invalid_domain"}, status_code=400)
    local_pem = keys_module.read_public_pem_bytes()
    if not local_pem:
        return JSONResponse({"ok": False, "reason": "no_key"}, status_code=400)
    try:
        result = await tesla_registration.check_registration(
            domain, payload.region, payload.token, local_pem
        )
    except tesla_registration.RegistrationCheckBusy:
        return JSONResponse({"ok": False, "reason": "busy"}, status_code=429)
    logger.info("Tesla registration check for %s (%s): %s", domain, result.region, result.code)
    return JSONResponse(result.as_dict())


def _qr_png(text: str) -> StreamingResponse:
    img = qrcode.make(text)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


def _pairing_or_error(vin: str | None) -> tuple[str | None, JSONResponse | None]:
    try:
        return pairing.pairing_link(effective_domain(), vin), None
    except pairing.PairingError as err:
        return None, JSONResponse({"ok": False, "reason": err.reason}, status_code=400)


@app.get("/api/pairing")
async def api_pairing(vin: str | None = Query(default=None, max_length=32)) -> JSONResponse:
    """Tesla app pairing link for the saved/configured domain (see pairing.py)."""
    link, error = _pairing_or_error(vin)
    if error:
        return error
    return JSONResponse({"ok": True, "link": link, "domain": effective_domain(),
                         "vin": pairing.normalize_vin(vin)})


@app.get("/api/qr/pairing", response_model=None)
async def api_qr_pairing(
    vin: str | None = Query(default=None, max_length=32),
) -> StreamingResponse | JSONResponse:
    """QR code of the pairing link: built by the server only, never free text."""
    link, error = _pairing_or_error(vin)
    return error or _qr_png(link)


class PreferencesUpdate(BaseModel):
    # None = unchanged; "" = back to the add-on option / automatic language.
    domain: str | None = Field(default=None, max_length=domain_check.MAX_INPUT_LENGTH)
    language: str | None = Field(default=None, max_length=8)
    dns_server: str | None = Field(default=None, max_length=64)


class StepUpdate(BaseModel):
    done: bool


def _preferences_to_dict(prefs: preferences.Preferences) -> dict:
    return {
        "domain": prefs.domain,
        "language": prefs.language,
        "dns_server": prefs.dns_server,
        "option_domain": PUBLIC_DOMAIN,
        "effective_domain": effective_domain(prefs),
        "public_url": _compute_public_url(effective_domain(prefs)),
    }


@app.get("/api/preferences")
def api_get_preferences() -> JSONResponse:
    return JSONResponse(_preferences_to_dict(preferences.load()))


@app.put("/api/preferences")
async def api_put_preferences(payload: PreferencesUpdate) -> JSONResponse:
    try:
        prefs = await asyncio.to_thread(
            preferences.update, domain=payload.domain, language=payload.language,
            dns_server=payload.dns_server)
    except preferences.PreferenceError as err:
        return JSONResponse({"ok": False, "reason": err.reason}, status_code=400)
    bridge.notify()  # names of the entities, state of the new domain
    return JSONResponse(_preferences_to_dict(prefs))


@app.put("/api/steps/{step}")
def api_put_step(step: str, payload: StepUpdate) -> JSONResponse:
    """Tick a setup step that the app cannot check by itself."""
    fingerprint = keys_module.read_key_info().fingerprint
    domain = effective_domain()
    try:
        prefs = preferences.set_step(step, payload.done, domain, fingerprint)
    except preferences.PreferenceError as err:
        return JSONResponse({"ok": False, "reason": err.reason}, status_code=400)
    return JSONResponse({"ok": True, "steps_done": prefs.steps_done(domain, fingerprint)})


@app.get("/api/translations/{lang}")
async def api_translations(lang: str) -> JSONResponse:
    return JSONResponse(i18n.load_language(lang))


@app.get("/api/health", include_in_schema=False)
async def api_health() -> PlainTextResponse:
    return PlainTextResponse("ok")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def effective_domain(prefs: preferences.Preferences | None = None) -> str:
    """Domain saved in the dashboard, else the public_domain option."""
    prefs = prefs if prefs is not None else preferences.load()
    return prefs.domain or PUBLIC_DOMAIN


monitor = monitoring.Monitor(
    effective_domain, monitoring.parse_interval(os.environ.get("MONITORING_INTERVAL")))
# "auto" follows the browser, which MQTT does not have: English.
bridge = mqtt.Bridge(monitor, lambda: i18n.resolve_language(
    preferences.load().language or LANGUAGE, None))
monitor.on_change = bridge.notify


def _compute_public_url(domain: str) -> str:
    if not domain:
        return ""
    domain = domain.strip().rstrip("/")
    if not domain.startswith(("http://", "https://")):
        domain = f"https://{domain}"
    return f"{domain}{WELL_KNOWN_PATH}"


def _key_info_to_dict(info: keys_module.KeyInfo) -> dict:
    return {
        "exists": info.exists,
        "state": info.state,
        "repairable": info.repairable,
        "problem": info.problem,
        "created_at": info.created_at,
        "fingerprint": info.fingerprint,
        "public_pem": info.public_pem,
        "confirm_token": keys_module.confirmation_token(info),
        "source": info.source,
        "source_path": info.source_path,
        "source_mode": info.source_mode,
        "ha_state": info.ha_state,
        "ha_fingerprint": info.ha_fingerprint,
        "ha_changed": info.ha_changed,
        "standalone_fingerprint": info.standalone_fingerprint,
        "standalone_state": info.standalone_state,
        "has_source_conflict": info.has_source_conflict,
        "source_selected_at": info.source_selected_at,
    }


def _backup_to_dict(backup: keys_module.BackupInfo | None) -> dict | None:
    if backup is None:
        return None
    return {
        "id": backup.id,
        "fingerprint": backup.fingerprint,
        "state": backup.state,
        "key_created_at": backup.key_created_at,
        "backed_up_at": backup.backed_up_at,
        "reason": backup.reason,
        "valid": backup.valid,
    }


def _key_state_conflict(err: keys_module.KeyStoreError) -> JSONResponse:
    info = keys_module.read_key_info()
    return JSONResponse(
        {"ok": False, "reason": err.reason, "key": _key_info_to_dict(info)}, status_code=409
    )
