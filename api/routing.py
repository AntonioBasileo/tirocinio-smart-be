"""What every router shares: paths and common parameters."""

from typing import Annotated

from fastapi import Depends, Query, Request

from api.errors import ApiError
from tirocinio_smart.rules import RuleViolation
from tirocinio_smart.services.common import lookups as lookups_services

# Shared by the files whose endpoints are under the register of an internship.
REGISTER = "/internships/{internship_id}/register"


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
