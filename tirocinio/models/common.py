"""Models used by more than one role, or public."""

import uuid
from typing import Any

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.core.validators import URLValidator
from django.db import models, transaction
from django.db.models import F, Q


class Role(models.TextChoices):
    STUDENT = "STUDENT"
    PROFESSOR = "PROFESSOR"
    COMPANY = "COMPANY"
    ADMIN = "ADMIN"


class DegreeLevel(models.TextChoices):
    BACHELOR = "BACHELOR"
    MASTER = "MASTER"


class UUIDModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class UserQuerySet(models.QuerySet):
    def update(self, **fields: Any) -> int:
        """A new status or password ends the sign-ins and the tokens here too."""
        if {"status", "password"} & fields.keys():
            fields.setdefault("session_epoch", F("session_epoch") + 1)
        return super().update(**fields)


class UserManager(BaseUserManager.from_queryset(UserQuerySet)):
    use_in_migrations = True

    def create_user(self, email: str, password: str | None = None, **fields: Any) -> User:
        if not email:
            raise ValueError("The email is required")
        user = self.model(email=email.strip().lower(), **fields)
        user.set_password(password)  # None gives an unusable password.
        user.save(using=self._db)
        return user

    def create_superuser(self, email: str, password: str, **fields: Any) -> User:
        """Used by `manage.py createsuperuser` to create the first administrator."""
        fields |= {"role": Role.ADMIN, "status": User.Status.ACTIVE, "is_superuser": True}
        return self.create_user(email, password, **fields)

    def get_by_natural_key(self, username: str | None) -> User:
        return self.get(email=(username or "").strip().lower())


class User(UUIDModel, AbstractBaseUser):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE"
        DISABLED = "DISABLED"  # Deactivated by an administrator (tirocinio.services.admin).

    email = models.EmailField(unique=True)
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    role = models.CharField(max_length=16, choices=Role)
    # Set by createsuperuser. Access follows the role: there are no Django groups nor permissions,
    # so no PermissionsMixin and no tables linking the users to them.
    is_superuser = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=Status, default=Status.ACTIVE)
    # Every sign-in, code and token records it: raising it ends them (services.common.accounts).
    session_epoch = models.PositiveIntegerField(default=0, editable=False)
    # Set while the password is a temporary one given by an administrator, null once its owner has
    # chosen it (services.common.temporary_passwords).
    temporary_password_expires_at = models.DateTimeField(null=True, blank=True, editable=False)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name"]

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

    @classmethod
    def from_db(cls, db: str | None, field_names: Any, values: Any) -> User:
        user = super().from_db(db, field_names, values)
        user._stored_password = user.__dict__.get("password")
        return user

    def refresh_from_db(self, using: str | None = None, fields: Any = None, **kwargs: Any) -> None:
        """Also how Django reads a deferred field."""
        fields = None if fields is None else list(fields)
        super().refresh_from_db(using, fields, **kwargs)
        if fields is None or "password" in fields:
            self._stored_password = self.__dict__.get("password")

    def save(self, *args: Any, **kwargs: Any) -> None:
        """A deactivation or a new password signs the user out everywhere. A new password is no
        longer a temporary one."""
        adding = self._state.adding
        self.email = self.email.strip().lower()
        # Set by set_password(), not by the upgrade of the hash at sign-in.
        new_password = not adding and self._password is not None
        ends_sign_ins = new_password or (not adding and not self.is_active)
        if new_password:
            self.temporary_password_expires_at = None
            if (update_fields := kwargs.get("update_fields")) is not None:
                kwargs["update_fields"] = {*update_fields, "temporary_password_expires_at"}
        if not (adding or args or kwargs.get("update_fields") or kwargs.get("force_insert")):
            # An instance read before a sign-out, or before a temporary password was given, must
            # not write the old values back.
            kept = {"session_epoch"}
            if not new_password:
                kept.add("temporary_password_expires_at")
                # Unchanged since it was read, so maybe no longer the one in the database.
                if self.__dict__.get("password") == getattr(self, "_stored_password", None):
                    kept.add("password")
            deferred = self.get_deferred_fields()
            kwargs["update_fields"] = [
                field.name
                for field in self._meta.concrete_fields
                if not field.primary_key
                and field.name not in kept
                and field.attname not in deferred
            ]
        with transaction.atomic():
            super().save(*args, **kwargs)
            written = kwargs.get("update_fields")
            if written is None or "password" in written:
                self._stored_password = self.__dict__.get("password")
            if ends_sign_ins:
                from tirocinio.services.common.accounts import (
                    sign_out_everywhere,  # It imports this module.
                )

                sign_out_everywhere(self)


class Company(UUIDModel):
    class AgreementStatus(models.TextChoices):
        ACTIVE = "ACTIVE"
        INACTIVE = "INACTIVE"

    name = models.CharField(max_length=200)
    vat_number = models.CharField(max_length=20, unique=True)
    city = models.CharField(max_length=100, null=True, blank=True)
    website = models.URLField(
        null=True, blank=True, validators=[URLValidator(schemes=["http", "https"])]
    )
    description = models.TextField(null=True, blank=True)
    agreement_status = models.CharField(
        max_length=16, choices=AgreementStatus, default=AgreementStatus.ACTIVE
    )
    delegate = models.OneToOneField(User, on_delete=models.PROTECT, related_name="company")


class StudentProfile(models.Model):
    user = models.OneToOneField(
        User, primary_key=True, on_delete=models.CASCADE, related_name="student_profile"
    )
    student_number = models.CharField(max_length=20, unique=True)
    degree_level = models.CharField(max_length=16, choices=DegreeLevel)
    hard_skills = models.JSONField(default=list, blank=True)
    soft_skills = models.JSONField(default=list, blank=True)
    professor = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="followed_students"
    )


class InternshipHoursSettings(models.Model):
    """Single row (id=1) with the default hours per degree level."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    bachelor = models.PositiveIntegerField(default=300)
    master = models.PositiveIntegerField(default=450)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(id=1), name="hours_settings_single_row"),
            models.CheckConstraint(
                condition=Q(bachelor__gt=0) & Q(master__gt=0), name="default_hours_positive"
            ),
        ]


class Offer(UUIDModel):
    class Status(models.TextChoices):
        OPEN = "OPEN"
        CLOSED = "CLOSED"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="offers")
    title = models.CharField(max_length=200)
    description = models.TextField()
    degree_level = models.CharField(max_length=16, choices=DegreeLevel)
    required_hours = models.PositiveIntegerField()
    hard_skills = models.JSONField(default=list, blank=True)
    soft_skills = models.JSONField(default=list, blank=True)
    location = models.CharField(max_length=200, null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status, default=Status.OPEN)
    # The skills, one per line, for the search: searching the JSON lists would tell accents apart,
    # unlike every other search, and would match their punctuation. Maintained by save(), so never
    # change the skills through QuerySet.update().
    skills_search = models.TextField(blank=True, default="", editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(required_hours__gt=0), name="offer_hours_positive")
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.skills_search = "\n".join([*self.hard_skills, *self.soft_skills])
        if (update_fields := kwargs.get("update_fields")) is not None:
            kwargs["update_fields"] = {*update_fields, "skills_search"}
        super().save(*args, **kwargs)


class Proposal(UUIDModel):
    student = models.ForeignKey(User, on_delete=models.PROTECT, related_name="received_proposals")
    professor = models.ForeignKey(User, on_delete=models.PROTECT, related_name="sent_proposals")
    offer = models.ForeignKey(Offer, on_delete=models.PROTECT, related_name="proposals")
    message = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Internship(UUIDModel):
    class Status(models.TextChoices):
        PENDING_PROFESSOR = "PENDING_PROFESSOR"
        PENDING_COMPANY = "PENDING_COMPANY"
        ACTIVE = "ACTIVE"
        REJECTED = "REJECTED"
        CANCELLED = "CANCELLED"
        COMPLETED = "COMPLETED"
        INTERRUPTED = "INTERRUPTED"  # Stopped by an administrator while active.

    class RejectedBy(models.TextChoices):
        PROFESSOR = "PROFESSOR"
        COMPANY = "COMPANY"

    OPEN_STATUSES = (Status.PENDING_PROFESSOR, Status.PENDING_COMPANY, Status.ACTIVE)

    student = models.ForeignKey(User, on_delete=models.PROTECT, related_name="internships")
    # Who the request was sent to: history, never a permission. "The professor of the student" is
    # always StudentProfile.professor.
    professor = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="supervised_internships"
    )
    offer = models.ForeignKey(Offer, on_delete=models.PROTECT, related_name="internships")
    status = models.CharField(max_length=20, choices=Status, default=Status.PENDING_PROFESSOR)
    required_hours = models.PositiveIntegerField()  # Copied from the offer at request time.
    requested_at = models.DateTimeField(auto_now_add=True)
    # Kept after a cancellation: the company only sees the requests that had reached it.
    professor_approved_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)  # Time of the final approval.
    interrupted_at = models.DateTimeField(null=True, blank=True)
    interruption_reason = models.TextField(null=True, blank=True)
    rejection_reason = models.TextField(null=True, blank=True)
    rejected_by = models.CharField(max_length=16, choices=RejectedBy, null=True, blank=True)
    # Equals the student id while the internship is open: one open internship per student.
    # Maintained by save(), so never change `status` through QuerySet.update().
    open_student_id = models.UUIDField(null=True, unique=True, editable=False)

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.open_student_id = self.student_id if self.status in self.OPEN_STATUSES else None
        if (update_fields := kwargs.get("update_fields")) is not None:
            kwargs["update_fields"] = {*update_fields, "open_student_id"}
        super().save(*args, **kwargs)


class RegisterEntry(UUIDModel):
    class Status(models.TextChoices):
        PENDING = "PENDING"
        APPROVED = "APPROVED"
        REJECTED = "REJECTED"

    internship = models.ForeignKey(Internship, on_delete=models.PROTECT, related_name="entries")
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    minutes = models.PositiveIntegerField()
    activity = models.CharField(max_length=1000)
    status = models.CharField(max_length=16, choices=Status, default=Status.PENDING)
    rejection_reason = models.TextField(null=True, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    # To be raised at every change of content or status, also with QuerySet.update(): an approval
    # names the version it has seen.
    version = models.PositiveIntegerField(default=1, editable=False)

    class Meta:
        ordering = ["date", "start_time"]
        indexes = [models.Index(fields=["internship", "date", "start_time"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(end_time__gt=F("start_time")), name="entry_end_after_start"
            )
        ]


class Notification(UUIDModel):
    class Type(models.TextChoices):
        HOURS_REACHED = "HOURS_REACHED"
        # A waiting request was deleted: its offer closed or the agreement ended.
        INTERNSHIP_REQUEST_REMOVED = "INTERNSHIP_REQUEST_REMOVED"
        INTERNSHIP_INTERRUPTED = "INTERNSHIP_INTERRUPTED"
        PASSWORD_RESET_BY_ADMIN = "PASSWORD_RESET_BY_ADMIN"  # noqa: S105
        PROFESSOR_CHANGED = "PROFESSOR_CHANGED"  # To a student handed over.
        STUDENTS_ASSIGNED = "STUDENTS_ASSIGNED"  # To the professor who takes over.
        PROFESSOR_DEACTIVATED = "PROFESSOR_DEACTIVATED"  # To the other administrators.
        ACCOUNT_DEACTIVATED = "ACCOUNT_DEACTIVATED"  # Read if the account is reactivated.
        DELEGATE_REPLACED = "DELEGATE_REPLACED"
        # To the other administrators.
        ADMIN_DEACTIVATED = "ADMIN_DEACTIVATED"
        ADMIN_PASSWORD_RESET = "ADMIN_PASSWORD_RESET"  # noqa: S105

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    type = models.CharField(max_length=32, choices=Type)
    internship = models.ForeignKey(Internship, null=True, blank=True, on_delete=models.CASCADE)
    # For the text of the notifications about a request or an internship that ended.
    offer = models.ForeignKey(Offer, null=True, blank=True, on_delete=models.CASCADE)
    # The professor the text names: the new one of a student, or the one deactivated. Never a
    # student, so that erasing one leaves nothing about them in the notifications of others.
    professor = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.CASCADE)
    # The administrator it happened to, and the one who did it.
    administrator = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    actor = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        # Once per internship. Without one (a removed request) NULLs never collide.
        constraints = [
            models.UniqueConstraint(fields=["internship", "type"], name="one_notification_per_type")
        ]


class Feedback(UUIDModel):
    internship = models.ForeignKey(Internship, on_delete=models.PROTECT, related_name="feedback")
    author = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)


class LoginThrottle(models.Model):
    """Sign-in attempts of one address or account in the current window."""

    key = models.CharField(max_length=64, primary_key=True)  # SHA-256, no personal data.
    # SHA-256 of the account the attempts are on, if any: to reset them from every network.
    account = models.CharField(max_length=64, blank=True, default="", db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)


class LoginSession(models.Model):
    """A sign-in with password, known to the browser by an HttpOnly cookie. Only `authorize` and
    the sign-out use it: the API needs an access token."""

    digest = models.CharField(max_length=64, primary_key=True)  # SHA-256 of the cookie.
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    session_epoch = models.PositiveIntegerField()
    authenticated_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)


class CodeLogin(models.Model):
    """The sign-in a pending authorization code comes from."""

    code_checksum = models.CharField(max_length=64, primary_key=True)
    session_epoch = models.PositiveIntegerField()
    authenticated_at = models.DateTimeField(db_index=True)


class RefreshFamily(models.Model):
    """The sign-in a chain of rotated refresh tokens comes from."""

    family = models.UUIDField(primary_key=True)
    session_epoch = models.PositiveIntegerField()
    authenticated_at = models.DateTimeField(db_index=True)


class AccessEpoch(models.Model):
    """The epoch an access token was issued in."""

    token_checksum = models.CharField(max_length=64, primary_key=True)
    session_epoch = models.PositiveIntegerField()
    expires_at = models.DateTimeField(db_index=True)
