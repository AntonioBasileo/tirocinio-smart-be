"""Who may call an endpoint, declared on the endpoint itself and enforced only by AuthMiddleware.

Every endpoint takes exactly one of `permit_all`, `authenticated` and `roles_allowed`, written
*below* the decorator of its route:

    @router.post("/proposals")
    @roles_allowed(Role.PROMOTER_TUTOR)
    def propose(...): ...

The route reads the declaration when it is created, so one written above the route decorator, or
missing, leaves the route closed and keeps the application from starting.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, overload

from django.core.exceptions import ImproperlyConfigured
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from starlette._utils import get_route_path
from starlette.types import Receive, Scope, Send

from tirocinio_smart.models import Role

_ATTRIBUTE = "__access__"
# Key of the request state: the route AuthMiddleware found, whose access it has checked.
CHECKED_ROUTE = "checked_route"


@dataclass(frozen=True)
class Access:
    public: bool = False  # Reached without a token.
    roles: frozenset[Role] = frozenset()  # Of a protected endpoint; empty: any signed-in user.
    read_token: bool = True  # False: the token is not even looked up.


def _declare[F: Callable[..., Any]](endpoint: F, access: Access) -> F:
    if _ATTRIBUTE in vars(endpoint):
        raise ImproperlyConfigured(f"{endpoint.__qualname__} declares its access twice")
    setattr(endpoint, _ATTRIBUTE, access)
    return endpoint


def roles_allowed[F: Callable[..., Any]](*roles: Role) -> Callable[[F], F]:
    """Only a signed-in user with one of these roles: the others get 403."""
    if not roles or not all(isinstance(role, Role) for role in roles):
        raise ImproperlyConfigured("roles_allowed takes one or more roles")
    access = Access(roles=frozenset(roles))
    return lambda endpoint: _declare(endpoint, access)


def authenticated[F: Callable[..., Any]](endpoint: F) -> F:
    """Any signed-in user, whatever the role."""
    return _declare(endpoint, Access())


@overload
def permit_all[F: Callable[..., Any]](endpoint: F) -> F: ...
@overload
def permit_all[F: Callable[..., Any]](*, read_token: bool) -> Callable[[F], F]: ...
def permit_all(endpoint: Any = None, *, read_token: bool = True) -> Any:
    """Anyone, with or without a token. With `read_token=False` the token is ignored."""
    access = Access(public=True, read_token=read_token)
    if endpoint is None:
        return lambda function: _declare(function, access)
    return _declare(endpoint, access)


class SecuredRoute(APIRoute):
    """Keeps the access declared on the endpoint when the route is created, and runs only for the
    requests AuthMiddleware has checked against it."""

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        self.access: Access | None = vars(endpoint).get(_ATTRIBUTE)
        super().__init__(path, endpoint, **kwargs)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Should the middleware and the router ever disagree on the route, nothing runs. A
        # wrong method is left to answer 405.
        checked = scope.get("state", {}).get(CHECKED_ROUTE)
        if scope["method"] in self.methods and checked is not self:
            raise HTTPException(403)
        await super().handle(scope, receive, send)


def access_of(route: RouteContext) -> Access | None:
    return getattr(route.original_route, "access", None)


def find_route(scope: Scope) -> RouteContext | None:
    """The route the router is going to run for this request, if any: same order and same path.
    None also when only the method is wrong."""
    path = get_route_path(scope)
    for route in iter_route_contexts(scope["app"].routes):
        # A route without methods (a mount) takes them all.
        method_taken = route.methods is None or scope["method"] in route.methods
        if method_taken and route.path_regex.match(path):
            return route
    return None


def check_access_declarations(app: FastAPI, exempt: frozenset[str]) -> None:
    """Every route of the application declares who may call it, except the exempt paths. The
    frontend routes of FastAPI cannot declare it, so there must be none."""
    # Kept apart from the other routes, and listed only by a private method: should a new
    # FastAPI drop it, the application does not start.
    if any(app.router._iter_low_priority_routes()):
        raise ImproperlyConfigured("app.frontend() serves files without any access check")
    undeclared = [
        f"{','.join(sorted(route.methods or []))} {route.path}"
        for route in iter_route_contexts(app.routes)
        if route.path not in exempt and access_of(route) is None
    ]
    if undeclared:
        raise ImproperlyConfigured(
            "Routes without permit_all, authenticated or roles_allowed below the route "
            f"decorator: {'; '.join(undeclared)}"
        )
