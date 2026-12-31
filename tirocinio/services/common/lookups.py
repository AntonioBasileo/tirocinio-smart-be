"""What the operations share: lookups, visibility, search, sorting and pages."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db.models import Model, Q, QuerySet

from tirocinio.models import Internship, Role, StudentProfile, User
from tirocinio.rules import RuleViolation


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


def followed_student(professor: User, student_id: str) -> StudentProfile:
    """The profile of a student who has this professor now. Past internships give no access, and
    "not yours" answers as "does not exist"."""
    return StudentProfile.objects.select_related("user", "professor").get(
        user_id=uuid_of(student_id, StudentProfile), professor=professor
    )


def visible_internships(user: User) -> QuerySet[Internship]:
    """The internships a user may know about: filtered in the query, so the others do not exist."""
    everything = Internship.objects.all()
    match user.role:
        case Role.STUDENT:
            return everything.filter(student=user)
        case Role.PROFESSOR:
            # The professor in the profile now, never the one recorded in the internship.
            return everything.filter(student__student_profile__professor=user)
        case Role.COMPANY:
            # Only what the professor had approved.
            reached = (
                Q(professor_approved_at__isnull=False)
                | Q(status__in=("PENDING_COMPANY", "ACTIVE", "COMPLETED", "INTERRUPTED"))
                | Q(rejected_by=Internship.RejectedBy.COMPANY)
            )
            return everything.filter(reached, offer__company__delegate=user)
        case Role.ADMIN:
            return everything
    return everything.none()
