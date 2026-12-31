"""Requests and responses of the student only, in camel case."""

from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator

from api.schemas.common import Input, Name, NewEmail, Password, Secret, Skills, _text
from tirocinio.models import DegreeLevel
from tirocinio.rules import is_student_email


def _student_domain(value: str) -> str:
    if not is_student_email(value):
        raise ValueError("Not a student address")
    return value


StudentEmail = Annotated[NewEmail, AfterValidator(_student_domain)]


class RegistrationRequest(Input):
    email: StudentEmail


class Verification(Input):
    token: Secret
    password: Password
    first_name: Name
    last_name: Name
    student_number: _text(20)
    degree_level: DegreeLevel
    hard_skills: Skills
    soft_skills: Skills


class ProfileInput(Input):
    professor_id: UUID | None
    hard_skills: Skills
    soft_skills: Skills


class InternshipRequest(Input):
    offer_id: UUID
