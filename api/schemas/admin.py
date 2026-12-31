"""Requests and responses of the administrator only, in camel case."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from django.core.validators import URLValidator
from pydantic import AfterValidator, Field

from api.schemas.common import (
    Email,
    Input,
    Name,
    NewEmail,
    OptionalText,
    Output,
    Skills,
    User,
    _checked,
    _optional_text,
    _text,
)
from tirocinio.models import Company, DegreeLevel
from tirocinio.models import User as UserModel
from tirocinio.rules import is_student_email

Website = Annotated[_optional_text(200), _checked(URLValidator(schemes=["http", "https"]))]


class Delegate(Input):
    email: NewEmail
    first_name: Name
    last_name: Name


def _student_domain(value: str) -> str:
    if not is_student_email(value):
        raise ValueError("The university email of a student is needed")
    return value


StudentEmail = Annotated[NewEmail, AfterValidator(_student_domain)]


class NewStaff(Delegate):
    role: Literal["ADMIN", "PROFESSOR"]


class NewStudent(Input):
    role: Literal["STUDENT"]
    email: StudentEmail
    first_name: Name
    last_name: Name
    student_number: _text(20)
    degree_level: DegreeLevel
    hard_skills: Skills
    soft_skills: Skills
    professor_id: UUID | None = None


NewUser = Annotated[NewStaff | NewStudent, Field(discriminator="role")]


class Deactivation(Input):
    replacement_professor_id: UUID | None = None


class Erasure(Input):
    confirm_email: Email


class StudentNumber(Input):
    student_number: _text(20)


class CompanyInput(Input):
    name: _text(200)
    vat_number: _text(20)
    city: _optional_text(100) = None
    website: Website = None
    description: _optional_text(5000) = None
    delegate: Delegate


class Agreement(Input):
    status: Company.AgreementStatus


class Interruption(Input):
    reason: _text(1000)


class ManagedUser(User):
    status: UserModel.Status
    student_number: str | None
    must_change_password: bool
    temporary_password_expires_at: datetime | None


class UserWithPassword(Output):
    """The only answer that holds the temporary password."""

    user: ManagedUser
    temporary_password: str
    expires_at: datetime


class CompanyOutput(Output):
    id: UUID
    name: str
    vat_number: str
    city: OptionalText
    website: OptionalText
    description: OptionalText
    agreement_status: Company.AgreementStatus
    delegate: ManagedUser


class CompanyWithPassword(Output):
    """With the temporary password of the new delegate."""

    company: CompanyOutput
    temporary_password: str
    expires_at: datetime
