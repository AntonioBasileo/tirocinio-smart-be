"""Operations of the administrator only.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_grant_model, get_refresh_token_model

from tirocinio_smart.models import (
    AppSettings,
    Feedback,
    HostOrganization,
    Internship,
    InternshipHoursSettings,
    Notification,
    Offer,
    Proposal,
    RegisterEntry,
    Role,
    TraineeProfile,
    User,
)
from tirocinio_smart.rules import RuleViolation
from tirocinio_smart.services.common import (
    accounts,
    app_settings,
    audit,
    catalog,
    internships,
    lookups,
    temporary_passwords,
)
from tirocinio_smart.services.common.notifications import notify
from tirocinio_smart.throttle import reset_attempts

USER_SORT = {
    "lastName": "last_name",
    "firstName": "first_name",
    "email": "email",
    "status": "status",
}


def managed_users() -> QuerySet[User]:
    return User.objects.select_related("host_organization", "trainee_profile")


def list_users(role: str | None, query: lookups.PageQuery) -> lookups.Page[User]:
    users = managed_users()
    if role:
        users = users.filter(role=role)
    users = lookups.search(
        users, query.q, ("first_name", "last_name", "email", "trainee_profile__trainee_code")
    )
    return lookups.page_of(users, query, USER_SORT, ("last_name", "first_name"))


def _new_user(email: str, first_name: str, last_name: str, role: str, **fields: Any) -> User:
    """An account still without a password. Call it in a transaction."""
    email = email.strip().lower()
    if User.objects.filter(email=email).exists():
        raise RuleViolation("EMAIL_ALREADY_USED", "email")
    try:
        with transaction.atomic():
            return User.objects.create_user(
                email, role=role, first_name=first_name, last_name=last_name, **fields
            )
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("EMAIL_ALREADY_USED", "email") from None


def _number_taken(trainee_code: str | None) -> bool:
    """Many trainees can be without a code."""
    return bool(trainee_code) and (
        TraineeProfile.objects.filter(trainee_code=trainee_code).exists()
    )


def _require_code(trainee_code: str | None) -> None:
    if not trainee_code and app_settings.current().trainee_code_required:
        raise RuleViolation("TRAINEE_CODE_REQUIRED", "traineeCode")


def _new_profile(
    user: User,
    trainee_code: str | None,
    hard_skills: list[str],
    soft_skills: list[str],
    promoter_tutor_id: UUID | None,
) -> None:
    promoter_tutor = None
    if promoter_tutor_id is not None:
        # Locked, so that it is not deactivated while the trainee is given to it.
        promoter_tutor = (
            internships.promoter_tutors().select_for_update().filter(pk=promoter_tutor_id).first()
        )
        if promoter_tutor is None:
            raise RuleViolation("VALIDATION_ERROR", "promoterTutorId")
    _require_code(trainee_code)
    if _number_taken(trainee_code):
        raise RuleViolation("TRAINEE_CODE_TAKEN", "traineeCode")
    try:
        with transaction.atomic():
            TraineeProfile.objects.create(
                user=user,
                trainee_code=trainee_code,
                hard_skills=catalog.clean_skills(hard_skills),
                soft_skills=catalog.clean_skills(soft_skills),
                promoter_tutor=promoter_tutor,
            )
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("TRAINEE_CODE_TAKEN", "traineeCode") from None


@transaction.atomic
def create_user(
    admin: User,
    email: str,
    first_name: str,
    last_name: str,
    role: str,
    profile: dict[str, Any] | None = None,
) -> tuple[User, temporary_passwords.Credential]:
    """A promoter tutor, an administrator or a trainee with their profile. The temporary password is
    for the administrator to hand over."""
    user = _new_user(email, first_name, last_name, role)
    if role == Role.TRAINEE:
        _new_profile(user, **profile)
    credential = temporary_passwords.issue(user)
    _record_on(admin, "create", user)
    return managed_users().get(pk=user.pk), credential


def _record_on(admin: User, verb: str, user: User, **ids: UUID) -> None:
    """The action names the role of the account; the id of a trainee is left out."""
    role = user.role.lower()
    if user.role != Role.TRAINEE:
        ids = {"user": user.pk, **ids}
    audit.record(admin, f"{verb}_{role}", **ids)


def _other_administrators(admin: User) -> QuerySet:
    active = User.objects.filter(role=Role.ADMIN, status=User.Status.ACTIVE)
    return active.exclude(pk=admin.pk).values_list("pk", flat=True)


def _issue_for_existing(admin: User, user: User) -> temporary_passwords.Credential:
    credential = temporary_passwords.issue(user)
    notify([user.pk], Notification.Type.PASSWORD_RESET_BY_ADMIN)
    # Who was refused for too many attempts can use the new password at once, from any network.
    # The limit of an address over all the accounts stays.
    reset_attempts(f"user:{user.pk}")
    if user.role == Role.ADMIN:
        _tell_administrators(admin, Notification.Type.ADMIN_PASSWORD_RESET, user)
    return credential


def _tell_administrators(actor: User, kind: Notification.Type, administrator: User) -> None:
    """Who else administers is told what happened to one of them, and by whom."""
    others = _other_administrators(actor).exclude(pk=administrator.pk)
    notify(others, kind, administrator=administrator, actor=actor)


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


def _hand_over(promoter_tutor: User, replacement_id: UUID | None) -> set[UUID]:
    """Moves the trainees of a promoter tutor, and their open internships, to another one. Returns
    those trainees."""
    profiles = TraineeProfile.objects.filter(promoter_tutor=promoter_tutor)
    internships = Internship.objects.filter(
        promoter_tutor=promoter_tutor, status__in=Internship.OPEN_STATUSES
    )
    replacement = list(
        User.objects.select_for_update()
        .filter(pk=replacement_id, role=Role.PROMOTER_TUTOR, status=User.Status.ACTIVE)
        .exclude(pk=promoter_tutor.pk)
    )
    followed = list(profiles.select_for_update())
    open_ones = list(internships.select_for_update())
    if not (followed or open_ones):
        return set()
    if replacement_id is None:
        raise RuleViolation("REPLACEMENT_PROMOTER_TUTOR_REQUIRED")
    if not replacement:
        raise RuleViolation("VALIDATION_ERROR", "replacementPromoterTutorId")
    profiles.update(promoter_tutor_id=replacement_id)
    internships.update(promoter_tutor_id=replacement_id)
    return {row.user_id for row in followed} | {row.trainee_id for row in open_ones}


def _move_offers(
    tutor: User, organization: HostOrganization, replacement_id: UUID | None
) -> User | None:
    """Gives every offer of a host tutor, closed ones too, to another one of the organization.
    Returns who takes over, if there was anything to take. The organization must be locked."""
    offers = list(
        Offer.objects.select_for_update().filter(host_tutor=tutor).values_list("pk", flat=True)
    )
    if not offers:
        return None
    if replacement_id is None:
        raise RuleViolation("REPLACEMENT_HOST_TUTOR_REQUIRED")
    replacement = (
        catalog.active_tutors(organization)
        .select_for_update()
        .filter(pk=replacement_id)
        .exclude(pk=tutor.pk)
        .first()
    )
    if replacement is None:
        raise RuleViolation("VALIDATION_ERROR", "replacementHostTutorId")
    Offer.objects.filter(pk__in=offers).update(host_tutor=replacement)
    catalog.announce_hand_over(offers, organization, replacement)
    return replacement


def _deactivate_host_tutor(
    admin: User, user: User, organization: HostOrganization, replacement_id: UUID | None
) -> bool:
    """False if the account is deleted instead: one never entered leaves the email free."""
    replacement = _move_offers(user, organization, replacement_id)
    replaced = {"replacement": replacement.pk} if replacement else {}
    if user.must_change_password and user.last_login is None:
        _record_on(admin, "delete", user, **replaced)
        user.delete()
        return False
    user.status = User.Status.DISABLED
    user.save(update_fields=["status"])  # Signs the user out everywhere.
    notify(
        _other_administrators(admin),
        Notification.Type.HOST_TUTOR_DEACTIVATED,
        host_tutor=user,
        host_organization=organization,
    )
    notify([user.pk], Notification.Type.ACCOUNT_DEACTIVATED)
    _record_on(admin, "deactivate", user, **replaced)
    return True


@transaction.atomic
def deactivate(
    admin: User,
    user_id: str,
    replacement_id: UUID | None,
    host_replacement_id: UUID | None = None,
) -> User | None:
    """Ends every sign-in and token of a tutor or administrator. Safe to repeat. None if the
    account, never entered, has been deleted.

    A deactivation is told to who is handed over, to who takes over and to the other
    administrators, so that it does not go unnoticed."""
    _lock_administrators(admin)
    # The organization before its tutor, as the writes of the tutor. It never changes.
    organization_id = User.objects.values_list("host_organization_id", flat=True).get(
        pk=lookups.uuid_of(user_id, User)
    )
    organization = None
    if organization_id is not None:
        organization = HostOrganization.objects.select_for_update().get(pk=organization_id)
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.pk == admin.pk:
        raise RuleViolation("CANNOT_DEACTIVATE_SELF")
    if user.role == Role.TRAINEE:
        raise RuleViolation("TRAINEE_MUST_BE_ERASED")
    if user.status != User.Status.DISABLED:
        if user.role == Role.HOST_TUTOR:
            if not _deactivate_host_tutor(admin, user, organization, host_replacement_id):
                return None
        else:
            trainees = (
                _hand_over(user, replacement_id) if user.role == Role.PROMOTER_TUTOR else set()
            )
            user.status = User.Status.DISABLED
            user.save(update_fields=["status"])  # Signs the user out everywhere.
            if user.role == Role.PROMOTER_TUTOR:
                if trainees:
                    notify(
                        trainees,
                        Notification.Type.PROMOTER_TUTOR_CHANGED,
                        promoter_tutor_id=replacement_id,
                    )
                    notify(
                        [replacement_id],
                        Notification.Type.TRAINEES_ASSIGNED,
                        promoter_tutor=user,
                    )
                others = _other_administrators(admin)
                notify(others, Notification.Type.PROMOTER_TUTOR_DEACTIVATED, promoter_tutor=user)
                notify([user.pk], Notification.Type.ACCOUNT_DEACTIVATED)
            elif user.role == Role.ADMIN:
                _tell_administrators(admin, Notification.Type.ADMIN_DEACTIVATED, user)
            replaced = {"replacement": replacement_id} if trainees else {}
            _record_on(admin, "deactivate", user, **replaced)
    return managed_users().get(pk=user.pk)


@transaction.atomic
def reactivate(admin: User, user_id: str) -> tuple[User, temporary_passwords.Credential]:
    """Active again, with a temporary password: whoever knew the old one cannot use it. A host
    tutor goes back to their organization, without offers."""
    _lock_administrators(admin)
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.status != User.Status.DISABLED:
        raise RuleViolation("USER_NOT_DEACTIVATED")
    user.status = User.Status.ACTIVE
    user.save(update_fields=["status"])
    credential = _issue_for_existing(admin, user)
    _record_on(admin, "reactivate", user)
    return managed_users().get(pk=user.pk), credential


@transaction.atomic
def erase_trainee(admin: User, user_id: str, confirm_email: str) -> None:
    """Deletes a trainee and everything about them. It cannot be undone, so the email of the trainee
    must be typed again, and a trainee with an internship under way is refused."""
    _lock_administrators(admin)
    # Before the trainee, their organizations: who holds one notifies the trainee, which locks the
    # row of the trainee.
    organizations = Internship.objects.filter(
        trainee_id=lookups.uuid_of(user_id, User)
    ).values_list("offer__host_organization_id", flat=True)
    list(
        HostOrganization.objects.select_for_update()
        .filter(pk__in=list(organizations))
        .order_by("pk")
    )
    user = lookups.get(User.objects.select_for_update(), user_id)
    if user.role != Role.TRAINEE:
        raise RuleViolation("NOT_A_TRAINEE")
    if confirm_email.strip().lower() != user.email:
        raise RuleViolation("CONFIRMATION_MISMATCH", "confirmEmail")
    list(TraineeProfile.objects.select_for_update().filter(user=user))
    internships = Internship.objects.filter(trainee=user)
    locked = list(internships.select_for_update())
    if any(i.status == Internship.Status.ACTIVE for i in locked):
        raise RuleViolation("TRAINEE_HAS_ACTIVE_INTERNSHIP")
    accounts.sign_out_everywhere(user)

    Feedback.objects.filter(internship__trainee=user).delete()
    Notification.objects.filter(Q(user=user) | Q(internship__trainee=user)).delete()
    RegisterEntry.objects.filter(internship__trainee=user).delete()
    internships.delete()
    Proposal.objects.filter(trainee=user).delete()
    TraineeProfile.objects.filter(user=user).delete()
    for model in (get_grant_model(), get_refresh_token_model(), get_access_token_model()):
        model.objects.filter(user=user).delete()
    reset_attempts(f"user:{user.pk}")
    audit.record(admin, "erase_trainee")
    user.delete()  # With its sign-ins.


@transaction.atomic
def set_trainee_code(admin: User, user_id: str, trainee_code: str | None) -> User:
    """Correction by an administrator."""
    profiles = TraineeProfile.objects.select_for_update()
    profile = profiles.get(user_id=lookups.uuid_of(user_id, TraineeProfile))
    _require_code(trainee_code)
    others = TraineeProfile.objects.filter(trainee_code=trainee_code).exclude(pk=profile.pk)
    if trainee_code and others.exists():
        raise RuleViolation("TRAINEE_CODE_TAKEN", "traineeCode")
    changed = profile.trainee_code != trainee_code
    profile.trainee_code = trainee_code
    try:
        with transaction.atomic():
            profile.save(update_fields=["trainee_code"])
    except IntegrityError:
        raise RuleViolation("TRAINEE_CODE_TAKEN", "traineeCode") from None
    if changed:
        audit.record(admin, "set_trainee_code")
    return managed_users().get(pk=profile.pk)


HOST_ORGANIZATION_SORT = {"name": "name", "city": "city", "agreementStatus": "agreement_status"}


def host_organizations() -> QuerySet[HostOrganization]:
    return HostOrganization.objects.all()


def list_host_organizations(
    status: str | None, query: lookups.PageQuery
) -> lookups.Page[HostOrganization]:
    found = host_organizations()
    if status:
        found = found.filter(agreement_status=status)
    found = lookups.search(found, query.q, ("name", "city", "vat_number"))
    return lookups.page_of(found, query, HOST_ORGANIZATION_SORT, ("name",))


def normalize_vat_number(value: str) -> str:
    """One spelling for each number: without spaces, in uppercase."""
    return "".join(value.split()).upper()


@transaction.atomic
def create_host_organization(
    admin: User, data: dict[str, Any], tutor: dict[str, str]
) -> tuple[HostOrganization, temporary_passwords.Credential]:
    """The organization, born with an active agreement, and the account of its first tutor."""
    data["vat_number"] = normalize_vat_number(data["vat_number"])
    if HostOrganization.objects.filter(vat_number=data["vat_number"]).exists():
        raise RuleViolation("VAT_NUMBER_ALREADY_USED", "vatNumber")
    try:
        with transaction.atomic():
            organization = HostOrganization.objects.create(**data)
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("VAT_NUMBER_ALREADY_USED", "vatNumber") from None
    user = _new_user(role=Role.HOST_TUTOR, host_organization=organization, **tutor)
    credential = temporary_passwords.issue(user)
    audit.record(admin, "create_host_organization", host_organization=organization.pk, user=user.pk)
    return organization, credential


def list_host_tutors(organization_id: str) -> list[User]:
    """Every tutor of the organization, the deactivated ones too."""
    organization = lookups.get(host_organizations(), organization_id)
    found = managed_users().filter(host_organization=organization)
    return list(found.order_by("last_name", "first_name", "pk"))


@transaction.atomic
def add_host_tutor(
    admin: User, organization_id: str, tutor: dict[str, str]
) -> tuple[User, temporary_passwords.Credential]:
    organization = lookups.get(HostOrganization.objects.select_for_update(), organization_id)
    user = _new_user(role=Role.HOST_TUTOR, host_organization=organization, **tutor)
    credential = temporary_passwords.issue(user)
    _record_on(admin, "create", user, host_organization=organization.pk)
    return managed_users().get(pk=user.pk), credential


@transaction.atomic
def set_agreement(admin: User, host_organization_id: str, status: str) -> HostOrganization:
    host_organization = lookups.get(
        HostOrganization.objects.select_for_update(), host_organization_id
    )
    if host_organization.agreement_status != status:
        verb = "activate" if status == HostOrganization.AgreementStatus.ACTIVE else "end"
        audit.record(admin, f"{verb}_agreement", host_organization=host_organization.pk)
    host_organization.agreement_status = status
    host_organization.save(update_fields=["agreement_status"])
    if status == HostOrganization.AgreementStatus.INACTIVE:
        catalog.remove_pending(offer__host_organization=host_organization)
    return host_organizations().get(pk=host_organization.pk)


@transaction.atomic
def set_default_hours(admin: User, hours: int) -> InternshipHoursSettings:
    # Locked, so that two administrators cannot both compare with the same old value.
    row, _ = InternshipHoursSettings.objects.select_for_update().get_or_create(pk=1)
    if row.hours != hours:
        audit.record(admin, "set_default_hours")
        row.hours = hours
        row.save(update_fields=["hours"])
    return row


@transaction.atomic
def set_app_settings(admin: User, version: int, values: dict[str, Any]) -> AppSettings:
    """Replaces every rule and feature, if `version` is still the current one."""
    # Locked, so that two administrators cannot both save over the same version.
    row, _ = AppSettings.objects.select_for_update().get_or_create(pk=1)
    if row.version != version:
        raise RuleViolation("SETTINGS_CHANGED")
    changed = {name: value for name, value in values.items() if getattr(row, name) != value}
    if changed:
        for name, value in changed.items():
            setattr(row, name, value)
        row.version += 1
        row.save()
        audit.record(
            admin, "set_app_settings", **{name: str(value) for name, value in changed.items()}
        )
    return row


@transaction.atomic
def interrupt(admin: User, internship_id: str, reason: str) -> Internship:
    """Stops an active internship for good, and tells the trainee. The register stays as it is."""
    found = internships.lock_internship(admin, internship_id)
    if found.status != Internship.Status.ACTIVE:
        raise RuleViolation("INTERNSHIP_NOT_ACTIVE")
    found.status = Internship.Status.INTERRUPTED
    found.interrupted_at = timezone.now()
    found.interruption_reason = reason
    found.save()
    Notification.objects.create(
        user_id=found.trainee_id,
        type=Notification.Type.INTERNSHIP_INTERRUPTED,
        internship=found,
        offer_id=found.offer_id,
    )
    audit.record(admin, "interrupt_internship")
    return internships.internship(admin, internship_id)
