"""Requests and responses of the trainee only, in camel case."""

from uuid import UUID

from api.schemas.common import Input, Skills


class ProfileInput(Input):
    promoter_tutor_id: UUID | None
    hard_skills: Skills
    soft_skills: Skills


class InternshipRequest(Input):
    offer_id: UUID
