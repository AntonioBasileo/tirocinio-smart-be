"""Models used by more than one role, or public."""

import uuid
from datetime import UTC, date, datetime, time
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    Update,
    Uuid,
    event,
    inspect,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import (
    Mapped,
    ORMExecuteState,
    declared_attr,
    mapped_column,
    relationship,
    synonym,
)
from sqlalchemy.types import TypeDecorator

from tirocinio_smart import clock, passwords
from tirocinio_smart.db import AppSession, Base


class UTCDateTime(TypeDecorator):
    """Aware datetimes in the code, UTC without an offset in the database."""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "mysql":
            return dialect.type_descriptor(mysql.DATETIME(fsp=6))
        return dialect.type_descriptor(DateTime())

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        return None if value is None else value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


Id = Uuid(native_uuid=False)  # CHAR(32).
LongText = Text().with_variant(mysql.LONGTEXT(), "mysql")
Unsigned = Integer().with_variant(mysql.INTEGER(unsigned=True), "mysql")
SmallUnsigned = SmallInteger().with_variant(mysql.SMALLINT(unsigned=True), "mysql")
PreciseTime = Time().with_variant(mysql.TIME(fsp=6), "mysql")


class Role(StrEnum):
    TRAINEE = "TRAINEE"
    PROMOTER_TUTOR = "PROMOTER_TUTOR"
    HOST_TUTOR = "HOST_TUTOR"
    ADMIN = "ADMIN"


class UUIDModel(Base):
    __abstract__ = True

    id: Mapped[uuid.UUID] = mapped_column(Id, primary_key=True, default=uuid.uuid4)

    @declared_attr
    def pk(cls) -> Mapped[uuid.UUID]:
        return synonym("id")


class User(UUIDModel):
    class Status(StrEnum):
        ACTIVE = "ACTIVE"
        DISABLED = "DISABLED"  # Deactivated by an administrator (tirocinio_smart.services.admin).

    __tablename__ = "tirocinio_smart_user"
    __table_args__ = (
        CheckConstraint(
            "(role = 'HOST_TUTOR' AND host_organization_id IS NOT NULL) OR "
            "(role <> 'HOST_TUTOR' AND host_organization_id IS NULL)",
            name="only_host_tutors_have_an_organization",
        ),
    )

    password: Mapped[str] = mapped_column(String(128), default=passwords.UNUSABLE)
    last_login: Mapped[datetime | None] = mapped_column(UTCDateTime)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(16))
    # Of a host tutor, and it never changes. Null for the other roles. No ON DELETE: MySQL does
    # not allow it on a column of a CHECK constraint, and deleting must be refused anyway.
    host_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_hostorganization.id"), index=True
    )
    # Set by createsuperuser. Access follows the role.
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default=Status.ACTIVE)
    # Every sign-in, code and token records it: raising it ends them (services.common.accounts).
    session_epoch: Mapped[int] = mapped_column(Unsigned, default=0)
    # Set while the password is a temporary one given by an administrator, null once its owner has
    # chosen it (services.common.temporary_passwords).
    temporary_password_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    host_organization: Mapped[HostOrganization | None] = relationship()
    trainee_profile: Mapped[TraineeProfile | None] = relationship(
        back_populates="user",
        foreign_keys="TraineeProfile.user_id",
        passive_deletes="all",  # The database deletes it with the user.
    )

    def set_password(self, raw: str | None) -> None:
        """A new password is no longer a temporary one. None gives an unusable password."""
        self.password = passwords.hash_password(raw)
        self.temporary_password_expires_at = None

    def check_password(self, raw: str) -> bool:
        return passwords.check_password(raw, self.password)

    @property
    def is_active(self) -> bool:
        return self.status == self.Status.ACTIVE

    @property
    def must_change_password(self) -> bool:
        return self.temporary_password_expires_at is not None

    @property
    def can_sign_in(self) -> bool:
        """Whether the user may have cookies, codes and tokens."""
        return self.is_active and not self.must_change_password


@event.listens_for(User, "before_insert")
@event.listens_for(User, "before_update")
def _normalize_email(_mapper: Any, _connection: Any, user: User) -> None:
    user.email = user.email.strip().lower()


@event.listens_for(User, "before_update")
def _end_sign_ins(_mapper: Any, _connection: Any, user: User) -> None:
    """A new password or a deactivation ends every sign-in and token, also if the code that made
    it forgot to call accounts.sign_out_everywhere."""
    changed = inspect(user).attrs
    new_password = changed.password.history.has_changes()
    deactivated = changed.status.history.has_changes() and not user.is_active
    if (new_password or deactivated) and not changed.session_epoch.history.has_changes():
        user.session_epoch = User.session_epoch + 1


@event.listens_for(AppSession, "do_orm_execute")
def _end_sign_ins_of_bulk_updates(state: ORMExecuteState) -> None:
    """The same for an UPDATE written without loading the users."""
    statement = state.statement
    if not (state.is_update and isinstance(statement, Update)):
        return
    if statement.entity_description.get("entity") is not User:
        return
    written = {getattr(column, "key", column) for column in statement._values or {}}
    if written & {"status", "password"} and "session_epoch" not in written:
        state.statement = statement.values(session_epoch=User.session_epoch + 1)


class HostOrganization(UUIDModel):
    class AgreementStatus(StrEnum):
        ACTIVE = "ACTIVE"
        INACTIVE = "INACTIVE"

    __tablename__ = "tirocinio_smart_hostorganization"

    name: Mapped[str] = mapped_column(String(200))
    vat_number: Mapped[str] = mapped_column(String(20), unique=True)
    city: Mapped[str | None] = mapped_column(String(100))
    website: Mapped[str | None] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(LongText)
    agreement_status: Mapped[str] = mapped_column(String(16), default=AgreementStatus.ACTIVE)


class TraineeProfile(Base):
    __tablename__ = "tirocinio_smart_traineeprofile"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id", ondelete="CASCADE"), primary_key=True
    )
    pk: Mapped[uuid.UUID] = synonym("user_id")
    trainee_code: Mapped[str | None] = mapped_column(String(20), unique=True)
    hard_skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    soft_skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    promoter_tutor_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id"), index=True
    )

    user: Mapped[User] = relationship(back_populates="trainee_profile", foreign_keys=[user_id])
    promoter_tutor: Mapped[User | None] = relationship(foreign_keys=[promoter_tutor_id])


class InternshipHoursSettings(Base):
    """Single row (id=1) with the default hours of an offer."""

    __tablename__ = "tirocinio_smart_internshiphourssettings"
    __table_args__ = (
        CheckConstraint("id = 1", name="hours_settings_single_row"),
        CheckConstraint("hours > 0", name="default_hours_positive"),
    )

    id: Mapped[int] = mapped_column(SmallUnsigned, primary_key=True, autoincrement=False, default=1)
    hours: Mapped[int] = mapped_column(Unsigned, default=300)


class AppSettings(Base):
    """Single row (id=1) with the rules and features of this installation. Without the row, the
    defaults apply."""

    __tablename__ = "tirocinio_smart_appsettings"
    __table_args__ = (
        CheckConstraint("id = 1", name="app_settings_single_row"),
        CheckConstraint(
            "register_max_hours_per_day IS NULL OR register_max_hours_per_day BETWEEN 1 AND 24",
            name="max_hours_per_day_range",
        ),
        CheckConstraint(
            "register_entry_deadline_days IS NULL OR "
            "register_entry_deadline_days BETWEEN 0 AND 365",
            name="entry_deadline_days_range",
        ),
    )

    id: Mapped[int] = mapped_column(SmallUnsigned, primary_key=True, autoincrement=False, default=1)
    # Raised at every change: who saves names the version it has read.
    version: Mapped[int] = mapped_column(Unsigned, default=1)
    feedback: Mapped[bool] = mapped_column(Boolean, default=True)
    proposals: Mapped[bool] = mapped_column(Boolean, default=True)
    recommendations: Mapped[bool] = mapped_column(Boolean, default=True)
    trainee_code_required: Mapped[bool] = mapped_column(Boolean, default=False)
    register_max_hours_per_day: Mapped[int | None] = mapped_column(SmallUnsigned)
    register_weekends_allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    # Calendar days after the day worked within which it can be entered.
    register_entry_deadline_days: Mapped[int | None] = mapped_column(SmallUnsigned)


class Offer(UUIDModel):
    class Status(StrEnum):
        OPEN = "OPEN"
        CLOSED = "CLOSED"

    __tablename__ = "tirocinio_smart_offer"
    __table_args__ = (CheckConstraint("required_hours > 0", name="offer_hours_positive"),)

    host_organization_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_hostorganization.id"), index=True
    )
    # Who follows the trainees of the offer: an active host tutor of its organization. Only they,
    # among the host tutors, see its requests and internships.
    host_tutor_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(LongText)
    required_hours: Mapped[int] = mapped_column(Unsigned)
    hard_skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    soft_skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    location: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(16), default=Status.OPEN)
    # The skills, one per line, for the search: searching the JSON lists would tell accents apart,
    # unlike every other search, and would match their punctuation. Maintained when the offer is
    # saved, so never change the skills with an UPDATE statement.
    skills_search: Mapped[str] = mapped_column(LongText, default="")

    host_organization: Mapped[HostOrganization] = relationship()
    host_tutor: Mapped[User] = relationship()


@event.listens_for(Offer, "before_insert")
@event.listens_for(Offer, "before_update")
def _fill_skills_search(_mapper: Any, _connection: Any, offer: Offer) -> None:
    offer.skills_search = "\n".join([*offer.hard_skills, *offer.soft_skills])


class Proposal(UUIDModel):
    __tablename__ = "tirocinio_smart_proposal"

    trainee_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id"), index=True
    )
    promoter_tutor_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id"), index=True
    )
    offer_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_offer.id"), index=True
    )
    message: Mapped[str | None] = mapped_column(LongText)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: clock.now())

    trainee: Mapped[User] = relationship(foreign_keys=[trainee_id])
    promoter_tutor: Mapped[User] = relationship(foreign_keys=[promoter_tutor_id])
    offer: Mapped[Offer] = relationship()


class Internship(UUIDModel):
    class Status(StrEnum):
        PENDING_HOST = "PENDING_HOST"  # Waiting for the host tutor of the offer.
        PENDING_PROMOTER = "PENDING_PROMOTER"  # Accepted, waiting to be activated.
        ACTIVE = "ACTIVE"
        REJECTED = "REJECTED"
        CANCELLED = "CANCELLED"
        COMPLETED = "COMPLETED"
        INTERRUPTED = "INTERRUPTED"  # Stopped by an administrator while active.

    class RejectedBy(StrEnum):
        PROMOTER = "PROMOTER"
        HOST = "HOST"

    OPEN_STATUSES = (Status.PENDING_HOST, Status.PENDING_PROMOTER, Status.ACTIVE)

    __tablename__ = "tirocinio_smart_internship"

    trainee_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id"), index=True
    )
    # Who the request was sent to: history, never a permission. "The promoter tutor of the
    # trainee" is always TraineeProfile.promoter_tutor.
    promoter_tutor_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id"), index=True
    )
    offer_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_offer.id"), index=True
    )
    status: Mapped[str] = mapped_column(String(20), default=Status.PENDING_HOST)
    required_hours: Mapped[int] = mapped_column(Unsigned)  # Copied from the offer at request time.
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: clock.now())
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # The final approval.
    interrupted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    interruption_reason: Mapped[str | None] = mapped_column(LongText)
    rejection_reason: Mapped[str | None] = mapped_column(LongText)
    rejected_by: Mapped[str | None] = mapped_column(String(16))
    # Equals the trainee id while the internship is open: one open internship per trainee.
    # Maintained when it is saved, so never change `status` with an UPDATE statement.
    open_trainee_id: Mapped[uuid.UUID | None] = mapped_column(Id, unique=True)

    trainee: Mapped[User] = relationship(foreign_keys=[trainee_id])
    promoter_tutor: Mapped[User] = relationship(foreign_keys=[promoter_tutor_id])
    offer: Mapped[Offer] = relationship()


@event.listens_for(Internship, "before_insert")
@event.listens_for(Internship, "before_update")
def _fill_open_trainee(_mapper: Any, _connection: Any, internship: Internship) -> None:
    is_open = internship.status in Internship.OPEN_STATUSES
    internship.open_trainee_id = internship.trainee_id if is_open else None


class RegisterEntry(UUIDModel):
    class Status(StrEnum):
        PENDING = "PENDING"
        APPROVED = "APPROVED"
        REJECTED = "REJECTED"

    __tablename__ = "tirocinio_smart_registerentry"
    __table_args__ = (
        CheckConstraint("end_time > start_time", name="entry_end_after_start"),
        Index("registerentry_internship_date_idx", "internship_id", "date", "start_time"),
    )

    internship_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_internship.id")
    )
    date: Mapped[date] = mapped_column(Date)
    start_time: Mapped[time] = mapped_column(PreciseTime)
    end_time: Mapped[time] = mapped_column(PreciseTime)
    minutes: Mapped[int] = mapped_column(Unsigned)
    activity: Mapped[str] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(String(16), default=Status.PENDING)
    rejection_reason: Mapped[str | None] = mapped_column(LongText)
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id"), index=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # To be raised at every change of content or status, also with an UPDATE statement: an
    # approval names the version it has seen.
    version: Mapped[int] = mapped_column(Unsigned, default=1)

    internship: Mapped[Internship] = relationship()
    created_by: Mapped[User] = relationship()


class Notification(UUIDModel):
    class Type(StrEnum):
        HOURS_REACHED = "HOURS_REACHED"
        # A waiting request was deleted: its offer closed or the agreement ended.
        INTERNSHIP_REQUEST_REMOVED = "INTERNSHIP_REQUEST_REMOVED"
        INTERNSHIP_INTERRUPTED = "INTERNSHIP_INTERRUPTED"
        PASSWORD_RESET_BY_ADMIN = "PASSWORD_RESET_BY_ADMIN"  # noqa: S105
        PROMOTER_TUTOR_CHANGED = "PROMOTER_TUTOR_CHANGED"  # To a trainee handed over.
        TRAINEES_ASSIGNED = "TRAINEES_ASSIGNED"  # To the promoter tutor who takes over.
        PROMOTER_TUTOR_DEACTIVATED = "PROMOTER_TUTOR_DEACTIVATED"  # To the other administrators.
        ACCOUNT_DEACTIVATED = "ACCOUNT_DEACTIVATED"  # Read if the account is reactivated.
        HOST_TUTOR_CHANGED = "HOST_TUTOR_CHANGED"  # Who follows an offer is another one.
        OFFERS_ASSIGNED = "OFFERS_ASSIGNED"  # To the host tutor who takes over.
        HOST_TUTOR_DEACTIVATED = "HOST_TUTOR_DEACTIVATED"  # To the administrators.
        # To the other administrators.
        ADMIN_DEACTIVATED = "ADMIN_DEACTIVATED"
        ADMIN_PASSWORD_RESET = "ADMIN_PASSWORD_RESET"  # noqa: S105

    __tablename__ = "tirocinio_smart_notification"
    # Once per internship. Without one (a removed request) NULLs never collide.
    __table_args__ = (UniqueConstraint("internship_id", "type", name="one_notification_per_type"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(32))
    internship_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_internship.id", ondelete="CASCADE"), index=True
    )
    # For the text of the notifications about a request or an internship that ended.
    offer_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_offer.id", ondelete="CASCADE"), index=True
    )
    # The promoter tutor the text names: the new one of a trainee, or the one deactivated. Never a
    # trainee, so that erasing one leaves nothing about them in the notifications of others.
    promoter_tutor_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id", ondelete="CASCADE"), index=True
    )
    host_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_hostorganization.id", ondelete="CASCADE"), index=True
    )
    # Null when the account has been deleted, which must not delete the notification.
    host_tutor_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id", ondelete="SET NULL"), index=True
    )
    # The administrator it happened to, and the one who did it.
    administrator_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id", ondelete="CASCADE"), index=True
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: clock.now())
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    offer: Mapped[Offer | None] = relationship()
    host_organization: Mapped[HostOrganization | None] = relationship()
    promoter_tutor: Mapped[User | None] = relationship(foreign_keys=[promoter_tutor_id])
    host_tutor: Mapped[User | None] = relationship(foreign_keys=[host_tutor_id])
    administrator: Mapped[User | None] = relationship(foreign_keys=[administrator_id])
    actor: Mapped[User | None] = relationship(foreign_keys=[actor_id])


class Feedback(UUIDModel):
    __tablename__ = "tirocinio_smart_feedback"

    internship_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_internship.id"), index=True
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id"), index=True
    )
    text: Mapped[str] = mapped_column(LongText)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: clock.now())

    author: Mapped[User] = relationship()


class LoginThrottle(Base):
    """Sign-in attempts of one address or account in the current window."""

    __tablename__ = "tirocinio_smart_loginthrottle"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)  # SHA-256, no personal data.
    # SHA-256 of the account the attempts are on, if any: to reset them from every network.
    account: Mapped[str] = mapped_column(String(64), default="", index=True)
    attempts: Mapped[int] = mapped_column(Unsigned, default=0)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)


class LoginSession(Base):
    """A sign-in with password, known to the browser by an HttpOnly cookie. Only `authorize` and
    the sign-out use it: the API needs an access token."""

    __tablename__ = "tirocinio_smart_loginsession"

    digest: Mapped[str] = mapped_column(String(64), primary_key=True)  # SHA-256 of the cookie.
    user_id: Mapped[uuid.UUID] = mapped_column(
        Id, ForeignKey("tirocinio_smart_user.id", ondelete="CASCADE"), index=True
    )
    session_epoch: Mapped[int] = mapped_column(Unsigned)
    authenticated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)

    user: Mapped[User] = relationship()


class OAuthClient(Base):
    """A public client of the OAuth2 server: the front end. It has no secret."""

    __tablename__ = "tirocinio_smart_oauthclient"

    client_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    redirect_uris: Mapped[str] = mapped_column(LongText)  # Separated by spaces.


def _owner() -> Mapped[uuid.UUID]:
    return mapped_column(Id, ForeignKey("tirocinio_smart_user.id", ondelete="CASCADE"), index=True)


def _client() -> Mapped[str]:
    return mapped_column(
        String(100),
        ForeignKey("tirocinio_smart_oauthclient.client_id", ondelete="CASCADE"),
        index=True,
    )


class AuthorizationCode(Base):
    """A code waiting to be exchanged, with the sign-in it comes from. Only its hash is kept."""

    __tablename__ = "tirocinio_smart_authorizationcode"

    checksum: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = _owner()
    client_id: Mapped[str] = _client()
    redirect_uri: Mapped[str] = mapped_column(LongText)
    code_challenge: Mapped[str] = mapped_column(String(128))
    code_challenge_method: Mapped[str] = mapped_column(String(10))
    scope: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    session_epoch: Mapped[int] = mapped_column(Unsigned)
    authenticated_at: Mapped[datetime] = mapped_column(UTCDateTime)

    user: Mapped[User] = relationship()


class AccessToken(Base):
    __tablename__ = "tirocinio_smart_accesstoken"

    checksum: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = _owner()
    client_id: Mapped[str] = _client()
    scope: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    session_epoch: Mapped[int] = mapped_column(Unsigned)

    user: Mapped[User] = relationship()


class RefreshToken(Base):
    """A refresh token of a chain of rotations (a family), with the sign-in the chain comes from.
    The used ones stay, revoked, until the sign-in ends: presenting one again closes the chain."""

    __tablename__ = "tirocinio_smart_refreshtoken"

    checksum: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = _owner()
    client_id: Mapped[str] = _client()
    scope: Mapped[str] = mapped_column(String(100))
    family: Mapped[uuid.UUID] = mapped_column(Id, index=True)
    # The access token issued with it, which is revoked with it.
    access_checksum: Mapped[str] = mapped_column(String(64), index=True)
    session_epoch: Mapped[int] = mapped_column(Unsigned)
    authenticated_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    user: Mapped[User] = relationship()
