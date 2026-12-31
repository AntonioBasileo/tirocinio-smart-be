"""Models of the administrator only."""

from django.db import models

from tirocinio.models.common import UUIDModel


class AuditLogEntry(UUIDModel):
    """What an administrator did. Rows are only added: nothing in the API changes or deletes them,
    and the only change made by the code is dropping the references and the address of an erased
    student.

    Plain ids and no foreign keys, so nothing is ever removed in cascade. No tokens, links, reasons
    nor student numbers.
    """

    class Action(models.TextChoices):
        USER_INVITED = "USER_INVITED"
        INVITATION_RESENT = "INVITATION_RESENT"
        USER_DEACTIVATED = "USER_DEACTIVATED"
        USER_REACTIVATED = "USER_REACTIVATED"
        STUDENT_ERASED = "STUDENT_ERASED"
        STUDENT_NUMBER_CHANGED = "STUDENT_NUMBER_CHANGED"
        COMPANY_CREATED = "COMPANY_CREATED"
        DELEGATE_REPLACED = "DELEGATE_REPLACED"
        AGREEMENT_CHANGED = "AGREEMENT_CHANGED"
        INTERNSHIP_INTERRUPTED = "INTERNSHIP_INTERRUPTED"
        INTERNSHIP_HOURS_CHANGED = "INTERNSHIP_HOURS_CHANGED"
        OFFER_CREATED = "OFFER_CREATED"
        OFFER_UPDATED = "OFFER_UPDATED"

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    action = models.CharField(max_length=32, choices=Action, db_index=True)
    actor_id = models.UUIDField()
    actor_email = models.EmailField()
    # The user, company, offer or internship concerned: which one depends on the action. The email
    # is that of the person concerned: for an internship, its student.
    target_id = models.UUIDField(null=True, blank=True, db_index=True)
    target_email = models.EmailField(blank=True)
    previous_email = models.EmailField(blank=True)
    company_name = models.CharField(max_length=200, blank=True)
    role = models.CharField(max_length=16, blank=True)
    agreement_status = models.CharField(max_length=16, blank=True)
    offer_status = models.CharField(max_length=16, blank=True)
    replacement_professor_id = models.UUIDField(null=True, blank=True)
    replacement_professor_email = models.EmailField(blank=True)
    bachelor_hours = models.PositiveIntegerField(null=True, blank=True)
    master_hours = models.PositiveIntegerField(null=True, blank=True)
