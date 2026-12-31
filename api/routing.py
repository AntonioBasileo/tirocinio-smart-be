"""What every router shares: protection, roles and common parameters."""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.routing import APIRoute
from fastapi.security import OAuth2AuthorizationCodeBearer

from api.auth import AUTHORIZE_PATH, TOKEN_PATH, with_connection
from api.errors import ApiError
from tirocinio import models
from tirocinio.rules import RuleViolation
from tirocinio.services.common import lookups as lookups_services

# Shared by the files whose endpoints are under the register of an internship.
REGISTER = "/internships/{internship_id}/register"


class DatabaseRoute(APIRoute):
    """The endpoints must not be `async`: the ORM blocks, so they run in a thread."""

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        super().__init__(path, with_connection(endpoint), **kwargs)


# The middleware checks the token: the dependency only declares it in the documentation.
with_token = Depends(
    OAuth2AuthorizationCodeBearer(
        authorizationUrl=AUTHORIZE_PATH, tokenUrl=TOKEN_PATH, auto_error=False
    )
)


def protected_router(*dependencies: Any) -> APIRouter:
    """A router under /api. AuthMiddleware asks for a token for every path that is not public."""
    return APIRouter(
        prefix="/api", route_class=DatabaseRoute, dependencies=[with_token, *dependencies]
    )


def require_role(*roles: models.Role) -> Any:
    """The role comes first; then each operation filters by ownership and answers 404."""

    def require(request: Request) -> None:
        if request.state.user.role not in roles:
            raise HTTPException(403)

    return Depends(require)


def _require_json(request: Request) -> None:
    content_type = request.headers.get("content-type", "").partition(";")[0]
    if content_type.strip().lower() != "application/json":
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "Il corpo deve essere JSON")


def address(request: Request) -> str:
    return request.client.host if request.client else ""


JSON = Depends(_require_json)


def _page_query(
    page: Annotated[int, Query(ge=0, le=100_000)] = 0,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    q: Annotated[str, Query(max_length=100)] = "",
    sort: Annotated[str, Query(max_length=50)] = "",
) -> lookups_services.PageQuery:
    if "\x00" in q:
        raise RuleViolation("VALIDATION_ERROR", "q")
    return lookups_services.PageQuery(page, size, q, sort)


Paging = Annotated[lookups_services.PageQuery, Depends(_page_query)]
