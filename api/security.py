"""Who may call an endpoint: a dependency, the first of every route.

Every route takes exactly one of `permit_all`, `authenticated` and `roles_allowed`, first in its
`dependencies`:

    @router.post("/proposals", dependencies=[roles_allowed(Role.PROMOTER_TUTOR), JSON])
    def propose(session: DbSession, actor: CurrentUser, ...): ...

The application does not start with a route that has none, more than one, or not in first place,
also counting the dependencies of the application and of `include_router`. Routes are added only
through `api.routes.ROUTERS`: the check runs when the application is built and again when the server
starts, not for what is added while it serves.
The dependency puts the user, or None, in `request.state.user`, which `CurrentUser` reads.
"""

from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from fastapi.security import OAuth2AuthorizationCodeBearer
from sqlalchemy.orm import Session

from api.auth import AUTHORIZE_PATH, TOKEN_PATH
from api.database import DbSession
from tirocinio_smart.db import new_session
from tirocinio_smart.models import Role, User
from tirocinio_smart.services.common import accounts as accounts_services


class ConfigurationError(Exception):
    """A route that does not say correctly who may call it."""


# Reads nothing that matters: it declares in the OpenAPI schema that the route takes a token.
_documented = OAuth2AuthorizationCodeBearer(
    authorizationUrl=AUTHORIZE_PATH, tokenUrl=TOKEN_PATH, auto_error=False
)


class Access:
    """The marker of a route: who may call it."""

    def __init__(
        self, *, public: bool = False, roles: frozenset[Role] = frozenset(), read_token: bool = True
    ) -> None:
        self.public = public  # Reached without a token.
        self.roles = roles  # Of a protected route; empty: any signed-in user.
        self.read_token = read_token  # False: the token is not even looked up.

    def check(self, request: Request, session: Session | None) -> None:
        """Raises 401 or 403, or records the user of the request."""
        user = None
        if self.read_token and session is not None:
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            token = token.strip() if scheme.lower() == "bearer" else ""
            if token:
                user = accounts_services.user_for_access_token(session, token)
                session.commit()  # Gives the connection back while the request goes on.
        if not self.public:
            if user is None:
                raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})
            if self.roles and user.role not in self.roles:
                raise HTTPException(403)
        request.state.user = user
        request.state.access_checked = True


class _SignedIn(Access):
    def __call__(
        self,
        request: Request,
        session: DbSession,
        _token: Annotated[str | None, Depends(_documented)] = None,
    ) -> None:
        self.check(request, session)


class _AnyoneKnown(Access):
    def __call__(self, request: Request, session: DbSession) -> None:
        self.check(request, session)


class _Anyone(Access):
    # `async`, so that the probes answer also when every thread is busy.
    async def __call__(self, request: Request) -> None:
        self.check(request, None)


def roles_allowed(*roles: Role) -> Any:
    """Only a signed-in user with one of these roles: the others get 403."""
    if not roles or not all(isinstance(role, Role) for role in roles):
        raise ConfigurationError("roles_allowed takes one or more roles")
    return Depends(_SignedIn(roles=frozenset(roles)))


def authenticated() -> Any:
    """Any signed-in user, whatever the role."""
    return Depends(_SignedIn())


def permit_all(*, read_token: bool = True) -> Any:
    """Anyone, with or without a token. With `read_token=False` the token is ignored."""
    if read_token:
        return Depends(_AnyoneKnown(public=True))
    return Depends(_Anyone(public=True, read_token=False))


async def _current_user(request: Request) -> User | None:
    return request.state.user


# The user of a protected route.
CurrentUser = Annotated[User, Depends(_current_user)]
# The user of a public route, who may not be there.
OptionalUser = Annotated[User | None, Depends(_current_user)]


def access_of(route: Any) -> Access | None:
    """The marker of a route, if it is where it must be: the first of its dependencies."""
    if not isinstance(route, APIRoute) or not route.dependant.dependencies:
        return None
    call = route.dependant.dependencies[0].call
    return call if isinstance(call, Access) else None


def refusal(request: Request) -> HTTPException | None:
    """For the errors FastAPI raises before the dependencies, while it reads the body: the access
    of the route comes first also then. None if the request may go on to its error."""
    if getattr(request.state, "access_checked", False):
        return None
    access = access_of(request.scope.get("route"))
    if access is None:
        return None
    try:
        with new_session() as session:
            access.check(request, session)
    except HTTPException as error:
        return error
    return None


def _markers(dependant: Dependant) -> int:
    return isinstance(dependant.call, Access) + sum(map(_markers, dependant.dependencies))


def _is_declared(route: RouteContext) -> bool:
    """One marker, which is the first dependency of the route and also the first that runs."""
    access = access_of(route.original_route)
    if access is None:
        return False
    # The effective dependant has also the dependencies of the application and of the inclusion
    # of routers, which run before those of the route.
    first = route.dependant.dependencies[0].call
    return first is access and _markers(route.dependant) == 1


def check_access_declarations(app: FastAPI, exempt: frozenset[str]) -> None:
    """Every route of the application says who may call it, except the exempt paths. Mounts,
    WebSocket routes and the frontend routes of FastAPI cannot, so there must be none."""
    # Kept apart from the other routes, and listed only by a private method: should a new
    # FastAPI drop it, the application does not start.
    if any(app.router._iter_low_priority_routes()):
        raise ConfigurationError("app.frontend() serves files without any access check")
    wrong = [
        f"{','.join(sorted(route.methods or []))} {route.path}"
        for route in iter_route_contexts(app.routes)
        if route.path not in exempt and not _is_declared(route)
    ]
    if wrong:
        raise ConfigurationError(
            "Routes without exactly one of permit_all, authenticated or roles_allowed as the "
            f"first dependency: {'; '.join(wrong)}"
        )
