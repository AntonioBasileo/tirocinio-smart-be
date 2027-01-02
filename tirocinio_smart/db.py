"""SQLAlchemy sessions and transactions.

Every request gets its own session (api.database) and passes it to the services. Reads can run
outside a transaction block; every write runs inside `atomic` (or a service marked
`transactional`), which is the only place that commits.
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any, Concatenate

from sqlalchemy import Engine, MetaData, Select, event
from sqlalchemy.orm import DeclarativeBase, ORMExecuteState, Session

from config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    metadata = MetaData()


@event.listens_for(Base, "init", propagate=True)
def _apply_defaults(target: Any, _args: tuple, kwargs: dict[str, Any]) -> None:
    """A new object has its defaults at once, not only after it has been saved."""
    for column in target.__table__.columns:
        default = column.default
        if default is None or column.key in kwargs:
            continue
        if default.is_scalar:
            kwargs[column.key] = default.arg
        elif default.is_callable:
            kwargs[column.key] = default.arg(None)


class NotFound(Exception):
    """No such row among those the caller may see: answered with 404."""


class AppSession(Session):
    """Queries always overwrite the objects already loaded: after a lock has been waited for, what
    is read must be what is in the database now."""


@event.listens_for(AppSession, "do_orm_execute")
def _always_fresh(state: ORMExecuteState) -> None:
    if state.is_select and not state.is_relationship_load and not state.is_column_load:
        state.update_execution_options(populate_existing=True)


_engine: Engine | None = None


def engine() -> Engine:
    """Created at the first use, and never connects by itself."""
    global _engine
    if _engine is None:
        _engine = settings.create_database_engine()
    return _engine


def new_session() -> AppSession:
    return AppSession(engine(), expire_on_commit=False)


@contextmanager
def atomic(session: Session) -> Iterator[None]:
    """One transaction: committed at the end, rolled back on an error. A block inside another one
    belongs to it."""
    if session.info.get("atomic"):
        yield
        return
    session.commit()  # Ends the transaction that earlier reads may have begun.
    session.info["atomic"] = True
    callbacks: list[Callable[[], None]] = []
    session.info["on_commit"] = callbacks
    try:
        yield
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.info["atomic"] = False
        del session.info["on_commit"]
    for callback in callbacks:
        try:
            callback()
        except Exception as error:  # The transaction is committed: it must not become an error.
            logger.error("After commit: %s", type(error).__name__)


def transactional[**P, R](
    function: Callable[Concatenate[Session, P], R],
) -> Callable[Concatenate[Session, P], R]:
    """The whole function is one transaction of the session it receives first."""

    @wraps(function)
    def wrapper(session: Session, /, *args: P.args, **kwargs: P.kwargs) -> R:
        with atomic(session):
            return function(session, *args, **kwargs)

    return wrapper


def on_commit(session: Session, callback: Callable[[], None]) -> None:
    """Runs only if the current transaction commits. Call it inside `atomic`."""
    session.info["on_commit"].append(callback)


def one[T](session: Session, statement: Select[tuple[T]]) -> T:
    """The only row of the statement, or NotFound."""
    found = session.scalars(statement).unique().one_or_none()
    if found is None:
        raise NotFound
    return found
