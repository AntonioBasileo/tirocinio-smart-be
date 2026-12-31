"""Operations of the student only.

Rows are locked in this order: users, company, offer, student profile, internship. A delegate
and the replacement of a delegate lock the company before the delegate.

Sign-up: only the email first, then the data with the token of the link. The account is created
at the second step, so a sign-up never followed holds nothing. The first step tells nothing about
who is enrolled: same work and same answer for every email.
"""

import logging
import secrets
import unicodedata
from datetime import timedelta
from urllib.parse import quote
from uuid import UUID

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone

from tirocinio.models import Internship, PendingRegistration, Role, StudentProfile, User
from tirocinio.rules import RuleViolation, clean_skills
from tirocinio.services.common import accounts, catalog, internships
from tirocinio.throttle import register_attempt

logger = logging.getLogger(__name__)


LIFETIME = timedelta(hours=24)


MAX_EMAILS_PER_MAILBOX = 3  # Every window.


# High on purpose: a whole classroom can be behind the same address.
MAX_REQUESTS_PER_ADDRESS = 200


MAX_COMPLETIONS_PER_ADDRESS = 100


MAX_COMPLETIONS_PER_TOKEN = 10


def _mailbox(email: str) -> str:
    """For the limit, name+anything@domain is the mailbox name@domain."""
    local, _, domain = unicodedata.normalize("NFKC", email).lower().partition("@")
    return f"{local.partition('+')[0]}@{domain}"


def count_request(email: str, address: str) -> bool:
    """Whether an email may be sent, which the answer must not reveal."""
    network = accounts.network_of(address)
    if not register_attempt(
        f"register:{network}", MAX_REQUESTS_PER_ADDRESS, accounts.WINDOW_SECONDS
    ):
        return False
    return register_attempt(
        f"register-mail:{_mailbox(email)}", MAX_EMAILS_PER_MAILBOX, accounts.WINDOW_SECONDS
    )


def send_verification(email: str) -> None:
    """Run after the answer. The texts are fixed: nothing typed by anyone goes into them."""
    email = email.strip().lower()
    try:
        PendingRegistration.objects.filter(expires_at__lte=timezone.now()).delete()
        if User.objects.filter(email=email).exists():
            subject = "Hai già un account Tirocinio Smart"
            text = (
                "È stata chiesta una registrazione con questo indirizzo, che ha già un account. "
                "Se non ricordi la password usa il recupero password:\n\n"
                f"{settings.FRONTEND_URL}/password-dimenticata"
            )
        else:
            token = secrets.token_urlsafe(32)
            PendingRegistration.objects.create(
                email=email,
                token_hash=accounts.checksum(token),
                expires_at=timezone.now() + LIFETIME,
            )
            subject = "Completa la registrazione a Tirocinio Smart"
            text = (
                "Per completare la registrazione apri questo link, valido 24 ore:\n\n"
                f"{settings.FRONTEND_URL}/verifica-email#token={quote(token, safe='')}\n\n"
                "Se non l'hai chiesto tu, ignora questa email."
            )
        send_mail(subject, text, None, [email])
    except Exception as error:
        logger.error("Registration email not sent: %s", type(error).__name__)


def _number_taken(student_number: str) -> None:
    if StudentProfile.objects.filter(student_number=student_number).exists():
        raise RuleViolation("STUDENT_NUMBER_TAKEN", "studentNumber")


def complete(
    token: str,
    password: str,
    first_name: str,
    last_name: str,
    student_number: str,
    degree_level: str,
    hard_skills: list[str],
    soft_skills: list[str],
    address: str,
) -> None:
    """Creates the account and the profile. A refused request does not use the token."""
    network = accounts.network_of(address)
    accounts.limit(f"verify:{network}", MAX_COMPLETIONS_PER_ADDRESS)
    if not token.isascii():
        raise accounts.InvalidToken
    digest = accounts.checksum(token)
    accounts.limit(f"verify-token:{digest}", MAX_COMPLETIONS_PER_TOKEN)
    pending = PendingRegistration.objects.filter(expires_at__gt=timezone.now())
    record = pending.filter(token_hash=digest).first()
    if not record:
        raise accounts.InvalidToken
    hard_skills, soft_skills = clean_skills(hard_skills), clean_skills(soft_skills)
    new = User(email=record.email, first_name=first_name, last_name=last_name)
    accounts.check_new_password(password, new)

    with transaction.atomic():
        # Every sign-up of this email, always in the same order: two links followed at once
        # wait for each other.
        rows = pending.select_for_update().filter(email=record.email).order_by("pk")
        if record.pk not in [row.pk for row in rows]:
            raise accounts.InvalidToken
        if User.objects.filter(email=record.email).exists():
            raise accounts.InvalidToken
        _number_taken(student_number)  # Only now: the token and the password are good.
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    record.email,
                    password,
                    first_name=first_name,
                    last_name=last_name,
                    role=Role.STUDENT,
                    status=User.Status.ACTIVE,
                )
                StudentProfile.objects.create(
                    user=user,
                    student_number=student_number,
                    degree_level=degree_level,
                    hard_skills=hard_skills,
                    soft_skills=soft_skills,
                )
        except IntegrityError:  # Taken meanwhile.
            _number_taken(student_number)
            raise accounts.InvalidToken from None
        PendingRegistration.objects.filter(email=record.email).delete()


def profile_of(student: User) -> StudentProfile:
    return StudentProfile.objects.select_related("user", "professor").get(user=student)


@transaction.atomic
def update_profile(
    student: User, professor_id: UUID | None, hard_skills: list[str], soft_skills: list[str]
) -> StudentProfile:
    # The chosen professor first: a deactivation cannot happen in the meantime.
    chosen = list(internships.professors().select_for_update().filter(pk=professor_id))
    profile = StudentProfile.objects.select_for_update().get(user=student)
    if professor_id != profile.professor_id:
        if Internship.objects.filter(student=student, status__in=Internship.OPEN_STATUSES).exists():
            raise RuleViolation("PROFESSOR_LOCKED")
        if professor_id is not None and not chosen:
            raise RuleViolation("VALIDATION_ERROR", "professorId")
        profile.professor_id = professor_id
    profile.hard_skills = clean_skills(hard_skills)
    profile.soft_skills = clean_skills(soft_skills)
    profile.save(update_fields=["professor", "hard_skills", "soft_skills"])
    return profile_of(student)


@transaction.atomic
def request_internship(student: User, offer_id: UUID) -> Internship:
    profile = StudentProfile.objects.filter(user=student).first()
    if not profile or not profile.professor_id:
        raise RuleViolation("PROFESSOR_REQUIRED")
    # Locked first, in the same order as a deactivation.
    chosen = list(internships.professors().select_for_update().filter(pk=profile.professor_id))
    offer = internships.available_offer(offer_id, profile.degree_level)
    profile = StudentProfile.objects.select_for_update().get(user=student)
    if not chosen or profile.professor_id != chosen[0].pk:
        raise RuleViolation("PROFESSOR_REQUIRED")
    if Internship.objects.filter(student=student, status__in=Internship.OPEN_STATUSES).exists():
        raise RuleViolation("INTERNSHIP_ALREADY_OPEN")
    try:
        with transaction.atomic():
            created = Internship.objects.create(
                student=student,
                professor_id=profile.professor_id,
                offer=offer,
                required_hours=offer.required_hours,
            )
    except IntegrityError:
        raise RuleViolation("INTERNSHIP_ALREADY_OPEN") from None
    return internships.internship(student, str(created.pk))


@transaction.atomic
def cancel(student: User, internship_id: str) -> Internship:
    found = internships.lock_internship(student, internship_id)
    if found.status not in catalog.PENDING:
        raise RuleViolation("INTERNSHIP_STATE_INVALID")
    found.status = Internship.Status.CANCELLED
    found.save()
    return internships.internship(student, internship_id)
