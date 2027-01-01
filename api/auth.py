"""The interceptor that requires an access token for every request, and the sign-in cookie."""

from collections.abc import Callable, Set
from functools import wraps

from django.conf import settings
from django.db import close_old_connections
from fastapi.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from tirocinio.models import User
from tirocinio.services.common import accounts as accounts_services

from .errors import http_problem, problem

LOGIN_PATH = "/api/auth/login"
LOGOUT_PATH = "/api/auth/logout"
AUTHORIZE_PATH = "/api/oauth/authorize"
TOKEN_PATH = "/api/oauth/token"  # noqa: S105
REVOKE_PATH = "/api/oauth/revoke_token"
FIRST_PASSWORD_PATH = "/api/auth/first-password"  # noqa: S105
# Outside /api, the only prefix the ingress forwards here: the probes stay inside the cluster.
LIVE_PATH = "/health/live"
READY_PATH = "/health/ready"

# Any other request needs a token, even for a path that does not exist.
PUBLIC = frozenset(
    {
        ("POST", LOGIN_PATH),
        ("POST", LOGOUT_PATH),
        ("GET", AUTHORIZE_PATH),
        ("POST", TOKEN_PATH),
        ("POST", REVOKE_PATH),
        ("POST", FIRST_PASSWORD_PATH),
        ("GET", LIVE_PATH),
        ("GET", READY_PATH),
    }
)
# The probes: public, and they do not even look at a token, which would be searched in the
# database: `live` must answer when the database does not.
TOKENLESS = frozenset({("GET", LIVE_PATH), ("GET", READY_PATH)})
# They act on the sign-in cookie, which the browser sends by itself: the origin must be declared.
ORIGIN_REQUIRED = frozenset(
    {("POST", LOGIN_PATH), ("POST", LOGOUT_PATH), ("POST", FIRST_PASSWORD_PATH)}
)

# With the prefix, browsers only accept it from this host and with HTTPS.
COOKIE = "__Host-tirocinio_login" if settings.LOGIN_COOKIE_SECURE else "tirocinio_login"


def with_connection[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """Closes the connection to the database when the function ends, as Django does by itself only
    for the requests it serves. Connections belong to a thread, so it must run in the same one."""

    @wraps(function)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        close_old_connections()
        try:
            return function(*args, **kwargs)
        finally:
            close_old_connections()

    return wrapper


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


@with_connection
def _find_user(token: str) -> User | None:
    return accounts_services.user_for_access_token(token)


def _is_allowed_origin(scope: Scope, headers: Headers) -> bool:
    origin = headers["origin"]
    return (
        origin == f"{scope.get('scheme', 'http')}://{headers.get('host')}"
        or origin in settings.CSRF_TRUSTED_ORIGINS
    )


class AuthMiddleware:
    """Lets through only the public requests and those with a valid access token in the
    Authorization header. It puts the user, or None, in `request.state`."""

    def __init__(self, app: ASGIApp, public: Set[tuple[str, str]] = PUBLIC) -> None:
        self.app = app
        self.public = public

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            # There are no WebSockets: whoever adds them must also authenticate them.
            await send({"type": "websocket.close", "code": 1008})
            return

        headers = Headers(scope=scope)
        request = (scope["method"], scope["path"])
        # Against CSRF: in these requests a browser always declares the origin.
        if scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            if "origin" in headers:
                forbidden = not _is_allowed_origin(scope, headers)
            else:
                forbidden = request in ORIGIN_REQUIRED
            if forbidden:
                response = problem(403, "CSRF_FAILED", "Origine della richiesta non consentita")
                await response(scope, receive, send)
                return

        scheme, _, token = headers.get("authorization", "").partition(" ")
        bearer = scheme.lower() == "bearer" and request not in TOKENLESS
        token = token.strip() if bearer else ""
        user = await run_in_threadpool(_find_user, token) if token else None
        if user is None and request not in self.public:
            response = http_problem(401, headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        scope["state"] = {**scope.get("state", {}), "user": user}
        await self.app(scope, receive, send)
