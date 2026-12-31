"""Operations of the administrator only.

Rows are locked in this order: users, company, offer, student profile, internship. A delegate
and the replacement of a delegate lock the company before the delegate.
"""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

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
    Proposal,
    RegisterEntry,
    Role,
    StudentProfile,
    User,
)
from tirocinio.rules import RuleViolation
from tirocinio.services.common import (
    accounts,
    audit,
    catalog,
    internships,
    lookups,
    temporary_passwords,
)
from tirocinio.throttle import reset_attempts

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


def _new_user(email: str, first_name: str, last_name: str, role: str) -> User:
    """An account still without a password. Call it in a transaction."""
    email = email.strip().lower()
    if User.objects.filter(email=email).exists():
        raise RuleViolation("EMAIL_ALREADY_USED", "email")
    try:
        with transaction.atomic():
            return User.objects.create_user(
                email, role=role, first_name=first_name, last_name=last_name
            )
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("EMAIL_ALREADY_USED", "email") from None


def _number_taken(student_number: str) -> bool:
    return StudentProfile.objects.filter(student_number=student_number).exists()


def _new_profile(
    user: User,
    student_number: str,
    degree_level: str,
    hard_skills: list[str],
    soft_skills: list[str],
    professor_id: UUID | None,
) -> None:
    professor = None
    if professor_id is not None:
        # Locked, so that it is not deactivated while the student is given to it.
        professor = internships.professors().select_for_update().filter(pk=professor_id).first()
        if professor is None:
            raise RuleViolation("VALIDATION_ERROR", "professorId")
    if _number_taken(student_number):
        raise RuleViolation("STUDENT_NUMBER_TAKEN", "studentNumber")
    try:
        with transaction.atomic():
            StudentProfile.objects.create(
                user=user,
                student_number=student_number,
                degree_level=degree_level,
                hard_skills=catalog.clean_skills(hard_skills),
                soft_skills=catalog.clean_skills(soft_skills),
                professor=professor,
            )
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("STUDENT_NUMBER_TAKEN", "studentNumber") from None


@transaction.atomic
def create_user(
    admin: User,
    email: str,
    first_name: str,
    last_name: str,
    role: str,
    profile: dict[str, Any] | None = None,
) -> tuple[User, temporary_passwords.Credential]:
    """A professor, an administrator or a student with their profile. The temporary password is
    for the administrator to hand over."""
    user = _new_user(email, first_name, last_name, role)
    if role == Role.STUDENT:
        _new_profile(user, **profile)
    credential = temporary_passwords.issue(user)
    _record_on(admin, "create", user)
    return managed_users().get(pk=user.pk), credential


def _record_on(admin: User, verb: str, user: User, **ids: UUID) -> None:
    """The action names the role of the account; the id of a student is left out."""
    role = "delegate" if user.role == Role.COMPANY else user.role.lower()
    if user.role != Role.STUDENT:
        ids = {"user": user.pk, **ids}
    audit.record(admin, f"{verb}_{role}", **ids)


def _notify(recipients: Iterable[UUID], kind: Notification.Type, **about: Any) -> None:
    """Call it in the transaction of what it tells about."""
    Notification.objects.bulk_create(
        Notification(user_id=recipient, type=kind, **about) for recipient in recipients
    )


def _other_administrators(admin: User) -> QuerySet:
    active = User.objects.filter(role=Role.ADMIN, status=User.Status.ACTIVE)
    return active.exclude(pk=admin.pk).values_list("pk", flat=True)


def _issue_for_existing(admin: User, user: User) -> temporary_passwords.Credential:
    credential = temporary_passwords.issue(user)
    _notify([user.pk], Notification.Type.PASSWORD_RESET_BY_ADMIN)
    # Who was refused for too many attempts can use the new password at once, from any network.
    # The limit of an address over all the accounts stays.
    reset_attempts(f"user:{user.pk}")
    if user.role == Role.ADMIN:
        _tell_administrators(admin, Notification.Type.ADMIN_PASSWORD_RESET, user)
    return credential


def _tell_administrators(actor: User, kind: Notification.Type, administrator: User) -> None:
    """Who else administers is told what happened to one of them, and by whom."""
    others = _other_administrators(actor).exclude(pk=administrator.pk)
    _notify(others, kind, administrator=administrator, actor=actor)


@transaction.atomic
def reset_password(admin: User, user_id: str) -> tuple[User, temporary_passwords.Credential]:
    """For who forgot the password: the old one stops working and every sign-in ends."""
    _lock_administrators(admin)
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.pk == admin.pk:
        raise RuleViolation("CANNOT_RESET_SELF")
    if user.status == User.Status.DISABLED:
        raise RuleViolation("USER_DEACTIVATED")
    credential = _issue_for_existing(admin, user)
    _record_on(admin, "reset_password", user)
    return managed_users().get(pk=user.pk), credential


def _lock_administrators(admin: User) -> None:
    """Locks the active administrators, always in the same order, and checks that the one acting is
    still among them: two of them cannot deactivate each other at the same time."""
    active = User.objects.select_for_update().filter(role=Role.ADMIN, status=User.Status.ACTIVE)
    if admin.pk not in [user.pk for user in active.order_by("pk")]:
        raise RuleViolation("FORBIDDEN")


def _hand_over(professor: User, replacement_id: UUID | None) -> set[UUID]:
    """Moves the students of a professor, and their open internships, to another one. Returns
    those students."""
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
        return set()
    if replacement_id is None:
        raise RuleViolation("REPLACEMENT_PROFESSOR_REQUIRED")
    if not replacement:
        raise RuleViolation("VALIDATION_ERROR", "replacementProfessorId")
    profiles.update(professor_id=replacement_id)
    internships.update(professor_id=replacement_id)
    return {row.user_id for row in followed} | {row.student_id for row in open_ones}


@transaction.atomic
def deactivate(admin: User, user_id: str, replacement_id: UUID | None) -> User:
    """Ends every sign-in and token of a professor or administrator. Safe to repeat.

    The deactivation of a professor is told to the students handed over, to who takes them over
    and to the other administrators, so that it does not go unnoticed."""
    _lock_administrators(admin)
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.pk == admin.pk:
        raise RuleViolation("CANNOT_DEACTIVATE_SELF")
    if user.role == Role.STUDENT:
        raise RuleViolation("STUDENT_MUST_BE_ERASED")
    # A replaced delegate is already deactivated.
    if user.role == Role.COMPANY and user.status != User.Status.DISABLED:
        raise RuleViolation("DELEGATE_CANNOT_BE_DEACTIVATED")
    if user.status != User.Status.DISABLED:
        students = _hand_over(user, replacement_id) if user.role == Role.PROFESSOR else set()
        user.status = User.Status.DISABLED
        user.save(update_fields=["status"])  # Signs the user out everywhere.
        if user.role == Role.PROFESSOR:
            if students:
                _notify(students, Notification.Type.PROFESSOR_CHANGED, professor_id=replacement_id)
                _notify([replacement_id], Notification.Type.STUDENTS_ASSIGNED, professor=user)
            others = _other_administrators(admin)
            _notify(others, Notification.Type.PROFESSOR_DEACTIVATED, professor=user)
            _notify([user.pk], Notification.Type.ACCOUNT_DEACTIVATED)
        elif user.role == Role.ADMIN:
            _tell_administrators(admin, Notification.Type.ADMIN_DEACTIVATED, user)
        replaced = {"replacement": replacement_id} if students else {}
        _record_on(admin, "deactivate", user, **replaced)
    return managed_users().get(pk=user.pk)


def retire_delegate(user: User) -> None:
    """Takes every access from a replaced delegate. One who never signed in is deleted, and the
    email is free again. Otherwise the account stays: it signs the feedback."""
    if user.must_change_password and user.last_login is None:
        user.delete()
        return
    user.status = User.Status.DISABLED
    user.save(update_fields=["status"])  # Signs the user out everywhere.


@transaction.atomic
def reactivate(admin: User, user_id: str) -> tuple[User, temporary_passwords.Credential]:
    """Active again, with a temporary password: whoever knew the old one cannot use it."""
    _lock_administrators(admin)
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.status != User.Status.DISABLED:
        raise RuleViolation("USER_NOT_DEACTIVATED")
    if user.role == Role.COMPANY and not Company.objects.filter(delegate=user).exists():
        raise RuleViolation("DELEGATE_REPLACED")  # It would be a company account of none.
    user.status = User.Status.ACTIVE
    user.save(update_fields=["status"])
    credential = _issue_for_existing(admin, user)
    _record_on(admin, "reactivate", user)
    return managed_users().get(pk=user.pk), credential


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
    for model in (get_grant_model(), get_refresh_token_model(), get_access_token_model()):
        model.objects.filter(user=user).delete()
    reset_attempts(f"user:{user.pk}")
    audit.record(admin, "erase_student")
    user.delete()  # With its sign-ins.


@transaction.atomic
def set_student_number(admin: User, user_id: str, student_number: str) -> User:
    """Correction by an administrator."""
    profiles = StudentProfile.objects.select_for_update()
    profile = profiles.get(user_id=lookups.uuid_of(user_id, StudentProfile))
    if StudentProfile.objects.filter(student_number=student_number).exclude(pk=profile.pk).exists():
        raise RuleViolation("STUDENT_NUMBER_TAKEN", "studentNumber")
    changed = profile.student_number != student_number
    profile.student_number = student_number
    try:
        with transaction.atomic():
            profile.save(update_fields=["student_number"])
    except IntegrityError:
        raise RuleViolation("STUDENT_NUMBER_TAKEN", "studentNumber") from None
    if changed:
        audit.record(admin, "set_student_number")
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
def create_company(
    admin: User, data: dict[str, Any], delegate: dict[str, str]
) -> tuple[Company, temporary_passwords.Credential]:
    """The company, born with an active agreement, and the account of its delegate."""
    data["vat_number"] = normalize_vat_number(data["vat_number"])
    if Company.objects.filter(vat_number=data["vat_number"]).exists():
        raise RuleViolation("VAT_NUMBER_ALREADY_USED", "vatNumber")
    user = _new_user(role=Role.COMPANY, **delegate)
    credential = temporary_passwords.issue(user)
    try:
        with transaction.atomic():
            company = Company.objects.create(delegate=user, **data)
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("VAT_NUMBER_ALREADY_USED", "vatNumber") from None
    audit.record(admin, "create_company", company=company.pk, user=user.pk)
    return company, credential


@transaction.atomic
def replace_delegate(
    admin: User, company_id: str, delegate: dict[str, str]
) -> tuple[Company, temporary_passwords.Credential]:
    """Gives the company a new delegate, and takes every access from the previous one. The new
    one needs an email that no account has.

    Who has to do with the company through an open internship, and the other administrators, are
    told: the previous delegate cannot sign in any more, so nothing would reach them."""
    _lock_administrators(admin)  # Users are locked first.
    company_pk = lookups.uuid_of(company_id, Company)
    previous_id = Company.objects.values_list("delegate_id", flat=True).get(pk=company_pk)
    # The company first, then the delegate: the same order as the writes of the delegate.
    company = Company.objects.select_for_update().get(pk=company_pk)
    if company.delegate_id != previous_id:
        raise RuleViolation("DELEGATE_REPLACED")  # By another request, meanwhile.
    previous = User.objects.select_for_update().get(pk=previous_id)
    ids = {"company": company.pk, "previous": previous.pk}  # It may be deleted below.
    user = _new_user(role=Role.COMPANY, **delegate)
    credential = temporary_passwords.issue(user)
    company.delegate = user
    company.save(update_fields=["delegate"])
    retire_delegate(previous)
    open_ones = Internship.objects.filter(
        offer__company=company, status__in=Internship.OPEN_STATUSES
    )
    students = set(open_ones.values_list("student_id", flat=True))
    # Their professor now, never the one recorded in the internship.
    followers = StudentProfile.objects.filter(
        user_id__in=students, professor__status=User.Status.ACTIVE
    )
    recipients = students | set(followers.values_list("professor_id", flat=True))
    recipients |= set(_other_administrators(admin))
    _notify(recipients, Notification.Type.DELEGATE_REPLACED, company=company)
    audit.record(admin, "replace_delegate", user=user.pk, **ids)
    return companies().get(pk=company.pk), credential


@transaction.atomic
def set_agreement(admin: User, company_id: str, status: str) -> Company:
    company = lookups.get(Company.objects.select_for_update(), company_id)
    if company.agreement_status != status:
        verb = "activate" if status == Company.AgreementStatus.ACTIVE else "end"
        audit.record(admin, f"{verb}_agreement", company=company.pk)
    company.agreement_status = status
    company.save(update_fields=["agreement_status"])
    if status == Company.AgreementStatus.INACTIVE:
        catalog.remove_pending(offer__company=company)
    return companies().get(pk=company.pk)


@transaction.atomic
def set_default_hours(admin: User, bachelor: int, master: int) -> InternshipHoursSettings:
    before = catalog.default_hours()
    if (before.bachelor, before.master) != (bachelor, master):
        audit.record(admin, "set_default_hours")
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
    audit.record(admin, "interrupt_internship")
    return internships.internship(admin, internship_id)
