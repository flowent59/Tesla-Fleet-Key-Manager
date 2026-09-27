"""HTTP hygiene shared by both servers: security headers, body size limit and
error responses that never reveal internal details.

* Every response carries the security headers of its server (dashboard or
  public endpoint), including error responses (403, 404, 413, 500).
* An unexpected error answers a generic message with a short diagnostic
  identifier; the same identifier is logged with the traceback, so a user can
  report it without the response revealing paths, exception text or data.
* Validation errors (422) name the invalid fields but never echo the input.
* Request bodies are capped: the API only takes a few small JSON objects.
"""
from __future__ import annotations

import logging
import secrets
from collections.abc import Mapping

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("tesla_fleet.http")

MAX_BODY_BYTES = 16 * 1024

# Dashboard (Ingress). Every script, stylesheet, image and API call comes from
# the add-on itself: no third-party code, no inline script and no inline style.
# 'self' frame ancestor: Home Assistant shows the dashboard in an iframe of the
# same origin (/api/hassio_ingress/…).
DASHBOARD_CSP = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'self'",
    )
)

DASHBOARD_HEADERS: Mapping[str, str] = {
    "Content-Security-Policy": DASHBOARD_CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}

# Public endpoint: raw PEM for Tesla (and /health). Nothing there may run or be
# framed. HSTS is left to the reverse proxy, which terminates HTTPS.
PUBLIC_HEADERS: Mapping[str, str] = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


class SecurityHeadersMiddleware:
    """Add fixed headers to every HTTP response (existing values are kept).

    Responses outside ``cacheable_prefixes`` are also marked ``no-store``: they
    carry the key state and must not be kept by a browser or a proxy.
    """

    def __init__(
        self,
        app: ASGIApp,
        headers: Mapping[str, str],
        cacheable_prefixes: tuple[str, ...] = (),
    ):
        self.app = app
        self.headers = [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in headers.items()
        ]
        self.cacheable_prefixes = cacheable_prefixes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        cacheable = any(path.startswith(p) for p in self.cacheable_prefixes)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                for name, value in self.headers:
                    if name not in present:
                        headers.append((name, value))
                if not cacheable and b"cache-control" not in present:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class BodySizeLimitMiddleware:
    """Refuse request bodies larger than ``max_bytes`` with 413.

    The body is read (up to the limit) before the application runs, so an
    oversized or endless upload never reaches a handler.
    """

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = self.max_bytes + 1
                if declared > self.max_bytes:
                    await _too_large(scope, receive, send)
                    return

        messages: list[Message] = []
        size = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                break
            size += len(message.get("body", b""))
            if size > self.max_bytes:
                await _too_large(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            if messages:
                return messages.pop(0)
            return await receive()

        await self.app(scope, replay, send)


async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
    response = JSONResponse({"ok": False, "reason": "too_large"}, status_code=413)
    await response(scope, receive, send)


class ErrorIdMiddleware:
    """Turn an unexpected exception into a generic 500 with a diagnostic id.

    The id and the traceback go to the log only (once); the response never
    contains the exception text. ``json_errors`` selects a JSON body (API) or
    plain text (public endpoint).
    """

    def __init__(self, app: ASGIApp, json_errors: bool = True):
        self.app = app
        self.json_errors = json_errors

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            error_id = new_error_id()
            logger.exception(
                "Unexpected error %s on %s %r", error_id, scope.get("method"), scope.get("path")
            )
            if started:
                # Headers already sent: nothing sensible can be added.
                return
            if self.json_errors:
                response = JSONResponse(
                    {"ok": False, "reason": "internal_error", "error_id": error_id},
                    status_code=500,
                )
            else:
                response = PlainTextResponse(f"Internal error ({error_id})", status_code=500)
            await response(scope, receive, send)


def new_error_id() -> str:
    return secrets.token_hex(4).upper()


async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default body echoes the submitted values ("input"): only the
    # location of each problem is returned here.
    fields = sorted({".".join(str(part) for part in err.get("loc", ())) for err in exc.errors()})
    return JSONResponse(
        {"ok": False, "reason": "invalid_request", "fields": fields}, status_code=422
    )


def harden(app: FastAPI, headers: Mapping[str, str], *, json_errors: bool,
           cacheable_prefixes: tuple[str, ...] = ()) -> None:
    """Install the outer middlewares and error handlers on ``app``.

    Call it after the application's own middlewares: the last middleware added
    is the outermost one, and the headers must also cover their responses.
    """
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_middleware(ErrorIdMiddleware, json_errors=json_errors)
    app.add_middleware(
        SecurityHeadersMiddleware, headers=headers, cacheable_prefixes=cacheable_prefixes
    )
