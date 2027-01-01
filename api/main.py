"""The FastAPI application: middleware, routers and error handlers."""

import logging
from typing import Any

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.http.request import split_domain_port, validate_host
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tirocinio_smart.models import Role
from tirocinio_smart.rules import RuleViolation
from tirocinio_smart.services.common.accounts import TooManyAttempts, WeakPassword

from .access_log import redact_access_log
from .auth import AuthMiddleware
from .errors import RULE_ERRORS, ApiError, http_problem, problem
from .routes import ROUTERS
from .security import check_access_declarations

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


class AllowedHostMiddleware:
    """Refuses the names that are not in ALLOWED_HOSTS, with the rules of Django."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            domain, _port = split_domain_port(Headers(scope=scope).get("host", ""))
            if not (domain and validate_host(domain, settings.ALLOWED_HOSTS)):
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
    elif path and path[0] in Role.values:
        path = path[1:]
    return ".".join(str(part) for part in path)


def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    def api_error(_request: Request, error: ApiError) -> JSONResponse:
        return problem(error.status, error.code, error.detail, headers=error.headers)

    @app.exception_handler(ObjectDoesNotExist)
    def not_found(_request: Request, _error: ObjectDoesNotExist) -> JSONResponse:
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
    def invalid_request(_request: Request, error: RequestValidationError) -> JSONResponse:
        # Only field names and error types: the received values may be passwords or tokens.
        errors = [
            {"field": _field_of(item), "code": item["type"].upper()} for item in error.errors()
        ]
        return problem(422, "VALIDATION_ERROR", "Dati non validi", errors=errors)

    @app.exception_handler(HTTPException)
    def http_error(_request: Request, error: HTTPException) -> JSONResponse:
        return http_problem(error.status_code, dict(error.headers) if error.headers else None)


def create_app() -> FastAPI:
    # The schema of the API is for developers only.
    openapi_url = OPENAPI_PATH if settings.DEBUG else None
    app = FastAPI(
        title="Tirocinio Smart",
        docs_url=None,
        redoc_url=None,
        openapi_url=openapi_url,
    )
    for router in ROUTERS:
        app.include_router(router)
    # The OpenAPI schema is the only public path that is not an endpoint of ours.
    exempt = frozenset({openapi_url} if openapi_url else ())
    check_access_declarations(app, exempt)
    redact_access_log(ROUTERS)
    _register_error_handlers(app)

    # The last added comes first.
    app.add_middleware(AuthMiddleware, exempt=exempt)
    app.add_middleware(BodySizeMiddleware)
    app.add_middleware(AllowedHostMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    return app
