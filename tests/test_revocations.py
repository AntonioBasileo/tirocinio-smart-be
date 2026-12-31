"""A delegate replaced, or a professor deactivated, while a request of theirs is in progress.

Two moments are reproduced: just after the access token has been checked, and later, between the
first check of the operation and its write. In the second case the revocation is inside the
transaction of the request, so the refusal undoes it too: only the writes of the operation count.
"""

from unittest import mock

from tests.world import WorldTestCase, entry_body, make_entry, make_student, offer_body
from tirocinio.models import (
    Company,
    Feedback,
    Internship,
    Offer,
    Proposal,
    RegisterEntry,
)
from tirocinio.services import admin as admin_services
from tirocinio.services.common import accounts as accounts_services
from tirocinio.services.common import catalog as catalog_services
from tirocinio.services.common import internships as internships_services

CATALOG = (catalog_services, "lock_offer")
COMPANY = (Company.objects, "select_for_update")
INTERNSHIP = (Internship.objects, "select_for_update")
AVAILABLE = (internships_services, "available_offer")


def written():
    """What the operations under test can change. Not the professor of an internship, which the
    hand-over itself moves."""
    rows = [
        list(model.objects.order_by("pk").values())
        for model in (Offer, RegisterEntry, Feedback, Proposal)
    ]
    internships = Internship.objects.order_by("pk").values(
        "pk", "status", "professor_approved_at", "completed_at", "rejection_reason"
    )
    return [*rows, list(internships)]


class RevocationTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.third = make_student("s3@studenti.unisa.it", "0512100003", self.professor)
        approved = "2026-01-01T00:00:00Z"
        self.active = self.internship("ACTIVE", professor_approved_at=approved)
        self.for_company = self.internship(
            "PENDING_COMPANY",
            self.other_student,
            self.other_professor,
            professor_approved_at=approved,
        )
        self.for_professor = self.internship("PENDING_PROFESSOR", self.third)
        self.base = f"/api/internships/{self.active.id}"

    def replace_the_delegate(self):
        delegate = {"email": "nuovo@acme.test", "first_name": "N", "last_name": "N"}
        admin_services.replace_delegate(self.admin, str(self.company.id), delegate)

    def deactivate_the_professor(self):
        admin_services.deactivate(self.admin, str(self.professor.id), self.other_professor.id)

    # The actions: what the request is, and where the second moment is.

    def delegate_actions(self):
        def entry():
            made = make_entry(self.active)
            return {"id": str(made.id), "version": 1}

        waiting = f"/api/internships/{self.for_company.id}"
        return {
            "create_offer": lambda: (("POST", "/api/offers", offer_body()), COMPANY, 201),
            "update_offer": lambda: (
                ("PUT", f"/api/offers/{self.offer.id}", offer_body()),
                CATALOG,
                200,
            ),
            "approve": lambda: (("POST", waiting + "/approve", None), CATALOG, 200),
            "reject": lambda: (("POST", waiting + "/reject", {"reason": "no"}), CATALOG, 200),
            "approve_entries": lambda: (
                ("POST", self.base + "/register/approvals", {"entries": [entry()]}),
                COMPANY,
                204,
            ),
            "reject_entry": lambda: (
                (
                    "POST",
                    f"{self.base}/register/entries/{entry()['id']}/reject",
                    {"version": 1, "reason": "no"},
                ),
                COMPANY,
                204,
            ),
            "feedback": lambda: (("POST", self.base + "/feedback", {"text": "x"}), COMPANY, 201),
        }

    def professor_actions(self):
        def entry_path(**fields):
            return f"{self.base}/register/entries/{make_entry(self.active, **fields).id}"

        def final():
            make_entry(self.active, 9, 13, status="APPROVED")
            body = {"approvedMinutes": 240}
            return ("POST", self.base + "/register/final-approval", body), INTERNSHIP, 204

        waiting = f"/api/internships/{self.for_professor.id}"
        proposal = {"studentId": str(self.student.id), "offerId": str(self.offer.id)}
        return {
            "approve": lambda: (("POST", waiting + "/approve", None), CATALOG, 200),
            "reject": lambda: (("POST", waiting + "/reject", {"reason": "no"}), CATALOG, 200),
            "propose": lambda: (("POST", "/api/proposals", proposal), AVAILABLE, 201),
            "final_approval": final,
            "add_entry": lambda: (
                ("POST", self.base + "/register/entries", entry_body("15:00", "16:00")),
                INTERNSHIP,
                201,
            ),
            "change_entry": lambda: (("PUT", entry_path(), entry_body()), INTERNSHIP, 200),
            "delete_entry": lambda: (("DELETE", entry_path(), None), INTERNSHIP, 204),
        }

    # The two moments.

    def assert_refused_and_nothing_written(self, user, request, hook, revoke, after=False):
        target, name = hook
        real = getattr(target, name)
        seen = []

        def revocation():
            if not seen:
                seen.append(None)  # Also stops the recursion: the revocation locks too.
                revoke()
                seen[0] = written()

        def meanwhile(*args, **kwargs):
            if not after:
                revocation()
            found = real(*args, **kwargs)
            if after:
                revocation()
            return found

        self.bearer(user)
        with mock.patch.object(target, name, side_effect=meanwhile):
            response = self.call(user, *request)
        self.assertEqual(len(seen), 1, "the revocation never happened")
        self.assertEqual(response.status_code, 404, response.content)
        now = written()
        self.assertEqual(now[:-1], seen[0][:-1])
        self.assertEqual(now[-1], seen[0][-1])


def _add_tests(actor, actions_name, revoke_name, user_name, name):
    def after_the_token(self):
        request, _hook, _status = getattr(self, actions_name)()[name]()
        moment = (accounts_services, "user_for_access_token")
        revoke = getattr(self, revoke_name)
        self.assert_refused_and_nothing_written(
            getattr(self, user_name), request, moment, revoke, after=True
        )

    def before_the_write(self):
        request, hook, _status = getattr(self, actions_name)()[name]()
        revoke = getattr(self, revoke_name)
        self.assert_refused_and_nothing_written(getattr(self, user_name), request, hook, revoke)

    def without_revocation(self):
        """The control: the same request does write."""
        request, _hook, status = getattr(self, actions_name)()[name]()
        before = written()
        self.ok(getattr(self, user_name), *request, status=status)
        self.assertNotEqual(written(), before)

    for test in (after_the_token, before_the_write, without_revocation):
        setattr(RevocationTestCase, f"test_{actor}_{name}_{test.__name__}", test)


for _name in (
    "create_offer",
    "update_offer",
    "approve",
    "reject",
    "approve_entries",
    "reject_entry",
    "feedback",
):
    _add_tests("delegate", "delegate_actions", "replace_the_delegate", "delegate", _name)
for _name in (
    "approve",
    "reject",
    "propose",
    "final_approval",
    "add_entry",
    "change_entry",
    "delete_entry",
):
    _add_tests("professor", "professor_actions", "deactivate_the_professor", "professor", _name)
