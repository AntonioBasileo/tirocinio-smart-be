"""A host tutor or a promoter tutor deactivated, or an offer given to a colleague, while a request
of theirs is in progress.

Two moments are reproduced: just after the access token has been checked, and later, between the
first check of the operation and its write. In the second case the revocation is inside the
transaction of the request, so the refusal undoes it too: only the writes of the operation count.
"""

from contextlib import contextmanager
from unittest import mock

from sqlalchemy import select

from tests.orm import before_lock, rows
from tests.support import make_user
from tests.world import WorldTestCase, entry_body, make_entry, make_trainee, offer_body
from tirocinio_smart.models import (
    Feedback,
    HostOrganization,
    Internship,
    Offer,
    Proposal,
    RegisterEntry,
    Role,
    User,
)
from tirocinio_smart.services import admin as admin_services
from tirocinio_smart.services.common import accounts as accounts_services
from tirocinio_smart.services.common import catalog as catalog_services
from tirocinio_smart.services.common import internships as internships_services

CATALOG = (catalog_services, "lock_offer")
HOST_TUTOR = (HostOrganization, None)
INTERNSHIP = (Internship, None)
AVAILABLE = (internships_services, "available_offer")


def written(session=None):
    """What the operations under test can change, as `session` sees it. Not the tutor of an offer
    nor of an internship, which the hand-over itself moves."""

    def read(model, *names):
        if session is None:
            return rows(model).order_by("pk").values(*names)
        names = names or [column.key for column in model.__table__.columns]
        columns = select(*(getattr(model, name) for name in names)).order_by(model.pk)
        return [dict(row._mapping) for row in session.execute(columns)]

    return [
        read(Offer, "id", "title", "status", "required_hours"),
        *(read(model) for model in (RegisterEntry, Feedback, Proposal)),
        read(Internship, "id", "status", "completed_at", "rejection_reason"),
    ]


@contextmanager
def at(hook, moment, after):
    """`moment(session)` runs before, or after, what `hook` names: a function that takes the
    session first, or the locking read of a model."""
    target, name = hook
    if name is None:
        with before_lock(target, moment):
            yield
        return
    real = getattr(target, name)

    def wrapped(session, *args, **kwargs):
        if not after:
            moment(session)
        found = real(session, *args, **kwargs)
        if after:
            moment(session)
        return found

    with mock.patch.object(target, name, side_effect=wrapped):
        yield


class RevocationTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.third = make_trainee("s3@studenti.ente.test", "0512100003", self.promoter_tutor)
        self.active = self.internship("ACTIVE")
        self.for_host_organization = self.internship(
            "PENDING_HOST",
            self.other_trainee,
            self.other_promoter_tutor,
        )
        self.for_promoter_tutor = self.internship("PENDING_PROMOTER", self.third)
        self.colleague = make_user(
            "collega@acme.test", Role.HOST_TUTOR, host_organization=self.host_organization
        )
        self.base = f"/api/internships/{self.active.id}"

    def deactivate_the_host_tutor(self, session):
        admin = session.get(User, self.admin.id)
        tutor = str(self.host_tutor.id)
        admin_services.deactivate(session, admin, tutor, None, self.colleague.id)

    def give_the_offer_away(self, session):
        body = {name: getattr(self.offer, name) for name in ("title", "description", "status")}
        body |= {"required_hours": self.offer.required_hours}
        body |= {"hard_skills": [], "soft_skills": [], "location": None}
        admin = session.get(User, self.admin.id)
        offer = str(self.offer.id)
        catalog_services.update_offer(session, admin, offer, self.colleague.id, body)

    def deactivate_the_promoter_tutor(self, session):
        admin = session.get(User, self.admin.id)
        tutor = str(self.promoter_tutor.id)
        admin_services.deactivate(session, admin, tutor, self.other_promoter_tutor.id)

    # The actions: what the request is, and where the second moment is.

    def host_tutor_actions(self):
        def entry():
            made = make_entry(self.active)
            return {"id": str(made.id), "version": 1}

        waiting = f"/api/internships/{self.for_host_organization.id}"
        return {
            "create_offer": lambda: (("POST", "/api/offers", offer_body()), HOST_TUTOR, 201),
            "update_offer": lambda: (
                ("PUT", f"/api/offers/{self.offer.id}", offer_body()),
                CATALOG,
                200,
            ),
            "approve": lambda: (("POST", waiting + "/approve", None), CATALOG, 200),
            "reject": lambda: (("POST", waiting + "/reject", {"reason": "no"}), CATALOG, 200),
            "approve_entries": lambda: (
                ("POST", self.base + "/register/approvals", {"entries": [entry()]}),
                HOST_TUTOR,
                204,
            ),
            "reject_entry": lambda: (
                (
                    "POST",
                    f"{self.base}/register/entries/{entry()['id']}/reject",
                    {"version": 1, "reason": "no"},
                ),
                HOST_TUTOR,
                204,
            ),
            "feedback": lambda: (("POST", self.base + "/feedback", {"text": "x"}), HOST_TUTOR, 201),
        }

    def promoter_tutor_actions(self):
        def entry_path(**fields):
            return f"{self.base}/register/entries/{make_entry(self.active, **fields).id}"

        def final():
            make_entry(self.active, 9, 13, status="APPROVED")
            body = {"approvedMinutes": 240}
            return ("POST", self.base + "/register/final-approval", body), INTERNSHIP, 204

        waiting = f"/api/internships/{self.for_promoter_tutor.id}"
        proposal = {"traineeId": str(self.trainee.id), "offerId": str(self.offer.id)}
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
        seen = []

        def revocation(session):
            if not seen:
                seen.append(None)  # Also stops the recursion: the revocation locks too.
                revoke(session)
                seen[0] = written(session)

        self.bearer(user)
        with at(hook, revocation, after):
            response = self.call(user, *request)
        self.assertEqual(len(seen), 1, "the revocation never happened")
        # A new offer has nothing to hide: the tutor is told they may not.
        expected = 403 if request[:2] == ("POST", "/api/offers") else 404
        self.assertEqual(response.status_code, expected, response.content)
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
    _add_tests("host_tutor", "host_tutor_actions", "deactivate_the_host_tutor", "host_tutor", _name)
for _name in (
    "update_offer",
    "approve",
    "reject",
    "approve_entries",
    "reject_entry",
    "feedback",
):
    _add_tests("former_tutor", "host_tutor_actions", "give_the_offer_away", "host_tutor", _name)
for _name in (
    "approve",
    "reject",
    "propose",
    "final_approval",
    "add_entry",
    "change_entry",
    "delete_entry",
):
    _add_tests(
        "promoter_tutor",
        "promoter_tutor_actions",
        "deactivate_the_promoter_tutor",
        "promoter_tutor",
        _name,
    )
