"""Public paths, the sign-in cookie, and the check of the origin against CSRF.

Who may call each route is decided by its dependencies (api.security).
"""

from starlette._utils import get_route_path
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from config import settings

from .errors import problem

LOGIN_PATH = "/api/auth/login"
LOGOUT_PATH = "/api/auth/logout"
AUTHORIZE_PATH = "/api/oauth/authorize"
TOKEN_PATH = "/api/oauth/token"  # noqa: S105
REVOKE_PATH = "/api/oauth/revoke_token"
FIRST_PASSWORD_PATH = "/api/auth/first-password"  # noqa: S105
# Outside /api, the only prefix the ingress forwards here: the probes stay inside the cluster.
LIVE_PATH = "/health/live"
READY_PATH = "/health/ready"

# They act on the sign-in cookie, which the browser sends by itself: the origin must be declared.
ORIGIN_REQUIRED = frozenset(
    {("POST", LOGIN_PATH), ("POST", LOGOUT_PATH), ("POST", FIRST_PASSWORD_PATH)}
)

# With the prefix, browsers only accept it from this host and with HTTPS.
COOKIE = "__Host-tirocinio_login" if settings.LOGIN_COOKIE_SECURE else "tirocinio_login"


def set_login_cookie(response: Response, token: str) -> None:
    """The scripts of the page cannot read it, and other sites cannot send it."""
    response.set_cookie(
        COOKIE,
        token,
        max_age=settings.LOGIN_LIFETIME_SECONDS,
        secure=settings.LOGIN_COOKIE_SECURE,
        httponly=True,
        samesite="strict",
    )


def delete_login_cookie(response: Response) -> None:
    response.delete_cookie(
        COOKIE, secure=settings.LOGIN_COOKIE_SECURE, httponly=True, samesite="strict"
    )


def _is_allowed_origin(scope: Scope, headers: Headers) -> bool:
    origin = headers["origin"]
    return (
        origin == f"{scope.get('scheme', 'http')}://{headers.get('host')}"
        or origin in settings.CSRF_TRUSTED_ORIGINS
    )


class OriginMiddleware:
    """Against CSRF: refuses the requests that change something and come from another origin.
    It also closes WebSockets, which the application does not have."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            # Whoever adds WebSockets must also authenticate them.
            await send({"type": "websocket.close", "code": 1008})
            return
        # In these requests a browser always declares the origin.
        if scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            headers = Headers(scope=scope)
            if "origin" in headers:
                forbidden = not _is_allowed_origin(scope, headers)
            else:
                forbidden = (scope["method"], get_route_path(scope)) in ORIGIN_REQUIRED
            if forbidden:
                response = problem(403, "CSRF_FAILED", "Origine della richiesta non consentita")
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
