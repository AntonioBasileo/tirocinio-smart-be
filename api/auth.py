"""The interceptor that decides who may call each route (api.security), and the sign-in
cookie."""

from collections.abc import Callable
from functools import wraps

from django.conf import settings
from django.db import close_old_connections
from fastapi.concurrency import run_in_threadpool
from starlette._utils import get_route_path
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from tirocinio_smart.models import User
from tirocinio_smart.services.common import accounts as accounts_services

from .errors import http_problem, problem
from .security import CHECKED_ROUTE, Access, access_of, find_route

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
    """The only check of tokens and roles. It lets through what the route of the request declares
    (api.security): everything for `permit_all`, otherwise a valid access token in the
    Authorization header and, for `roles_allowed`, one of those roles. A route without a
    declaration is closed, and a path of no route asks for a token before answering 404 or 405.
    It puts the user, or None, in `request.state`."""

    def __init__(self, app: ASGIApp, exempt: frozenset[str] = frozenset()) -> None:
        self.app = app
        self.exempt = exempt  # Public paths that are not endpoints of ours: the OpenAPI schema.

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            # There are no WebSockets: whoever adds them must also authenticate them.
            await send({"type": "websocket.close", "code": 1008})
            return

        headers = Headers(scope=scope)
        path = get_route_path(scope)  # The one the router matches.
        # Against CSRF: in these requests a browser always declares the origin.
        if scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            if "origin" in headers:
                forbidden = not _is_allowed_origin(scope, headers)
            else:
                forbidden = (scope["method"], path) in ORIGIN_REQUIRED
            if forbidden:
                response = problem(403, "CSRF_FAILED", "Origine della richiesta non consentita")
                await response(scope, receive, send)
                return

        route = find_route(scope)
        if route is None:
            access = None
        elif path in self.exempt:
            access = Access(public=scope["method"] == "GET")
        else:
            access = access_of(route)

        scheme, _, token = headers.get("authorization", "").partition(" ")
        bearer = scheme.lower() == "bearer" and (access is None or access.read_token)
        token = token.strip() if bearer else ""
        user = await run_in_threadpool(_find_user, token) if token else None
        if access is None or not access.public:
            if user is None:
                response = http_problem(401, headers={"WWW-Authenticate": "Bearer"})
            # No route: the router answers. A route nobody declared, or of other roles: closed.
            elif route is not None and (
                access is None or (access.roles and user.role not in access.roles)
            ):
                response = http_problem(403)
            else:
                response = None
            if response is not None:
                await response(scope, receive, send)
                return
        checked = route.original_route if route else None  # See SecuredRoute.
        scope["state"] = {**scope.get("state", {}), "user": user, CHECKED_ROUTE: checked}
        await self.app(scope, receive, send)
