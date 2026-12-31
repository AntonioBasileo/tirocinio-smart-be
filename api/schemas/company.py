"""Requests and responses of the company delegate only, in camel case."""

from typing import Annotated
from uuid import UUID

from pydantic import Field

from api.schemas.common import Input, Version, _text


class SeenEntry(Input):
    id: UUID
    version: Version


class Approvals(Input):
    entries: Annotated[list[SeenEntry], Field(min_length=1, max_length=1000)]


class EntryRejection(Input):
    version: Version
    reason: _text(1000)


class FeedbackInput(Input):
    text: _text(5000)
