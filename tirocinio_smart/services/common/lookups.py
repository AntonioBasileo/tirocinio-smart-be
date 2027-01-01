"""What the operations share: lookups, visibility, search, sorting and pages."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db.models import Model, Q, QuerySet

from tirocinio_smart.models import Internship, Role, TraineeProfile, User
from tirocinio_smart.rules import RuleViolation


@dataclass(frozen=True)
class PageQuery:
    page: int = 0
    size: int = 20
    q: str = ""
    sort: str = ""


@dataclass(frozen=True)
class Page[T]:
    items: list[T]
    page: int
    size: int
    total: int


def uuid_of(value: str | UUID, model: type[Model]) -> UUID:
    """An id received from outside: one that is not a UUID finds nothing."""
    try:
        return value if isinstance(value, UUID) else UUID(value)
    except ValueError:
        raise model.DoesNotExist from None


def get[M: Model](queryset: QuerySet[M], value: str | UUID) -> M:
    """The row with this id among those the caller may see, or 404."""
    return queryset.get(pk=uuid_of(value, queryset.model))


def search(queryset: QuerySet, text: str, fields: Sequence[str]) -> QuerySet:
    """Every word must be in at least one of the fields, ignoring case."""
    for word in text.split():
        matches = Q()
        for name in fields:
            matches |= Q(**{f"{name}__icontains": word})
        queryset = queryset.filter(matches)
    return queryset


def page_of(
    queryset: QuerySet, query: PageQuery, sortable: Mapping[str, str], default: Sequence[str]
) -> Page[Any]:
    """`sort` is "field" or "field,asc|desc", among the given ones. The id is always the last
    criterion, so that pages do not overlap."""
    order = list(default)
    if query.sort:
        name, _, direction = query.sort.partition(",")
        if name not in sortable or direction not in ("", "asc", "desc"):
            raise RuleViolation("VALIDATION_ERROR", "sort")
        order = [("-" if direction == "desc" else "") + sortable[name]]
    total = queryset.count()
    start = query.page * query.size
    items = list(queryset.order_by(*order, "pk")[start : start + query.size])
    return Page(items, query.page, query.size, total)


def followed_trainee(promoter_tutor: User, trainee_id: str) -> TraineeProfile:
    """The profile of a trainee who has this promoter tutor now. Past internships give no access,
    and "not yours" answers as "does not exist"."""
    return TraineeProfile.objects.select_related("user", "promoter_tutor").get(
        user_id=uuid_of(trainee_id, TraineeProfile), promoter_tutor=promoter_tutor
    )


def visible_internships(user: User) -> QuerySet[Internship]:
    """The internships a user may know about: filtered in the query, so the others do not exist."""
    everything = Internship.objects.all()
    match user.role:
        case Role.TRAINEE:
            return everything.filter(trainee=user)
        case Role.PROMOTER_TUTOR:
            # The promoter tutor in the profile now, never the one recorded in the internship.
            return everything.filter(trainee__trainee_profile__promoter_tutor=user)
        case Role.HOST_TUTOR:
            return everything.filter(offer__host_tutor=user)
        case Role.ADMIN:
            return everything
    return everything.none()
