"""Operations of the administrator only.

Rows are locked in this order: users, company, offer, student profile, internship. A delegate
and the replacement of a delegate lock the company before the delegate.
"""

import logging
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import quote
from uuid import UUID

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_grant_model, get_refresh_token_model

from tirocinio.models import (
    Company,
    Feedback,
    Internship,
    InternshipHoursSettings,
    Notification,
    OneTimeToken,
    PendingRegistration,
    Proposal,
    RegisterEntry,
    Role,
    StudentProfile,
    User,
)
from tirocinio.rules import RuleViolation
from tirocinio.services.common import accounts, catalog, internships, lookups
from tirocinio.throttle import reset_attempts

logger = logging.getLogger(__name__)


INVITATION_LIFETIME = timedelta(days=7)


MAX_INVITATION_EMAILS = 3  # Resends per recipient, every window.


USER_SORT = {
    "lastName": "last_name",
    "firstName": "first_name",
    "email": "email",
    "status": "status",
}


def managed_users() -> QuerySet[User]:
    return User.objects.select_related("company", "student_profile")


def list_users(role: str | None, query: lookups.PageQuery) -> lookups.Page[User]:
    users = managed_users()
    if role:
        users = users.filter(role=role)
    users = lookups.search(
        users, query.q, ("first_name", "last_name", "email", "student_profile__student_number")
    )
    return lookups.page_of(users, query, USER_SORT, ("last_name", "first_name"))


def _issue_invitation(user: User) -> str:
    """Only the last link works."""
    token = secrets.token_urlsafe(32)
    OneTimeToken.objects.filter(user=user, purpose=OneTimeToken.Purpose.INVITATION).delete()
    OneTimeToken.objects.create(
        user=user,
        purpose=OneTimeToken.Purpose.INVITATION,
        token_hash=accounts.checksum(token),
        expires_at=timezone.now() + INVITATION_LIFETIME,
    )
    return token


def new_invited_user(email: str, first_name: str, last_name: str, role: str) -> tuple[User, str]:
    """An account without password and the token of its invitation. Call it in a transaction."""
    email = email.strip().lower()
    if User.objects.filter(email=email).exists():
        raise RuleViolation("EMAIL_ALREADY_USED", "email")
    try:
        with transaction.atomic():
            user = User.objects.create_user(
                email, role=role, first_name=first_name, last_name=last_name
            )
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("EMAIL_ALREADY_USED", "email") from None
    return user, _issue_invitation(user)


@transaction.atomic
def invite(email: str, first_name: str, last_name: str, role: str) -> tuple[User, str]:
    return new_invited_user(email, first_name, last_name, role)


@transaction.atomic
def reinvite(user_id: str) -> tuple[str, str]:
    """A new link for who has not accepted yet: the address and the token."""
    users = User.objects.select_for_update().exclude(role=Role.STUDENT)
    user = lookups.get(users, user_id)
    if user.status == User.Status.ACTIVE:
        raise RuleViolation("INVITATION_ALREADY_ACCEPTED")
    if user.status == User.Status.DISABLED:
        raise RuleViolation("USER_DEACTIVATED")
    accounts.limit(f"invitation-email:{user.pk}", MAX_INVITATION_EMAILS)
    return user.email, _issue_invitation(user)


def _send(kind: str, email: str, subject: str, text: str) -> None:
    """Run after the answer, so after the commit. Only the type of an error is logged: the message
    of a mail error holds the address."""
    try:
        send_mail(subject, text, None, [email])
    except Exception as error:
        logger.error("%s email not sent: %s", kind, type(error).__name__)


def _link(token: str) -> str:
    return f"{settings.FRONTEND_URL}/invito#token={quote(token, safe='')}"


# The texts are fixed: nothing typed by anyone goes into them.
def send_invitation(email: str, token: str) -> None:
    _send(
        "Invitation",
        email,
        "Invito a Tirocinio Smart",
        "Sei stato invitato su Tirocinio Smart. Per attivare l'account apri questo link, "
        f"valido 7 giorni:\n\n{_link(token)}",
    )


def send_reactivation(email: str, token: str) -> None:
    _send(
        "Reactivation",
        email,
        "Il tuo account Tirocinio Smart è stato riattivato",
        "Il tuo account è stato riattivato. Per usarlo scegli una nuova password con questo link, "
        f"valido 7 giorni:\n\n{_link(token)}",
    )


def send_deactivation(email: str) -> None:
    _send(
        "Deactivation",
        email,
        "Tirocinio Smart: account disattivato",
        "Il tuo account su Tirocinio Smart è stato disattivato. Se non te lo aspettavi, "
        "contatta l'ateneo.",
    )


def send_delegate_revocation(email: str) -> None:
    _send(
        "Delegate revocation",
        email,
        "Tirocinio Smart: non sei più il delegato",
        "Il tuo accesso come delegato aziendale su Tirocinio Smart è stato revocato. Se non te lo "
        "aspettavi, contatta l'ateneo.",
    )


def _lock_administrators(admin: User) -> None:
    """Locks the active administrators, always in the same order, and checks that the one acting is
    still among them: two of them cannot deactivate each other at the same time."""
    active = User.objects.select_for_update().filter(role=Role.ADMIN, status=User.Status.ACTIVE)
    if admin.pk not in [user.pk for user in active.order_by("pk")]:
        raise RuleViolation("FORBIDDEN")


def _hand_over(professor: User, replacement_id: UUID | None) -> None:
    """Moves the students of a professor, and their open internships, to another one."""
    profiles = StudentProfile.objects.filter(professor=professor)
    internships = Internship.objects.filter(
        professor=professor, status__in=Internship.OPEN_STATUSES
    )
    replacement = list(
        User.objects.select_for_update()
        .filter(pk=replacement_id, role=Role.PROFESSOR, status=User.Status.ACTIVE)
        .exclude(pk=professor.pk)
    )
    followed = list(profiles.select_for_update())
    open_ones = list(internships.select_for_update())
    if not (followed or open_ones):
        return
    if replacement_id is None:
        raise RuleViolation("REPLACEMENT_PROFESSOR_REQUIRED")
    if not replacement:
        raise RuleViolation("VALIDATION_ERROR", "replacementProfessorId")
    profiles.update(professor_id=replacement_id)
    internships.update(professor_id=replacement_id)


@transaction.atomic
def deactivate(admin: User, user_id: str, replacement_id: UUID | None) -> tuple[User, str | None]:
    """Ends every sign-in and token of a professor or administrator. Safe to repeat.

    Also returns the address to warn: that of a professor deactivated now, who could otherwise be
    replaced by an account of somebody else without knowing."""
    _lock_administrators(admin)
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.pk == admin.pk:
        raise RuleViolation("CANNOT_DEACTIVATE_SELF")
    if user.role == Role.STUDENT:
        raise RuleViolation("STUDENT_MUST_BE_ERASED")
    # A replaced delegate is already deactivated.
    if user.role == Role.COMPANY and user.status != User.Status.DISABLED:
        raise RuleViolation("DELEGATE_CANNOT_BE_DEACTIVATED")
    warned = None
    if user.status != User.Status.DISABLED:
        if user.role == Role.PROFESSOR:
            _hand_over(user, replacement_id)
        user.status = User.Status.DISABLED
        user.save(update_fields=["status"])  # Signs the user out everywhere.
        user.one_time_tokens.all().delete()
        if user.role == Role.PROFESSOR:
            warned = user.email
    return managed_users().get(pk=user.pk), warned


def retire_delegate(user: User) -> None:
    """Takes every access from a replaced delegate. One who never accepted the invitation is
    deleted, and the email is free again. Otherwise the account stays: it signs the feedback."""
    if user.status == User.Status.INVITED:
        user.delete()  # With its invitation.
        return
    user.status = User.Status.DISABLED
    user.save(update_fields=["status"])  # Signs the user out everywhere.
    user.one_time_tokens.all().delete()


@transaction.atomic
def reactivate(admin: User, user_id: str) -> tuple[User, str]:
    """Back to INVITED, without a password: a new one is chosen with the link sent by email. Also
    returns the token of the link."""
    _lock_administrators(admin)
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.status != User.Status.DISABLED:
        raise RuleViolation("USER_NOT_DEACTIVATED")
    if user.role == Role.COMPANY and not Company.objects.filter(delegate=user).exists():
        raise RuleViolation("DELEGATE_REPLACED")  # It would be a company account of none.
    # The old password goes: whoever knew it when the account was deactivated cannot use it.
    User.objects.filter(pk=user.pk).update(status=User.Status.INVITED, password=make_password(None))
    user.one_time_tokens.all().delete()
    token = _issue_invitation(user)
    return managed_users().get(pk=user.pk), token


@transaction.atomic
def erase_student(admin: User, user_id: str, confirm_email: str) -> None:
    """Deletes a student and everything about them. It cannot be undone, so the email of the student
    must be typed again, and a student with an internship under way is refused."""
    _lock_administrators(admin)
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.role != Role.STUDENT:
        raise RuleViolation("NOT_A_STUDENT")
    if confirm_email.strip().lower() != user.email:
        raise RuleViolation("CONFIRMATION_MISMATCH", "confirmEmail")
    list(StudentProfile.objects.select_for_update().filter(user=user))
    internships = Internship.objects.filter(student=user)
    locked = list(internships.select_for_update())
    if any(i.status == Internship.Status.ACTIVE for i in locked):
        raise RuleViolation("STUDENT_HAS_ACTIVE_INTERNSHIP")
    accounts.sign_out_everywhere(user)

    Feedback.objects.filter(internship__student=user).delete()
    Notification.objects.filter(Q(user=user) | Q(internship__student=user)).delete()
    RegisterEntry.objects.filter(internship__student=user).delete()
    internships.delete()
    Proposal.objects.filter(student=user).delete()
    StudentProfile.objects.filter(user=user).delete()
    PendingRegistration.objects.filter(email=user.email).delete()
    for model in (get_grant_model(), get_refresh_token_model(), get_access_token_model()):
        model.objects.filter(user=user).delete()
    reset_attempts(f"user:{user.pk}")
    reset_attempts(f"reset-email:user:{user.pk}")
    reset_attempts(f"password:{user.pk}")
    user.delete()  # With its sign-ins and email tokens.
    logger.warning("A student has been erased by administrator %s", admin.pk)


@transaction.atomic
def set_student_number(user_id: str, student_number: str) -> User:
    """Correction by an administrator."""
    profiles = StudentProfile.objects.select_for_update()
    profile = profiles.get(user_id=lookups.uuid_of(user_id, StudentProfile))
    if StudentProfile.objects.filter(student_number=student_number).exclude(pk=profile.pk).exists():
        raise RuleViolation("STUDENT_NUMBER_TAKEN", "studentNumber")
    profile.student_number = student_number
    try:
        with transaction.atomic():
            profile.save(update_fields=["student_number"])
    except IntegrityError:
        raise RuleViolation("STUDENT_NUMBER_TAKEN", "studentNumber") from None
    return managed_users().get(pk=profile.pk)


COMPANY_SORT = {"name": "name", "city": "city", "agreementStatus": "agreement_status"}


def companies() -> QuerySet[Company]:
    return Company.objects.select_related("delegate")


def list_companies(status: str | None, query: lookups.PageQuery) -> lookups.Page[Company]:
    found = companies()
    if status:
        found = found.filter(agreement_status=status)
    found = lookups.search(found, query.q, ("name", "city", "vat_number"))
    return lookups.page_of(found, query, COMPANY_SORT, ("name",))


def normalize_vat_number(value: str) -> str:
    """One spelling for each number: without spaces, in uppercase."""
    return "".join(value.split()).upper()


@transaction.atomic
def create_company(data: dict[str, Any], delegate: dict[str, str]) -> tuple[Company, str]:
    """The company, born with an active agreement, and the invitation of its delegate."""
    data["vat_number"] = normalize_vat_number(data["vat_number"])
    if Company.objects.filter(vat_number=data["vat_number"]).exists():
        raise RuleViolation("VAT_NUMBER_ALREADY_USED", "vatNumber")
    user, token = new_invited_user(role=Role.COMPANY, **delegate)
    try:
        with transaction.atomic():
            company = Company.objects.create(delegate=user, **data)
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("VAT_NUMBER_ALREADY_USED", "vatNumber") from None
    return company, token


@transaction.atomic
def replace_delegate(company_id: str, delegate: dict[str, str]) -> tuple[Company, str, str]:
    """Invites a new delegate of the company, and takes every access from the previous one. The new
    one needs an email that no account has.

    Also returns the token of the invitation and the address of the previous delegate, to warn."""
    company_pk = lookups.uuid_of(company_id, Company)
    previous_id = Company.objects.values_list("delegate_id", flat=True).get(pk=company_pk)
    # The company first, then the delegate: the same order as the writes of the delegate.
    company = Company.objects.select_for_update().get(pk=company_pk)
    if company.delegate_id != previous_id:
        raise RuleViolation("DELEGATE_REPLACED")  # By another request, meanwhile.
    previous = User.objects.select_for_update().get(pk=previous_id)
    user, token = new_invited_user(role=Role.COMPANY, **delegate)
    company.delegate = user
    company.save(update_fields=["delegate"])
    previous_email = previous.email  # Read before the account may be deleted.
    retire_delegate(previous)
    return companies().get(pk=company.pk), token, previous_email


@transaction.atomic
def set_agreement(company_id: str, status: str) -> Company:
    company = lookups.get(Company.objects.select_for_update(), company_id)
    company.agreement_status = status
    company.save(update_fields=["agreement_status"])
    if status == Company.AgreementStatus.INACTIVE:
        catalog.remove_pending(offer__company=company)
    return companies().get(pk=company.pk)


@transaction.atomic
def set_default_hours(bachelor: int, master: int) -> InternshipHoursSettings:
    row, _ = InternshipHoursSettings.objects.update_or_create(
        pk=1, defaults={"bachelor": bachelor, "master": master}
    )
    return row


@transaction.atomic
def interrupt(admin: User, internship_id: str, reason: str) -> Internship:
    """Stops an active internship for good, and tells the student. The register stays as it is."""
    found = internships.lock_internship(admin, internship_id)
    if found.status != Internship.Status.ACTIVE:
        raise RuleViolation("INTERNSHIP_NOT_ACTIVE")
    found.status = Internship.Status.INTERRUPTED
    found.interrupted_at = timezone.now()
    found.interruption_reason = reason
    found.save()
    Notification.objects.create(
        user_id=found.student_id,
        type=Notification.Type.INTERNSHIP_INTERRUPTED,
        internship=found,
        offer_id=found.offer_id,
    )
    return internships.internship(admin, internship_id)
