"""The FastAPI application: middleware, routers and error handlers."""

import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from config import settings
from tirocinio_smart.db import NotFound
from tirocinio_smart.models import Role
from tirocinio_smart.rules import RuleViolation
from tirocinio_smart.services.common.accounts import TooManyAttempts, WeakPassword

from .access_log import redact_access_log
from .auth import OriginMiddleware
from .errors import RULE_ERRORS, ApiError, http_problem, problem
from .routes import ROUTERS
from .security import check_access_declarations, refusal

logger = logging.getLogger(__name__)

MAX_BODY_SIZE = 64 * 1024
OPENAPI_PATH = "/api/openapi.json"
SECURITY_HEADERS = {
    "Cache-Control": "no-store",  # The answers have personal data and tokens.
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


class SecurityHeadersMiddleware:
    """Adds the security headers, and answers as the API does to the unexpected errors."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception as error:
            # Only the type: messages and tracebacks can hold personal data.
            logger.error("Unexpected error: %s", type(error).__name__)
            if started:
                raise
            await http_problem(500)(scope, receive, send_with_headers)


# A name or an IPv6 address in brackets, with an optional port.
_HOST = re.compile(r"([a-z0-9.-]+|\[[a-f0-9]*:[a-f0-9.:]+\])(?::([0-9]+))?")


def is_allowed_host(host: str) -> bool:
    """Whether the Host header names one of ALLOWED_HOSTS, ignoring case, port and a trailing dot.
    The wildcards `*` and `.example.org` count in development only."""
    found = _HOST.fullmatch(host.lower())
    if not found:
        return False
    name = found[1].removesuffix(".")
    for allowed in (entry.lower() for entry in settings.ALLOWED_HOSTS):
        if name == allowed:
            return True
        if settings.DEBUG and (
            allowed == "*"
            or (allowed.startswith(".") and (name.endswith(allowed) or name == allowed[1:]))
        ):
            return True
    return False


class AllowedHostMiddleware:
    """Refuses the names that are not in ALLOWED_HOSTS, before any routing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not is_allowed_host(Headers(scope=scope).get("host", "")):
            await http_problem(400)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class BodySizeMiddleware:
    """Refuses a body larger than MAX_BODY_SIZE, declared or received. FastAPI's `max_body_size`
    would answer in plain text and without the security headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = Headers(scope=scope).get("content-length", "")
        if length.isdecimal() and int(length) > MAX_BODY_SIZE:
            await http_problem(413)(scope, receive, send)
            return
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY_SIZE:
                raise HTTPException(413)  # Answered by the handler of the HTTP errors.
            return message

        await self.app(scope, limited_receive, send)


def _field_of(error: dict[str, Any]) -> str:
    # For a body that is not JSON, the location is a position: no field.
    if error["type"] == "json_invalid":
        return ""
    # The role chooses the shape of a new user: missing or unknown.
    if error["type"].startswith("union_tag"):
        return "role"
    where, *path = error["loc"]
    # A repeated query parameter is named without the position of the value.
    if where == "query":
        path = path[:1]
    # The errors of a shape chosen by the role start with it.
    elif path and path[0] in tuple(Role):
        path = path[1:]
    return ".".join(str(part) for part in path)


def _http_error(error: HTTPException) -> JSONResponse:
    return http_problem(error.status_code, dict(error.headers) if error.headers else None)


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    def api_error(_request: Request, error: ApiError) -> JSONResponse:
        return problem(error.status, error.code, error.detail, headers=error.headers)

    @app.exception_handler(NotFound)
    def not_found(_request: Request, _error: NotFound) -> JSONResponse:
        return http_problem(404)

    @app.exception_handler(RuleViolation)
    def rule_violation(_request: Request, error: RuleViolation) -> JSONResponse:
        status, detail = RULE_ERRORS.get(error.code, (422, "Dati non validi"))
        errors = [{"field": error.field, "code": error.field_code}] if error.field else None
        if error.limit is not None:
            detail = detail.format(limit=error.limit)
            if error.limit == 1:
                detail = detail.replace("1 ore", "1 ora")
        return problem(status, error.code, detail, errors=errors, limit=error.limit)

    @app.exception_handler(WeakPassword)
    def weak_password(_request: Request, error: WeakPassword) -> JSONResponse:
        errors = [{"field": error.field, "code": code.upper()} for code in error.codes]
        return problem(422, "VALIDATION_ERROR", "Dati non validi", errors=errors)

    @app.exception_handler(TooManyAttempts)
    def too_many_attempts(_request: Request, error: TooManyAttempts) -> JSONResponse:
        return problem(
            429,
            "TOO_MANY_REQUESTS",
            "Troppi tentativi. Riprova più tardi.",
            headers={"Retry-After": str(error.retry_after)},
        )

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # A body that is not JSON is refused before the dependencies: 401 and 403 come first.
        if refused := refusal(request):
            return _http_error(refused)
        # Only field names and error types: the received values may be passwords or tokens.
        errors = [
            {"field": _field_of(item), "code": item["type"].upper()} for item in error.errors()
        ]
        return problem(422, "VALIDATION_ERROR", "Dati non validi", errors=errors)

    @app.exception_handler(HTTPException)
    def http_error(request: Request, error: HTTPException) -> JSONResponse:
        # A body that cannot be read, or too large, fails before the dependencies too.
        if error.status_code in (400, 413):
            error = refusal(request) or error
        return _http_error(error)


def create_app() -> FastAPI:
    # The schema of the API is for developers only.
    openapi_url = OPENAPI_PATH if settings.DEBUG else None
    # The OpenAPI schema is the only public path that is not an endpoint of ours.
    exempt = frozenset({openapi_url} if openapi_url else ())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Again when the server starts: for a route added after `create_app`.
        check_access_declarations(app, exempt)
        yield

    app = FastAPI(
        title="Tirocinio Smart",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=openapi_url,
    )
    for router in ROUTERS:
        app.include_router(router)
    check_access_declarations(app, exempt)
    redact_access_log(ROUTERS)
    _register_error_handlers(app)

    # The last added comes first.
    app.add_middleware(OriginMiddleware)
    app.add_middleware(BodySizeMiddleware)
    app.add_middleware(AllowedHostMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    return app
