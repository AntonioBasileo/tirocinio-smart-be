"""What the operations share: lookups, visibility, search, sorting and pages."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Select, false, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session, joinedload

from tirocinio_smart.db import NotFound, one
from tirocinio_smart.models import Internship, Offer, Role, TraineeProfile, User
from tirocinio_smart.rules import RuleViolation

# A column, or the relationships that lead to it followed by the column.
Field = InstrumentedAttribute | tuple[InstrumentedAttribute, ...]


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


def uuid_of(value: str | UUID) -> UUID:
    """An id received from outside: one that is not a UUID finds nothing."""
    try:
        return value if isinstance(value, UUID) else UUID(value)
    except ValueError:
        raise NotFound from None


def _model(statement: Select) -> Any:
    return statement.column_descriptions[0]["entity"]


def get[M](session: Session, statement: Select[tuple[M]], value: str | UUID) -> M:
    """The row with this id among those of the statement, or 404."""
    return one(session, statement.where(_model(statement).pk == uuid_of(value)))


def _contains(field: Field, word: str) -> Any:
    if not isinstance(field, tuple):
        return field.contains(word, autoescape=True)
    if len(field) == 1:
        return _contains(field[0], word)
    return field[0].has(_contains(field[1:], word))


def search[M](statement: Select[tuple[M]], text: str, fields: Sequence[Field]) -> Select[tuple[M]]:
    """Every word must be in at least one of the fields, ignoring case."""
    for word in text.split():
        statement = statement.where(or_(*(_contains(field, word) for field in fields)))
    return statement


def page_of(
    session: Session,
    statement: Select,
    query: PageQuery,
    sortable: Mapping[str, InstrumentedAttribute],
    default: Sequence[Any],
) -> Page[Any]:
    """`sort` is "field" or "field,asc|desc", among the given ones. The id is always the last
    criterion, so that pages do not overlap."""
    order = list(default)
    if query.sort:
        name, _, direction = query.sort.partition(",")
        if name not in sortable or direction not in ("", "asc", "desc"):
            raise RuleViolation("VALIDATION_ERROR", "sort")
        column = sortable[name]
        order = [column.desc() if direction == "desc" else column.asc()]
    total = session.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
    paged = (
        statement.order_by(*order, _model(statement).pk)
        .offset(query.page * query.size)
        .limit(query.size)
    )
    items = list(session.scalars(paged).unique())
    return Page(items, query.page, query.size, total or 0)


def followed_trainee(session: Session, promoter_tutor: User, trainee_id: str) -> TraineeProfile:
    """The profile of a trainee who has this promoter tutor now. Past internships give no access,
    and "not yours" answers as "does not exist"."""
    found = (
        select(TraineeProfile)
        .options(joinedload(TraineeProfile.user), joinedload(TraineeProfile.promoter_tutor))
        .where(
            TraineeProfile.user_id == uuid_of(trainee_id),
            TraineeProfile.promoter_tutor_id == promoter_tutor.id,
        )
    )
    return one(session, found)


def visible_internships(user: User) -> Select[tuple[Internship]]:
    """The internships a user may know about: filtered in the query, so the others do not exist."""
    everything = select(Internship)
    match user.role:
        case Role.TRAINEE:
            return everything.where(Internship.trainee_id == user.id)
        case Role.PROMOTER_TUTOR:
            # The promoter tutor in the profile now, never the one recorded in the internship.
            followed = select(TraineeProfile.user_id).where(
                TraineeProfile.promoter_tutor_id == user.id
            )
            return everything.where(Internship.trainee_id.in_(followed))
        case Role.HOST_TUTOR:
            offers = select(Offer.id).where(Offer.host_tutor_id == user.id)
            return everything.where(Internship.offer_id.in_(offers))
        case Role.ADMIN:
            return everything
    return everything.where(false())
