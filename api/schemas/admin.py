"""Requests and responses of the administrator only, in camel case."""

from typing import Annotated, Literal
from uuid import UUID

from django.core.validators import URLValidator

from api.schemas.common import (
    Email,
    Input,
    Name,
    NewEmail,
    OptionalText,
    Output,
    User,
    _checked,
    _optional_text,
    _text,
)
from tirocinio.models import Company
from tirocinio.models import User as UserModel

Website = Annotated[_optional_text(200), _checked(URLValidator(schemes=["http", "https"]))]


class Delegate(Input):
    email: NewEmail
    first_name: Name
    last_name: Name


class UserInvitation(Delegate):
    role: Literal["ADMIN", "PROFESSOR"]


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


class CompanyOutput(Output):
    id: UUID
    name: str
    vat_number: str
    city: OptionalText
    website: OptionalText
    description: OptionalText
    agreement_status: Company.AgreementStatus
    delegate: ManagedUser
