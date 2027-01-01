"""Requests and responses of the administrator only, in camel case."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from django.core.validators import URLValidator
from pydantic import Field, StrictBool

from api.schemas.common import (
    Email,
    Input,
    Name,
    NewEmail,
    OptionalText,
    Output,
    Skills,
    User,
    Version,
    _checked,
    _optional_text,
    _text,
)
from tirocinio_smart.models import HostOrganization
from tirocinio_smart.models import User as UserModel

Website = Annotated[_optional_text(200), _checked(URLValidator(schemes=["http", "https"]))]


class NewPerson(Input):
    email: NewEmail
    first_name: Name
    last_name: Name


class NewStaff(NewPerson):
    role: Literal["ADMIN", "PROMOTER_TUTOR"]


class NewTrainee(Input):
    role: Literal["TRAINEE"]
    email: NewEmail
    first_name: Name
    last_name: Name
    trainee_code: _optional_text(20) = None
    hard_skills: Skills
    soft_skills: Skills
    promoter_tutor_id: UUID | None = None


NewUser = Annotated[NewStaff | NewTrainee, Field(discriminator="role")]


class Deactivation(Input):
    replacement_promoter_tutor_id: UUID | None = None
    replacement_host_tutor_id: UUID | None = None


class Erasure(Input):
    confirm_email: Email


class TraineeCode(Input):
    trainee_code: _optional_text(20)  # Required, null clears it.


class HostOrganizationInput(Input):
    name: _text(200)
    vat_number: _text(20)
    city: _optional_text(100) = None
    website: Website = None
    description: _optional_text(5000) = None
    tutor: NewPerson


# A PUT replaces everything: every property is required, null included.
class FeaturesInput(Input):
    feedback: StrictBool
    proposals: StrictBool
    recommendations: StrictBool


class RulesInput(Input):
    trainee_code_required: StrictBool
    register_max_hours_per_day: Annotated[int, Field(strict=True, ge=1, le=24)] | None
    register_weekends_allowed: StrictBool
    register_entry_deadline_days: Annotated[int, Field(strict=True, ge=0, le=365)] | None


class AppSettingsInput(Input):
    version: Version
    features: FeaturesInput
    rules: RulesInput


class Agreement(Input):
    status: HostOrganization.AgreementStatus


class Interruption(Input):
    reason: _text(1000)


class ManagedUser(User):
    status: UserModel.Status
    trainee_code: str | None
    host_organization_name: str | None
    must_change_password: bool
    temporary_password_expires_at: datetime | None


class UserWithPassword(Output):
    """The only answer that holds the temporary password."""

    user: ManagedUser
    temporary_password: str
    expires_at: datetime


class HostOrganizationOutput(Output):
    id: UUID
    name: str
    vat_number: str
    city: OptionalText
    website: OptionalText
    description: OptionalText
    agreement_status: HostOrganization.AgreementStatus


class HostOrganizationWithPassword(Output):
    """With the temporary password of the first host tutor."""

    host_organization: HostOrganizationOutput
    temporary_password: str
    expires_at: datetime
