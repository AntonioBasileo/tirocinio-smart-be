"""Requests and responses of the promoter tutor only, in camel case."""

from typing import Annotated
from uuid import UUID

from pydantic import Field

from api.schemas.common import Input, _optional_text


class ProposalInput(Input):
    trainee_id: UUID
    offer_id: UUID
    message: _optional_text(2000) = None


class FinalApproval(Input):
    approved_minutes: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
