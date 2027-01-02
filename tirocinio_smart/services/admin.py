"""Operations of the administrator only.

Rows are locked in this order: administrators, host organization, offer, any other user,
trainee profile, internship. A notification locks the row of its recipient and of whoever it
names: whoever holds an organization may be waiting for them.
"""

from typing import Any
from uuid import UUID

from sqlalchemy import Select, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from tirocinio_smart import clock
from tirocinio_smart.db import NotFound, one, transactional
from tirocinio_smart.models import (
    AccessToken,
    AppSettings,
    AuthorizationCode,
    Feedback,
    HostOrganization,
    Internship,
    InternshipHoursSettings,
    Notification,
    Offer,
    Proposal,
    RefreshToken,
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
    "lastName": User.last_name,
    "firstName": User.first_name,
    "email": User.email,
    "status": User.status,
}


def managed_users() -> Select[tuple[User]]:
    return select(User).options(
        joinedload(User.host_organization), joinedload(User.trainee_profile)
    )


def _managed_user(session: Session, user_id: UUID) -> User:
    return one(session, managed_users().where(User.id == user_id))


def _lock_user(session: Session, user_id: str | UUID) -> User:
    return lookups.get(session, select(User).with_for_update(), user_id)


def list_users(session: Session, role: str | None, query: lookups.PageQuery) -> lookups.Page[User]:
    users = managed_users()
    if role:
        users = users.where(User.role == role)
    fields = (
        User.first_name,
        User.last_name,
        User.email,
        (User.trainee_profile, TraineeProfile.trainee_code),
    )
    users = lookups.search(users, query.q, fields)
    default = (User.last_name, User.first_name)
    return lookups.page_of(session, users, query, USER_SORT, default)


def _new_user(
    session: Session, email: str, first_name: str, last_name: str, role: str, **fields: Any
) -> User:
    """An account still without a password. Call it in a transaction."""
    email = email.strip().lower()
    if session.scalar(select(User.id).where(User.email == email)) is not None:
        raise RuleViolation("EMAIL_ALREADY_USED", "email")
    user = User(email=email, role=role, first_name=first_name, last_name=last_name, **fields)
    try:
        with session.begin_nested():
            session.add(user)
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("EMAIL_ALREADY_USED", "email") from None
    return user


def _number_taken(session: Session, trainee_code: str | None, *but: UUID) -> bool:
    """Many trainees can be without a code."""
    if not trainee_code:
        return False
    found = select(TraineeProfile.user_id).where(
        TraineeProfile.trainee_code == trainee_code, TraineeProfile.user_id.not_in(but)
    )
    return session.scalar(found.limit(1)) is not None


def _require_code(session: Session, trainee_code: str | None) -> None:
    if not trainee_code and app_settings.current(session).trainee_code_required:
        raise RuleViolation("TRAINEE_CODE_REQUIRED", "traineeCode")


def _new_profile(
    session: Session,
    user: User,
    trainee_code: str | None,
    hard_skills: list[str],
    soft_skills: list[str],
    promoter_tutor_id: UUID | None,
) -> None:
    # Locked, so that it is not deactivated while the trainee is given to it.
    if (
        promoter_tutor_id is not None
        and internships.lock_promoter_tutor(session, promoter_tutor_id) is None
    ):
        raise RuleViolation("VALIDATION_ERROR", "promoterTutorId")
    _require_code(session, trainee_code)
    if _number_taken(session, trainee_code):
        raise RuleViolation("TRAINEE_CODE_TAKEN", "traineeCode")
    try:
        with session.begin_nested():
            session.add(
                TraineeProfile(
                    user_id=user.id,
                    trainee_code=trainee_code,
                    hard_skills=catalog.clean_skills(hard_skills),
                    soft_skills=catalog.clean_skills(soft_skills),
                    promoter_tutor_id=promoter_tutor_id,
                )
            )
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("TRAINEE_CODE_TAKEN", "traineeCode") from None


@transactional
def create_user(
    session: Session,
    admin: User,
    email: str,
    first_name: str,
    last_name: str,
    role: str,
    profile: dict[str, Any] | None = None,
) -> tuple[User, temporary_passwords.Credential]:
    """A promoter tutor, an administrator or a trainee with their profile. The temporary password is
    for the administrator to hand over."""
    user = _new_user(session, email, first_name, last_name, role)
    if role == Role.TRAINEE:
        _new_profile(session, user, **profile)
    credential = temporary_passwords.issue(session, user)
    _record_on(session, admin, "create", user)
    return _managed_user(session, user.id), credential


def _record_on(session: Session, admin: User, verb: str, user: User, **ids: UUID) -> None:
    """The action names the role of the account; the id of a trainee is left out."""
    role = user.role.lower()
    if user.role != Role.TRAINEE:
        ids = {"user": user.pk, **ids}
    audit.record(session, admin, f"{verb}_{role}", **ids)


def _other_administrators(session: Session, *but: UUID) -> list[UUID]:
    found = select(User.id).where(
        User.role == Role.ADMIN, User.status == User.Status.ACTIVE, User.id.not_in(but)
    )
    return list(session.scalars(found))


def _issue_for_existing(
    session: Session, admin: User, user: User
) -> temporary_passwords.Credential:
    credential = temporary_passwords.issue(session, user)
    notify(session, [user.pk], Notification.Type.PASSWORD_RESET_BY_ADMIN)
    # Who was refused for too many attempts can use the new password at once, from any network.
    # The limit of an address over all the accounts stays.
    reset_attempts(session, f"user:{user.pk}")
    if user.role == Role.ADMIN:
        _tell_administrators(session, admin, Notification.Type.ADMIN_PASSWORD_RESET, user)
    return credential


def _tell_administrators(
    session: Session, actor: User, kind: Notification.Type, administrator: User
) -> None:
    """Who else administers is told what happened to one of them, and by whom."""
    others = _other_administrators(session, actor.pk, administrator.pk)
    notify(session, others, kind, administrator_id=administrator.pk, actor_id=actor.pk)


@transactional
def reset_password(
    session: Session, admin: User, user_id: str
) -> tuple[User, temporary_passwords.Credential]:
    """For who forgot the password: the old one stops working and every sign-in ends."""
    _lock_administrators(session, admin)
    user = _lock_user(session, user_id)
    if user.pk == admin.pk:
        raise RuleViolation("CANNOT_RESET_SELF")
    if user.status == User.Status.DISABLED:
        raise RuleViolation("USER_DEACTIVATED")
    credential = _issue_for_existing(session, admin, user)
    _record_on(session, admin, "reset_password", user)
    return _managed_user(session, user.id), credential


def _lock_administrators(session: Session, admin: User) -> None:
    """Locks the active administrators, always in the same order, and checks that the one acting is
    still among them: two of them cannot deactivate each other at the same time."""
    active = (
        select(User.id)
        .where(User.role == Role.ADMIN, User.status == User.Status.ACTIVE)
        .order_by(User.id)
        .with_for_update()
    )
    if admin.pk not in list(session.scalars(active)):
        raise RuleViolation("FORBIDDEN")


def _hand_over(session: Session, promoter_tutor: User, replacement_id: UUID | None) -> set[UUID]:
    """Moves the trainees of a promoter tutor, and their open internships, to another one. Returns
    those trainees."""
    followed_by = TraineeProfile.promoter_tutor_id == promoter_tutor.id
    open_with = (
        Internship.promoter_tutor_id == promoter_tutor.id,
        Internship.status.in_(Internship.OPEN_STATUSES),
    )
    replacement = session.scalar(
        select(User)
        .where(
            User.id == replacement_id,
            User.role == Role.PROMOTER_TUTOR,
            User.status == User.Status.ACTIVE,
            User.id != promoter_tutor.id,
        )
        .with_for_update()
    )
    followed = list(session.scalars(select(TraineeProfile).where(followed_by).with_for_update()))
    open_ones = list(session.scalars(select(Internship).where(*open_with).with_for_update()))
    if not (followed or open_ones):
        return set()
    if replacement_id is None:
        raise RuleViolation("REPLACEMENT_PROMOTER_TUTOR_REQUIRED")
    if replacement is None:
        raise RuleViolation("VALIDATION_ERROR", "replacementPromoterTutorId")
    trainees = {row.user_id for row in followed} | {row.trainee_id for row in open_ones}
    session.execute(
        update(TraineeProfile).where(followed_by).values(promoter_tutor_id=replacement_id)
    )
    session.execute(update(Internship).where(*open_with).values(promoter_tutor_id=replacement_id))
    return trainees


def _move_offers(
    session: Session, tutor: User, organization: HostOrganization, replacement_id: UUID | None
) -> User | None:
    """Gives every offer of a host tutor, closed ones too, to another one of the organization.
    Returns who takes over, if there was anything to take. The organization must be locked."""
    offers = list(
        session.scalars(select(Offer.id).where(Offer.host_tutor_id == tutor.id).with_for_update())
    )
    if not offers:
        return None
    if replacement_id is None:
        raise RuleViolation("REPLACEMENT_HOST_TUTOR_REQUIRED")
    replacement = session.scalar(
        catalog.active_tutors(organization)
        .where(User.id == replacement_id, User.id != tutor.id)
        .with_for_update()
    )
    if replacement is None:
        raise RuleViolation("VALIDATION_ERROR", "replacementHostTutorId")
    session.execute(update(Offer).where(Offer.id.in_(offers)).values(host_tutor_id=replacement.id))
    catalog.announce_hand_over(session, offers, organization, replacement)
    return replacement


def _deactivate_host_tutor(
    session: Session,
    admin: User,
    user: User,
    organization: HostOrganization,
    replacement_id: UUID | None,
) -> bool:
    """False if the account is deleted instead: one never entered leaves the email free."""
    replacement = _move_offers(session, user, organization, replacement_id)
    replaced = {"replacement": replacement.pk} if replacement else {}
    if user.must_change_password and user.last_login is None:
        _record_on(session, admin, "delete", user, **replaced)
        session.delete(user)
        session.flush()
        return False
    user.status = User.Status.DISABLED
    accounts.sign_out_everywhere(session, user)
    notify(
        session,
        _other_administrators(session, admin.pk),
        Notification.Type.HOST_TUTOR_DEACTIVATED,
        host_tutor_id=user.pk,
        host_organization_id=organization.pk,
    )
    notify(session, [user.pk], Notification.Type.ACCOUNT_DEACTIVATED)
    _record_on(session, admin, "deactivate", user, **replaced)
    return True


@transactional
def deactivate(
    session: Session,
    admin: User,
    user_id: str,
    replacement_id: UUID | None,
    host_replacement_id: UUID | None = None,
) -> User | None:
    """Ends every sign-in and token of a tutor or administrator. Safe to repeat. None if the
    account, never entered, has been deleted.

    A deactivation is told to who is handed over, to who takes over and to the other
    administrators, so that it does not go unnoticed."""
    _lock_administrators(session, admin)
    # The organization before its tutor, as the writes of the tutor. It never changes.
    row = session.execute(
        select(User.host_organization_id).where(User.id == lookups.uuid_of(user_id))
    ).one_or_none()
    if row is None:
        raise NotFound
    organization = None
    if row[0] is not None:
        organization = catalog.lock_organization(session, row[0])
    user = _lock_user(session, user_id)
    if user.pk == admin.pk:
        raise RuleViolation("CANNOT_DEACTIVATE_SELF")
    if user.role == Role.TRAINEE:
        raise RuleViolation("TRAINEE_MUST_BE_ERASED")
    if user.status != User.Status.DISABLED:
        if user.role == Role.HOST_TUTOR:
            if not _deactivate_host_tutor(session, admin, user, organization, host_replacement_id):
                return None
        else:
            trainees = (
                _hand_over(session, user, replacement_id)
                if user.role == Role.PROMOTER_TUTOR
                else set()
            )
            user.status = User.Status.DISABLED
            accounts.sign_out_everywhere(session, user)
            if user.role == Role.PROMOTER_TUTOR:
                if trainees:
                    notify(
                        session,
                        trainees,
                        Notification.Type.PROMOTER_TUTOR_CHANGED,
                        promoter_tutor_id=replacement_id,
                    )
                    notify(
                        session,
                        [replacement_id],
                        Notification.Type.TRAINEES_ASSIGNED,
                        promoter_tutor_id=user.pk,
                    )
                notify(
                    session,
                    _other_administrators(session, admin.pk),
                    Notification.Type.PROMOTER_TUTOR_DEACTIVATED,
                    promoter_tutor_id=user.pk,
                )
                notify(session, [user.pk], Notification.Type.ACCOUNT_DEACTIVATED)
            elif user.role == Role.ADMIN:
                _tell_administrators(session, admin, Notification.Type.ADMIN_DEACTIVATED, user)
            replaced = {"replacement": replacement_id} if trainees else {}
            _record_on(session, admin, "deactivate", user, **replaced)
    return _managed_user(session, user.id)


@transactional
def reactivate(
    session: Session, admin: User, user_id: str
) -> tuple[User, temporary_passwords.Credential]:
    """Active again, with a temporary password: whoever knew the old one cannot use it. A host
    tutor goes back to their organization, without offers."""
    _lock_administrators(session, admin)
    user = _lock_user(session, user_id)
    if user.status != User.Status.DISABLED:
        raise RuleViolation("USER_NOT_DEACTIVATED")
    user.status = User.Status.ACTIVE
    credential = _issue_for_existing(session, admin, user)
    _record_on(session, admin, "reactivate", user)
    return _managed_user(session, user.id), credential


@transactional
def erase_trainee(session: Session, admin: User, user_id: str, confirm_email: str) -> None:
    """Deletes a trainee and everything about them. It cannot be undone, so the email of the trainee
    must be typed again, and a trainee with an internship under way is refused."""
    _lock_administrators(session, admin)
    # Before the trainee, their organizations: who holds one notifies the trainee, which locks the
    # row of the trainee.
    organizations = session.scalars(
        select(Offer.host_organization_id)
        .join(Internship, Internship.offer_id == Offer.id)
        .where(Internship.trainee_id == lookups.uuid_of(user_id))
    )
    session.execute(
        select(HostOrganization.id)
        .where(HostOrganization.id.in_(list(organizations)))
        .order_by(HostOrganization.id)
        .with_for_update()
    )
    user = _lock_user(session, user_id)
    if user.role != Role.TRAINEE:
        raise RuleViolation("NOT_A_TRAINEE")
    if confirm_email.strip().lower() != user.email:
        raise RuleViolation("CONFIRMATION_MISMATCH", "confirmEmail")
    session.execute(
        select(TraineeProfile.user_id).where(TraineeProfile.user_id == user.id).with_for_update()
    )
    locked = list(
        session.scalars(
            select(Internship).where(Internship.trainee_id == user.id).with_for_update()
        )
    )
    if any(i.status == Internship.Status.ACTIVE for i in locked):
        raise RuleViolation("TRAINEE_HAS_ACTIVE_INTERNSHIP")
    accounts.sign_out_everywhere(session, user)

    theirs = [internship.id for internship in locked]
    session.execute(delete(Feedback).where(Feedback.internship_id.in_(theirs)))
    session.execute(
        delete(Notification).where(
            or_(Notification.user_id == user.id, Notification.internship_id.in_(theirs))
        )
    )
    session.execute(delete(RegisterEntry).where(RegisterEntry.internship_id.in_(theirs)))
    session.execute(delete(Internship).where(Internship.trainee_id == user.id))
    session.execute(delete(Proposal).where(Proposal.trainee_id == user.id))
    session.execute(delete(TraineeProfile).where(TraineeProfile.user_id == user.id))
    for model in (AuthorizationCode, RefreshToken, AccessToken):
        session.execute(delete(model).where(model.user_id == user.id))
    reset_attempts(session, f"user:{user.pk}")
    audit.record(session, admin, "erase_trainee")
    session.delete(user)  # With its sign-ins.


@transactional
def set_trainee_code(session: Session, admin: User, user_id: str, trainee_code: str | None) -> User:
    """Correction by an administrator."""
    locked = select(TraineeProfile).where(TraineeProfile.user_id == lookups.uuid_of(user_id))
    profile = one(session, locked.with_for_update())
    _require_code(session, trainee_code)
    if _number_taken(session, trainee_code, profile.user_id):
        raise RuleViolation("TRAINEE_CODE_TAKEN", "traineeCode")
    changed = profile.trainee_code != trainee_code
    try:
        with session.begin_nested():
            profile.trainee_code = trainee_code
    except IntegrityError:
        raise RuleViolation("TRAINEE_CODE_TAKEN", "traineeCode") from None
    if changed:
        audit.record(session, admin, "set_trainee_code")
    return _managed_user(session, profile.user_id)


HOST_ORGANIZATION_SORT = {
    "name": HostOrganization.name,
    "city": HostOrganization.city,
    "agreementStatus": HostOrganization.agreement_status,
}


def host_organizations() -> Select[tuple[HostOrganization]]:
    return select(HostOrganization)


def list_host_organizations(
    session: Session, status: str | None, query: lookups.PageQuery
) -> lookups.Page[HostOrganization]:
    found = host_organizations()
    if status:
        found = found.where(HostOrganization.agreement_status == status)
    fields = (HostOrganization.name, HostOrganization.city, HostOrganization.vat_number)
    found = lookups.search(found, query.q, fields)
    default = (HostOrganization.name,)
    return lookups.page_of(session, found, query, HOST_ORGANIZATION_SORT, default)


def normalize_vat_number(value: str) -> str:
    """One spelling for each number: without spaces, in uppercase."""
    return "".join(value.split()).upper()


@transactional
def create_host_organization(
    session: Session, admin: User, data: dict[str, Any], tutor: dict[str, str]
) -> tuple[HostOrganization, temporary_passwords.Credential]:
    """The organization, born with an active agreement, and the account of its first tutor."""
    data["vat_number"] = normalize_vat_number(data["vat_number"])
    taken = select(HostOrganization.id).where(HostOrganization.vat_number == data["vat_number"])
    if session.scalar(taken) is not None:
        raise RuleViolation("VAT_NUMBER_ALREADY_USED", "vatNumber")
    organization = HostOrganization(**data)
    try:
        with session.begin_nested():
            session.add(organization)
    except IntegrityError:  # Created meanwhile.
        raise RuleViolation("VAT_NUMBER_ALREADY_USED", "vatNumber") from None
    user = _new_user(session, role=Role.HOST_TUTOR, host_organization_id=organization.id, **tutor)
    credential = temporary_passwords.issue(session, user)
    audit.record(
        session,
        admin,
        "create_host_organization",
        host_organization=organization.pk,
        user=user.pk,
    )
    return organization, credential


def list_host_tutors(session: Session, organization_id: str) -> list[User]:
    """Every tutor of the organization, the deactivated ones too."""
    organization = lookups.get(session, host_organizations(), organization_id)
    found = (
        managed_users()
        .where(User.host_organization_id == organization.id)
        .order_by(User.last_name, User.first_name, User.id)
    )
    return list(session.scalars(found).unique())


@transactional
def add_host_tutor(
    session: Session, admin: User, organization_id: str, tutor: dict[str, str]
) -> tuple[User, temporary_passwords.Credential]:
    organization = catalog.lock_organization(session, organization_id)
    user = _new_user(session, role=Role.HOST_TUTOR, host_organization_id=organization.id, **tutor)
    credential = temporary_passwords.issue(session, user)
    _record_on(session, admin, "create", user, host_organization=organization.pk)
    return _managed_user(session, user.id), credential


@transactional
def set_agreement(
    session: Session, admin: User, host_organization_id: str, status: str
) -> HostOrganization:
    host_organization = catalog.lock_organization(session, host_organization_id)
    if host_organization.agreement_status != status:
        verb = "activate" if status == HostOrganization.AgreementStatus.ACTIVE else "end"
        audit.record(session, admin, f"{verb}_agreement", host_organization=host_organization.pk)
    host_organization.agreement_status = status
    session.flush()
    if status == HostOrganization.AgreementStatus.INACTIVE:
        offers = select(Offer.id).where(Offer.host_organization_id == host_organization.id)
        catalog.remove_pending(session, Internship.offer_id.in_(offers))
    return host_organization


def _locked_single_row[M: (AppSettings, InternshipHoursSettings)](
    session: Session, model: type[M]
) -> M:
    """The only row of the table, created with the defaults if it is not there yet."""
    locked = select(model).where(model.id == 1).with_for_update()
    row = session.scalar(locked)
    if row is None:
        row = model()
        try:
            with session.begin_nested():
                session.add(row)
        except IntegrityError:  # Created meanwhile.
            row = session.scalars(locked).one()
    return row


@transactional
def set_default_hours(session: Session, admin: User, hours: int) -> InternshipHoursSettings:
    # Locked, so that two administrators cannot both compare with the same old value.
    row = _locked_single_row(session, InternshipHoursSettings)
    if row.hours != hours:
        audit.record(session, admin, "set_default_hours")
        row.hours = hours
    return row


@transactional
def set_app_settings(
    session: Session, admin: User, version: int, values: dict[str, Any]
) -> AppSettings:
    """Replaces every rule and feature, if `version` is still the current one."""
    # Locked, so that two administrators cannot both save over the same version.
    row = _locked_single_row(session, AppSettings)
    if row.version != version:
        raise RuleViolation("SETTINGS_CHANGED")
    changed = {name: value for name, value in values.items() if getattr(row, name) != value}
    if changed:
        for name, value in changed.items():
            setattr(row, name, value)
        row.version += 1
        audit.record(
            session,
            admin,
            "set_app_settings",
            **{name: str(value) for name, value in changed.items()},
        )
    return row


@transactional
def interrupt(session: Session, admin: User, internship_id: str, reason: str) -> Internship:
    """Stops an active internship for good, and tells the trainee. The register stays as it is."""
    found = internships.lock_internship(session, admin, internship_id)
    if found.status != Internship.Status.ACTIVE:
        raise RuleViolation("INTERNSHIP_NOT_ACTIVE")
    found.status = Internship.Status.INTERRUPTED
    found.interrupted_at = clock.now()
    found.interruption_reason = reason
    session.add(
        Notification(
            user_id=found.trainee_id,
            type=Notification.Type.INTERNSHIP_INTERRUPTED,
            internship_id=found.id,
            offer_id=found.offer_id,
        )
    )
    audit.record(session, admin, "interrupt_internship")
    session.flush()
    return internships.internship(session, admin, internship_id)
