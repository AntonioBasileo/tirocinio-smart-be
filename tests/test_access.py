"""Who may call what: every protected endpoint with every role, and with the data of others."""

import re
from uuid import uuid4

from fastapi.routing import iter_route_contexts

from api.main import create_app
from api.security import access_of
from tests.orm import reload, rows
from tests.test_api import EXPECTED_PROTECTED, EXPECTED_PUBLIC, declared_routes
from tests.world import WorldTestCase, entry_body, make_entry, offer_body
from tirocinio_smart.models import (
    Feedback,
    Internship,
    Notification,
    Offer,
    Proposal,
    RegisterEntry,
    Role,
    User,
)

S, P, C, A = Role.TRAINEE, Role.PROMOTER_TUTOR, Role.HOST_TUTOR, Role.ADMIN
ALL = (S, P, C, A)

MATRIX = {
    ("GET", "/api/me"): ALL,
    ("POST", "/api/me/password"): ALL,
    ("GET", "/api/users"): (A,),
    ("POST", "/api/users"): (A,),
    ("POST", "/api/users/{user_id}/temporary-password"): (A,),
    ("POST", "/api/users/{user_id}/deactivate"): (A,),
    ("POST", "/api/users/{user_id}/reactivate"): (A,),
    ("POST", "/api/users/{user_id}/erase"): (A,),
    ("PUT", "/api/users/{user_id}/trainee-code"): (A,),
    ("GET", "/api/host-organizations"): (A,),
    ("POST", "/api/host-organizations"): (A,),
    ("PUT", "/api/host-organizations/{host_organization_id}/agreement"): (A,),
    ("GET", "/api/host-organizations/{host_organization_id}/tutors"): (A,),
    ("POST", "/api/host-organizations/{host_organization_id}/tutors"): (A,),
    ("GET", "/api/settings/app"): (A,),
    ("PUT", "/api/settings/app"): (A,),
    ("GET", "/api/host-organizations/{host_organization_id}/pending-requests"): (A,),
    ("GET", "/api/offers"): ALL,
    ("GET", "/api/offers/{offer_id}"): ALL,
    ("GET", "/api/offers/{offer_id}/pending-requests"): (C, A),
    ("POST", "/api/offers"): (C, A),
    ("PUT", "/api/offers/{offer_id}"): (C, A),
    ("GET", "/api/settings/internship-hours"): ALL,
    ("PUT", "/api/settings/internship-hours"): (A,),
    ("GET", "/api/promoter-tutors"): (S, A),
    ("GET", "/api/me/trainee-profile"): (S,),
    ("PUT", "/api/me/trainee-profile"): (S,),
    ("GET", "/api/trainees"): (P,),
    ("GET", "/api/trainees/{trainee_id}"): (P,),
    ("GET", "/api/proposals"): (S, P),
    ("POST", "/api/proposals"): (P,),
    ("GET", "/api/me/recommendations"): (S,),
    ("GET", "/api/trainees/{trainee_id}/recommendations"): (P,),
    ("GET", "/api/internships"): ALL,
    ("GET", "/api/internships/{internship_id}"): ALL,
    ("POST", "/api/internships"): (S,),
    ("POST", "/api/internships/{internship_id}/approve"): (P, C),
    ("POST", "/api/internships/{internship_id}/reject"): (P, C),
    ("POST", "/api/internships/{internship_id}/cancel"): (S,),
    ("POST", "/api/internships/{internship_id}/interrupt"): (A,),
    ("GET", "/api/internships/{internship_id}/register"): (S, P, C),
    ("POST", "/api/internships/{internship_id}/register/entries"): (S, P),
    ("PUT", "/api/internships/{internship_id}/register/entries/{entry_id}"): (S, P),
    ("DELETE", "/api/internships/{internship_id}/register/entries/{entry_id}"): (S, P),
    ("POST", "/api/internships/{internship_id}/register/approvals"): (C,),
    ("POST", "/api/internships/{internship_id}/register/entries/{entry_id}/reject"): (C,),
    ("POST", "/api/internships/{internship_id}/register/final-approval"): (P,),
    ("GET", "/api/notifications"): ALL,
    ("GET", "/api/notifications/unread-count"): ALL,
    ("POST", "/api/notifications/read-all"): ALL,
    ("POST", "/api/notifications/{notification_id}/read"): ALL,
    ("GET", "/api/internships/{internship_id}/feedback"): (P, C),
    ("POST", "/api/internships/{internship_id}/feedback"): (C,),
}


def concrete(path):
    return re.sub(r"\{[a-z_]+\}", lambda _: str(uuid4()), path)


class RoleMatrixTests(WorldTestCase):
    def test_the_matrix_covers_every_protected_route(self):
        self.assertEqual(set(MATRIX), EXPECTED_PROTECTED)
        self.assertEqual(set(MATRIX), declared_routes(create_app()) - EXPECTED_PUBLIC)

    def test_each_route_declares_the_roles_of_the_matrix(self):
        declared = {
            (method, route.path): access_of(route.original_route).roles or frozenset(ALL)
            for route in iter_route_contexts(create_app().routes)
            for method in route.methods
            if not access_of(route.original_route).public
        }
        self.assertEqual(declared, {key: frozenset(roles) for key, roles in MATRIX.items()})

    def test_every_route_needs_a_token(self):
        for method, path in MATRIX:
            with self.subTest(method=method, path=path):
                response = self.call(None, method, concrete(path))
                self.assert_problem(response, 401, "UNAUTHENTICATED")

    def test_every_route_with_every_role(self):
        users = {S: self.trainee, P: self.promoter_tutor, C: self.host_tutor, A: self.admin}
        for (method, path), allowed in MATRIX.items():
            for role, user in users.items():
                body = {} if method in ("POST", "PUT") else None
                with self.subTest(method=method, path=path, role=role):
                    response = self.call(user, method, concrete(path), body)
                    if role in allowed:
                        self.assertNotIn(response.status_code, (401, 403), response.content)
                        self.assertLess(response.status_code, 500, response.content)
                    else:
                        self.assert_problem(response, 403, "FORBIDDEN")


class OwnershipTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.active = self.internship("ACTIVE")
        self.entry = make_entry(self.active)

    def assert_hidden(self, user, method, path, ids, body=None):
        """The id of somebody else answers exactly as one that does not exist, or is not an id."""
        answers = set()
        for values in (ids, {k: uuid4() for k in ids}, {k: "not-an-id" for k in ids}):
            with self.subTest(user=user.email, method=method, path=path, values=values):
                response = self.call(user, method, path.format(**values), body)
                self.assert_problem(response, 404, "NOT_FOUND")
                answers.add(response.content)
        self.assertEqual(len(answers), 1, (method, path))

    def snapshot(self):
        models = (Internship, RegisterEntry, Feedback, Proposal, Offer, Notification, User)
        return [list(rows(model).order_by("pk").values()) for model in models]

    def test_internships_register_and_feedback_of_others(self):
        base = "/api/internships/{i}"
        ids = {"i": self.active.id}
        entry_ids = {"i": self.active.id, "e": self.entry.id}
        approvals = {"entries": [{"id": str(self.entry.id), "version": 1}]}
        rejection = {"version": 1, "reason": "no"}
        users = [
            self.bearer(user)
            for user in (self.other_trainee, self.other_promoter_tutor, self.other_host_tutor)
        ]
        self.assertEqual(len(users), 3)
        before = self.snapshot()
        for user in (self.other_trainee, self.other_promoter_tutor, self.other_host_tutor):
            self.assert_hidden(user, "GET", base, ids)
            self.assert_hidden(user, "GET", base + "/register", ids)
        for user in (self.other_promoter_tutor, self.other_host_tutor):
            self.assert_hidden(user, "POST", base + "/approve", ids)
            self.assert_hidden(user, "POST", base + "/reject", ids, {"reason": "no"})
            self.assert_hidden(user, "GET", base + "/feedback", ids)
        self.assert_hidden(self.other_trainee, "POST", base + "/cancel", ids)
        for user in (self.other_trainee, self.other_promoter_tutor):
            entries = base + "/register/entries"
            self.assert_hidden(user, "POST", entries, ids, entry_body("14:00", "15:00"))
            self.assert_hidden(user, "PUT", entries + "/{e}", entry_ids, entry_body())
            self.assert_hidden(user, "DELETE", entries + "/{e}", entry_ids)
        self.assert_hidden(
            self.other_promoter_tutor,
            "POST",
            base + "/register/final-approval",
            ids,
            {"approvedMinutes": 0},
        )
        self.assert_hidden(
            self.other_host_tutor, "POST", base + "/register/approvals", ids, approvals
        )
        self.assert_hidden(
            self.other_host_tutor,
            "POST",
            base + "/register/entries/{e}/reject",
            entry_ids,
            rejection,
        )
        self.assert_hidden(self.other_host_tutor, "POST", base + "/feedback", ids, {"text": "x"})
        self.assertEqual(self.snapshot(), before)

    def test_an_entry_of_another_register_under_my_internship(self):
        mine = self.internship("ACTIVE", self.other_trainee, self.other_promoter_tutor)
        for user in (self.other_trainee, self.other_promoter_tutor):
            path = f"/api/internships/{mine.id}/register/entries/{self.entry.id}"
            self.refused(user, "PUT", path, 404, "NOT_FOUND", entry_body())
            self.refused(user, "DELETE", path, 404, "NOT_FOUND")
        base = f"/api/internships/{mine.id}/register"
        self.refused(
            self.host_tutor,
            "POST",
            base + "/approvals",
            409,
            "ENTRY_CHANGED",
            {"entries": [{"id": str(self.entry.id), "version": 1}]},
        )
        self.refused(
            self.host_tutor,
            "POST",
            f"{base}/entries/{self.entry.id}/reject",
            409,
            "ENTRY_CHANGED",
            {"version": 1, "reason": "no"},
        )
        reload(self.entry)
        self.assertEqual((self.entry.status, self.entry.version), ("PENDING", 1))

    def test_offers_trainees_and_notifications_of_others(self):
        offer = {"o": self.offer.id}
        trainee = {"s": self.trainee.id}
        notification = rows(Notification).create(user=self.trainee, type="HOURS_REACHED")
        self.assert_hidden(self.other_host_tutor, "GET", "/api/offers/{o}", offer)
        self.assert_hidden(self.other_host_tutor, "PUT", "/api/offers/{o}", offer, offer_body())
        self.assert_hidden(self.other_host_tutor, "GET", "/api/offers/{o}/pending-requests", offer)
        self.assert_hidden(self.other_promoter_tutor, "GET", "/api/trainees/{s}", trainee)
        self.assert_hidden(
            self.other_promoter_tutor, "GET", "/api/trainees/{s}/recommendations", trainee
        )
        for user in (self.other_trainee, self.promoter_tutor, self.host_tutor, self.admin):
            self.assert_hidden(user, "POST", "/api/notifications/{n}/read", {"n": notification.id})
        self.refused(
            self.other_promoter_tutor,
            "POST",
            "/api/proposals",
            404,
            "NOT_FOUND",
            {"traineeId": str(self.trainee.id), "offerId": str(self.offer.id)},
        )
        reload(notification)
        self.assertIsNone(notification.read_at)
        self.assertFalse(rows(Proposal).exists())

    def test_lists_only_hold_what_is_mine(self):
        def ids(user, path):
            found = self.ok(user, "GET", path)
            items = found["items"] if isinstance(found, dict) else found
            return {item["id"] for item in items}

        mine = {str(self.active.id)}
        for user in (self.trainee, self.promoter_tutor, self.host_tutor, self.admin):
            self.assertEqual(ids(user, "/api/internships"), mine, user.email)
        for user in (self.other_trainee, self.other_promoter_tutor, self.other_host_tutor):
            self.assertEqual(ids(user, "/api/internships"), set(), user.email)
        self.assertEqual(ids(self.promoter_tutor, "/api/trainees"), {str(self.trainee.id)})
        self.assertEqual(ids(self.other_host_tutor, "/api/offers"), set())
        self.assertEqual(ids(self.host_tutor, "/api/offers"), {str(self.offer.id)})

    def test_admin_actions_on_unknown_ids(self):
        for method, path, body in (
            ("POST", "/api/users/{}/temporary-password", None),
            ("POST", "/api/users/{}/deactivate", {}),
            ("POST", "/api/users/{}/reactivate", None),
            ("POST", "/api/users/{}/erase", {"confirmEmail": "a@studenti.ente.test"}),
            ("PUT", "/api/users/{}/trainee-code", {"traineeCode": "1"}),
            ("PUT", "/api/host-organizations/{}/agreement", {"status": "INACTIVE"}),
            ("GET", "/api/host-organizations/{}/pending-requests", None),
            ("GET", "/api/host-organizations/{}/tutors", None),
            (
                "POST",
                "/api/host-organizations/{}/tutors",
                {"email": "n@acme.test", "firstName": "a", "lastName": "b"},
            ),
            ("POST", "/api/internships/{}/interrupt", {"reason": "no"}),
            ("GET", "/api/offers/{}", None),
            ("PUT", "/api/offers/{}", offer_body()),
            ("GET", "/api/offers/{}/pending-requests", None),
        ):
            for value in (uuid4(), "not-an-id"):
                with self.subTest(path=path, value=value):
                    self.refused(self.admin, method, path.format(value), 404, "NOT_FOUND", body)

    def test_feedback_is_read_by_its_host_organization_and_the_current_promoter_tutor_only(self):
        path = f"/api/internships/{self.active.id}/feedback"
        made = self.ok(self.host_tutor, "POST", path, {"text": "Bravo"}, 201)
        self.assertEqual(made["author"], {"firstName": "Dele", "lastName": "Acme"})
        for user in (self.host_tutor, self.promoter_tutor):
            self.assertEqual([f["id"] for f in self.ok(user, "GET", path)], [made["id"]])
        for user in (self.trainee, self.admin):
            self.refused(user, "GET", path, 403, "FORBIDDEN")
        for method in ("PUT", "DELETE", "PATCH"):
            self.assertEqual(self.call(self.host_tutor, method, path).status_code, 405)
