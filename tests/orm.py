"""How the tests read and prepare the database, and how they step into what the application does.

`rows(Model)` is a small query on the session of the tests: `filter` and `exclude` take the names
of the attributes, with the suffixes `__in` and `__startswith`.
"""

import contextlib
import uuid
from contextlib import contextmanager

from sqlalchemy import (
    Delete,
    Insert,
    Update,
    Uuid,
    delete,
    event,
    func,
    inspect,
    not_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from tests.support import db, save
from tirocinio_smart.db import AppSession
from tirocinio_smart.models import User


def _columns(model):
    return [attribute.key for attribute in inspect(model).column_attrs]


def _condition(model, name, value):
    name, _, how = name.partition("__")
    mapper = inspect(model)
    # An object, or None, given for the name of a foreign key without a relationship.
    if name not in mapper.all_orm_descriptors or (
        name in mapper.relationships and hasattr(value, "id")
    ):
        name, value = f"{name}_id", getattr(value, "id", value)
    column = getattr(model, name)
    identifier = name in ("pk", *_columns(model)) and isinstance(
        getattr(column, "type", None), Uuid
    )
    if identifier and isinstance(value, str):
        value = uuid.UUID(value)
    if how == "in":
        return column.in_(list(value))
    if how == "startswith":
        return column.startswith(value, autoescape=True)
    if how:
        raise ValueError(f"Unknown lookup: {how}")
    return column == value


class Rows:
    def __init__(self, model, conditions=(), order=()):
        self.model, self.conditions, self.order = model, tuple(conditions), tuple(order)

    def filter(self, **values):
        added = [_condition(self.model, name, value) for name, value in values.items()]
        return Rows(self.model, [*self.conditions, *added], self.order)

    def exclude(self, **values):
        added = [not_(_condition(self.model, name, value)) for name, value in values.items()]
        return Rows(self.model, [*self.conditions, *added], self.order)

    def order_by(self, *names):
        order = [
            getattr(self.model, name[1:]).desc() if name[0] == "-" else getattr(self.model, name)
            for name in names
        ]
        return Rows(self.model, self.conditions, order)

    def _list(self):
        statement = select(self.model).where(*self.conditions).order_by(*self.order)
        return list(db().scalars(statement).unique())

    def all(self):
        return self

    def select_related(self, *_names):
        """Relationships load when they are read."""
        return self

    def __iter__(self):
        return iter(self._list())

    def __len__(self):
        return len(self._list())

    def get(self, **values):
        (found,) = self.filter(**values)._list()
        return found

    def count(self):
        statement = select(func.count()).select_from(self.model).where(*self.conditions)
        return db().scalar(statement)

    def exists(self):
        return self.count() > 0

    def values(self, *names):
        keys = names or _columns(self.model)
        return [{key: getattr(row, key) for key in keys} for row in self]

    def values_list(self, *names, flat=False):
        if flat:
            (name,) = names
            return [getattr(row, name) for row in self]
        return [tuple(getattr(row, name) for name in names) for row in self]

    def update(self, **values):
        session = db()
        statement = update(self.model).where(*self.conditions).values(**values)
        changed = session.execute(statement).rowcount
        session.commit()
        return changed

    def delete(self):
        session = db()
        session.execute(delete(self.model).where(*self.conditions))
        session.commit()
        session.expunge_all()

    def create(self, **values):
        """An object given where the model has only its id is turned into it."""
        mapper = inspect(self.model)
        for name in list(values):
            if name not in mapper.all_orm_descriptors:
                values[f"{name}_id"] = values.pop(name).id
        return save(self.model(**values))


def rows(model):
    return Rows(model)


def reload(row):
    db().refresh(row)
    return row


def bare_user(email, **fields):
    """An account without names and without a password."""
    fields = {"first_name": "", "last_name": ""} | fields
    return save(User(email=email, **fields))


def remove(row):
    session = db()
    session.delete(row)
    session.commit()


@contextmanager
def listening(target, name, function, **options):
    event.listen(target, name, function, **options)
    try:
        yield
    finally:
        event.remove(target, name, function)


def failing_write(model, error=RuntimeError):
    """The application cannot insert, change or delete rows of `model`."""
    return failing_insert(model, error, (Insert, Update, Delete))


def failing_delete(model, error=RuntimeError):
    """The application cannot delete rows of `model`."""
    return failing_insert(model, error, (Delete,))


@contextmanager
def failing_insert(model, error=RuntimeError, statements=(Insert,)):
    """The application cannot insert rows of `model`. Yields the list of the attempts."""
    attempts = []

    def fail():
        attempts.append(model)
        if error is IntegrityError:
            raise IntegrityError("INSERT", {}, Exception("duplicate"))
        raise error

    def of_unit_of_work(_mapper, _connection, _row):
        fail()

    def of_statement(state):
        if isinstance(state.statement, statements) and state.statement.table is model.__table__:
            fail()

    rows_of = [statement.__name__.lower() for statement in statements]
    with contextlib.ExitStack() as stack:
        for kind in rows_of:
            stack.enter_context(listening(model, f"before_{kind}", of_unit_of_work))
        stack.enter_context(listening(AppSession, "do_orm_execute", of_statement))
        yield attempts


def locked_model(state):
    """The model of a SELECT ... FOR UPDATE of the application, or None."""
    if not state.is_select or state.statement._for_update_arg is None:
        return None
    return state.statement.column_descriptions[0]["entity"]


@contextmanager
def before_lock(model, change):
    """`change(session)` runs on the session of the application just before each lock of `model`:
    what another transaction had committed meanwhile. A refusal rolls it back too."""

    def hook(state):
        if locked_model(state) is model:
            change(state.session)

    with listening(AppSession, "do_orm_execute", hook):
        yield


@contextmanager
def locks():
    """The (model, ids, order) of every locking read, in order. SQLite ignores FOR UPDATE: only the
    statements are seen."""
    found = []

    def hook(state):
        model = locked_model(state)
        if model is None:
            return None
        result = state.invoke_statement().freeze()
        read = result().unique().scalars().all()
        order = tuple(column.name for column in state.statement._order_by_clauses)
        found.append((model, [getattr(row, "pk", row) for row in read], order))
        return result()

    with listening(AppSession, "do_orm_execute", hook):
        yield found
