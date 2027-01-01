"""Requests and responses used by more than one role, or public, in camel case."""

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

from tirocinio_smart.models import (
    Internship,
    Notification,
    Offer,
    RegisterEntry,
    Role,
)
from tirocinio_smart.validators.common import MAX_PASSWORD_LENGTH

MAX_REQUIRED_HOURS = 10_000


MAX_SKILLS_RECEIVED = 100  # Before duplicates and blanks are dropped (tirocinio_smart.rules).


# An absent optional text is null in the contract, never "".
# Use this type for every optional text field of a response.
OptionalText = Annotated[str | None, BeforeValidator(lambda value: value or None)]


def _not_blank(value: str) -> str:
    """A text of spaces only counts as missing (contract §1)."""
    if not value.strip():
        raise PydanticCustomError("missing", "Field required")
    return value


def _storable(value: object) -> object:
    """No NUL characters nor lone surrogates."""
    if isinstance(value, str):
        try:
            value.encode()
        except UnicodeEncodeError as error:
            raise ValueError("Invalid characters") from error
        if "\x00" in value:
            raise ValueError("Invalid characters")
    return value


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


def _required_text(constraints: StringConstraints) -> Any:
    """The type of a required text of a request. The constraints go first, or their error codes
    would change (TOO_LONG instead of STRING_TOO_LONG)."""
    return Annotated[str, constraints, BeforeValidator(_storable), AfterValidator(_not_blank)]


def _text(max_length: int) -> Any:
    return _required_text(StringConstraints(strip_whitespace=True, max_length=max_length))


def _optional_text(max_length: int) -> Any:
    constraints = StringConstraints(strip_whitespace=True, max_length=max_length)
    text = Annotated[str, constraints, BeforeValidator(_storable)]
    return Annotated[text | None, BeforeValidator(_blank_to_none)]


def _checked(validator: Any) -> AfterValidator:
    """A validator of Django as one of Pydantic."""

    def check(value: str | None) -> str | None:
        if value is not None:
            try:
                validator(value)
            except ValidationError:
                raise ValueError("Invalid value") from None
        return value

    return AfterValidator(check)


Email = _text(254)


NewEmail = Annotated[Email, _checked(validate_email)]


# The other rules of a new password are the validators of Django.
Password = _required_text(StringConstraints(max_length=MAX_PASSWORD_LENGTH))


Name = _text(100)


Skills = Annotated[
    list[Annotated[str, BeforeValidator(_storable)]], Field(max_length=MAX_SKILLS_RECEIVED)
]


Hours = Annotated[int, Field(strict=True, gt=0, le=MAX_REQUIRED_HOURS)]


Version = Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]


# Italian local time, without zone.
ClockTime = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


class Output(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class Input(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid")


class Page[T](Output):
    items: list[T]
    page: int
    size: int
    total: int


class Token(BaseModel):
    """In snake case, as OAuth2 requires."""

    access_token: str
    token_type: str
    expires_in: int
    refresh_token: str
    scope: str
    login_expires_in: int


class LoginInput(Input):
    email: Email
    password: Password


class FirstPassword(Input):
    email: Email
    temporary_password: Password
    new_password: Password


class PasswordChange(Input):
    current_password: Password
    new_password: Password


class OfferInput(Input):
    host_tutor_id: UUID | None = None
    title: _text(200)
    description: _text(5000)
    required_hours: Hours
    hard_skills: Skills
    soft_skills: Skills
    location: _optional_text(200) = None
    status: Offer.Status


class HourDefaults(Input):
    hours: Hours


class HourDefaultsOutput(Output):
    hours: int


class Features(Output):
    feedback: bool
    proposals: bool
    recommendations: bool


class Rules(Output):
    trainee_code_required: bool
    register_max_hours_per_day: int | None
    register_weekends_allowed: bool
    register_entry_deadline_days: int | None


class AppConfig(Output):
    """What the pages need to know, also before signing in."""

    features: Features
    rules: Rules


class AppSettingsOutput(AppConfig):
    version: int


class PendingRequests(Output):
    count: int


class Rejection(Input):
    reason: _text(1000)


class EntryInput(Input):
    date: date
    start_time: ClockTime
    end_time: ClockTime
    activity: _text(1000)


class PersonRef(Output):
    id: UUID
    first_name: str
    last_name: str


class PromoterTutor(PersonRef):
    email: str | None


class Author(Output):
    first_name: str
    last_name: str


class User(Output):
    id: UUID
    email: str
    first_name: str
    last_name: str
    role: Role
    host_organization_id: UUID | None


class HostOrganizationRef(Output):
    id: UUID
    name: str


class OfferOutput(Output):
    id: UUID
    host_organization: HostOrganizationRef
    host_tutor: PersonRef
    title: str
    description: str
    required_hours: int
    hard_skills: list[str]
    soft_skills: list[str]
    location: OptionalText
    status: Offer.Status


class TraineeProfileOutput(Output):
    id: UUID
    first_name: str
    last_name: str
    email: str
    trainee_code: str | None
    hard_skills: list[str]
    soft_skills: list[str]
    promoter_tutor: PersonRef | None


class ProposalOutput(Output):
    id: UUID
    trainee: PersonRef
    promoter_tutor: PersonRef
    offer: OfferOutput
    message: OptionalText
    created_at: datetime


class InternshipTrainee(PersonRef):
    email: str


class InternshipOffer(Output):
    id: UUID
    title: str


class InternshipOutput(Output):
    id: UUID
    status: Internship.Status
    trainee: InternshipTrainee
    promoter_tutor: PersonRef
    host_tutor: PersonRef
    offer: InternshipOffer
    host_organization: HostOrganizationRef
    required_hours: int
    logged_minutes: int
    approved_minutes: int
    requested_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    rejection_reason: OptionalText
    rejected_by: Internship.RejectedBy | None
    interrupted_at: datetime | None
    interruption_reason: OptionalText


class EntryAuthor(PersonRef):
    role: Role


class Entry(Output):
    id: UUID
    version: int
    date: date
    start_time: str
    end_time: str
    activity: str
    minutes: int
    status: RegisterEntry.Status
    rejection_reason: OptionalText
    created_by: EntryAuthor
    approved_at: datetime | None


class FinalApprovalOutput(Output):
    approved_at: datetime
    promoter_tutor_id: UUID


class Register(Output):
    internship_id: UUID
    required_minutes: int
    logged_minutes: int
    approved_minutes: int
    final_approval: FinalApprovalOutput | None
    entries: list[Entry]


class NotificationOutput(Output):
    id: UUID
    type: Notification.Type
    internship_id: UUID | None
    offer_title: str | None
    host_organization_name: str | None
    promoter_tutor: PersonRef | None
    host_tutor: PersonRef | None
    administrator: PersonRef | None
    actor: PersonRef | None
    created_at: datetime
    read_at: datetime | None


class UnreadCount(Output):
    count: int


class FeedbackOutput(Output):
    id: UUID
    text: str
    created_at: datetime
    author: Author


class Recommendations(Output):
    """Contract §11. The AI part is not developed: always UNAVAILABLE and empty."""

    status: Literal["READY", "PENDING", "UNAVAILABLE"]
    generated_at: datetime | None
    items: list[Any]
