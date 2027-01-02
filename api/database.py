"""The database session of a request, given by a dependency with `yield`."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from tirocinio_smart.db import new_session


def db_session() -> Iterator[Session]:
    """One session for the request, shared by the access check and the endpoint, and closed when
    the endpoint ends, before the response is sent."""
    with new_session() as session:
        yield session


DbSession = Annotated[Session, Depends(db_session, scope="function")]
