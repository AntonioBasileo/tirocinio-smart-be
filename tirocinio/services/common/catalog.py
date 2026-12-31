"""Offers, their pending requests and the default hours.

Rows are locked in this order: users, company, offer, student profile, internship. A delegate
and the replacement of a delegate lock the company before the delegate.
"""

from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet

from tirocinio.models import (
    AuditLogEntry,
    Company,
    Internship,
    InternshipHoursSettings,
    Notification,
    Offer,
    Role,
    User,
)
from tirocinio.rules import RuleViolation, clean_skills
from tirocinio.services.common import audit, lookups

OFFER_SORT = {"title": "title", "requiredHours": "required_hours", "degreeLevel": "degree_level"}


PENDING = (Internship.Status.PENDING_PROFESSOR, Internship.Status.PENDING_COMPANY)


def remove_pending(**of: Any) -> None:
    """A request still waiting is deleted when its offer closes or the agreement ends, and its
    student is told, in the same transaction. The active internships go on."""
    waiting = list(Internship.objects.select_for_update().filter(status__in=PENDING, **of))
    Notification.objects.bulk_create(
        Notification(
            user_id=internship.student_id,
            type=Notification.Type.INTERNSHIP_REQUEST_REMOVED,
            offer_id=internship.offer_id,
        )
        for internship in waiting
    )
    Internship.objects.filter(pk__in=[internship.pk for internship in waiting]).delete()


def pending_requests(user: User, **of: Any) -> int:
    """How many waiting requests would be deleted, among those the user may see: a company is not
    told about the ones the professor has not approved yet."""
    return lookups.visible_internships(user).filter(status__in=PENDING, **of).count()


def is_available(offer: Offer) -> bool:
    return (
        offer.status == Offer.Status.OPEN
        and offer.company.agreement_status == Company.AgreementStatus.ACTIVE
    )


def visible_offers(user: User) -> QuerySet[Offer]:
    found = Offer.objects.select_related("company")
    if user.role == Role.ADMIN:
        return found
    if user.role == Role.COMPANY:
        return found.filter(company__delegate=user)
    return found.filter(
        status=Offer.Status.OPEN, company__agreement_status=Company.AgreementStatus.ACTIVE
    )


def list_offers(
    user: User,
    query: lookups.PageQuery,
    degree_level: str | None,
    company_id: str | None,
    status: str | None,
) -> lookups.Page[Offer]:
    found = visible_offers(user)
    if degree_level:
        found = found.filter(degree_level=degree_level)
    if status:
        found = found.filter(status=status)
    if company_id:
        try:
            found = found.filter(company_id=UUID(company_id))
        except ValueError:
            found = found.none()
    found = lookups.search(found, query.q, ("title", "company__name", "skills_search"))
    return lookups.page_of(found, query, OFFER_SORT, ("title",))


def lock_offer(offer_id: UUID) -> Offer:
    """The offer and its company, locked until the end of the transaction."""
    company_id = Offer.objects.values_list("company_id", flat=True).get(pk=offer_id)
    company = Company.objects.select_for_update().get(pk=company_id)
    offer = Offer.objects.select_for_update().get(pk=offer_id)
    offer.company = company
    return offer


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    data["hard_skills"] = clean_skills(data["hard_skills"])
    data["soft_skills"] = clean_skills(data["soft_skills"])
    return data


def _record_offer(user: User, action: AuditLogEntry.Action, offer: Offer) -> None:
    """Only what the administrator does goes into the audit log, not the work of a company."""
    if user.role == Role.ADMIN:
        audit.record(
            user,
            action,
            target_id=offer.pk,
            company_name=offer.company.name,
            offer_status=offer.status,
        )


@transaction.atomic
def create_offer(user: User, company_id: UUID | None, data: dict[str, Any]) -> Offer:
    """A company only creates its own offers, whatever `company_id` says."""
    companies = Company.objects.select_for_update()
    if user.role == Role.COMPANY:
        # One locked read: a replaced delegate finds no company.
        company = companies.get(delegate=user)
    elif company_id is None:
        raise RuleViolation("COMPANY_REQUIRED", "companyId")
    else:
        company = companies.get(pk=company_id)
    if company.agreement_status != Company.AgreementStatus.ACTIVE:
        raise RuleViolation("AGREEMENT_INACTIVE")
    offer = Offer.objects.create(company=company, **_clean(data))
    _record_offer(user, AuditLogEntry.Action.OFFER_CREATED, offer)
    return offer


@transaction.atomic
def update_offer(user: User, offer_id: str, data: dict[str, Any]) -> Offer:
    """The company of an offer never changes."""
    offer = lock_offer(lookups.get(visible_offers(user), offer_id).pk)
    # Checked again now that the company is locked: its delegate may have been replaced.
    lookups.get(visible_offers(user), offer.pk)
    changed = False
    for name, value in _clean(data).items():
        changed = changed or getattr(offer, name) != value  # Compared after the lock.
        setattr(offer, name, value)
    offer.save()
    if offer.status == Offer.Status.CLOSED:
        remove_pending(offer=offer)
    if changed:
        _record_offer(user, AuditLogEntry.Action.OFFER_UPDATED, offer)
    return offer


def default_hours() -> InternshipHoursSettings:
    return InternshipHoursSettings.objects.filter(pk=1).first() or InternshipHoursSettings()
