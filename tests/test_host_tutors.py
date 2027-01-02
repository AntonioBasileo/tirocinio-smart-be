"""Several host tutors for one organization: what each one sees, and the passage of the offers to a
colleague (contract N4, N5). The notifications are in test_notifications."""

from sqlalchemy import update

from tests.browser import Browser
from tests.orm import before_lock, reload, rows
from tests.support import PASSWORD, make_user
from tests.world import (
    WorldTestCase,
    entry_body,
    give_temporary_password,
    make_entry,
    make_offer,
    offer_body,
)
from tirocinio_smart.models import Feedback, HostOrganization, Offer, Role, User


class ColleagueTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.colleague = self.tutor("collega@acme.test", self.host_organization)

    def tutor(self, email, organization, **fields):
        return make_user(email, Role.HOST_TUTOR, host_organization=organization, **fields)

    def deactivate(self, tutor, replacement=None, status=200):
        body = {"replacementHostTutorId": str(replacement)} if replacement else {}
        return self.ok(self.admin, "POST", f"/api/users/{tutor.id}/deactivate", body, status)

    def ids(self, user, path):
        found = self.ok(user, "GET", path)
        return {item["id"] for item in (found["items"] if isinstance(found, dict) else found)}


class ColleaguesTests(ColleagueTestCase):
    """The colleague of the same organization is as much a stranger as another organization."""

    def setUp(self):
        super().setUp()
        self.active = self.internship("ACTIVE")
        self.entry = make_entry(self.active)
        self.waiting = self.internship(
            "PENDING_HOST", self.other_trainee, self.other_promoter_tutor
        )

    def test_every_offer_and_internship_of_a_colleague_answers_404(self):
        offer = f"/api/offers/{self.offer.id}"
        base = f"/api/internships/{self.active.id}"
        waiting = f"/api/internships/{self.waiting.id}"
        entry = {"id": str(self.entry.id), "version": 1}
        rejection = {"version": 1, "reason": "no"}
        for method, path, body in (
            ("GET", offer, None),
            ("PUT", offer, offer_body()),
            ("GET", offer + "/pending-requests", None),
            ("GET", base, None),
            ("GET", base + "/register", None),
            ("GET", base + "/feedback", None),
            ("POST", base + "/feedback", {"text": "x"}),
            ("POST", base + "/register/approvals", {"entries": [entry]}),
            ("POST", f"{base}/register/entries/{self.entry.id}/reject", rejection),
            ("GET", waiting, None),
            ("POST", waiting + "/approve", None),
            ("POST", waiting + "/reject", {"reason": "no"}),
        ):
            with self.subTest(method=method, path=path):
                self.refused(self.colleague, method, path, 404, "NOT_FOUND", body)
        self.assertEqual(self.ids(self.colleague, "/api/offers"), set())
        self.assertEqual(self.ids(self.colleague, "/api/internships"), set())
        reload(self.entry)
        self.assertEqual((self.entry.status, rows(Feedback).count()), ("PENDING", 0))

    def test_a_host_tutor_never_finds_nor_reads_a_trainee_code(self):
        self.assertEqual(self.ids(self.host_tutor, "/api/internships?q=0512100001"), set())
        found = self.ok(self.host_tutor, "GET", f"/api/internships/{self.active.id}")
        self.assertNotIn("0512100001", str(found))
        self.assertNotIn("traineeCode", str(found))
        # The control: the code is there, and who may search by it finds it.
        for user in (self.admin, self.promoter_tutor):
            found = self.ids(user, "/api/internships?q=0512100001")
            self.assertEqual(found, {str(self.active.id)})

    def test_the_offer_shows_its_tutor_without_the_email(self):
        found = self.ok(self.trainee, "GET", f"/api/offers/{self.offer.id}")
        self.assertEqual(
            found["hostTutor"],
            {"id": str(self.host_tutor.id), "firstName": "Dele", "lastName": "Acme"},
        )


class HandOverTests(ColleagueTestCase):
    def setUp(self):
        super().setUp()
        self.closed = make_offer(self.host_organization, title="Chiusa", status="CLOSED")
        self.done = self.internship("COMPLETED", offer=self.closed)
        make_entry(self.done, status="APPROVED")
        rows(Feedback).create(internship=self.done, author=self.host_tutor, text="ok")
        self.waiting = self.internship(
            "PENDING_HOST", self.other_trainee, self.other_promoter_tutor
        )
        base = f"/api/internships/{self.done.id}"
        self.paths = [base, base + "/register", base + "/feedback"]

    def assert_everything_passed(self):
        offers = {str(self.offer.id), str(self.closed.id)}
        self.assertEqual(self.ids(self.colleague, "/api/offers"), offers)
        for path in self.paths:
            self.ok(self.colleague, "GET", path)
        self.ok(self.colleague, "POST", f"/api/internships/{self.waiting.id}/approve")

    def test_by_deactivation_every_offer_closed_ones_too(self):
        former = self.bearer(self.host_tutor)
        answer = self.deactivate(self.host_tutor, self.colleague.id)
        self.assertEqual(answer["status"], "DISABLED")
        self.assert_problem(Browser().get("/api/me", former), 401, "UNAUTHENTICATED")
        self.assertEqual(Browser().sign_in(self.host_tutor.email, PASSWORD).status_code, 401)
        self.assert_everything_passed()
        self.assertFalse(rows(Offer).filter(host_tutor=self.host_tutor).exists())
        # The history keeps the name of who wrote it.
        (feedback,) = self.ok(self.colleague, "GET", self.paths[2])
        self.assertEqual(feedback["author"]["lastName"], "Acme")

    def test_by_changing_the_tutor_of_the_offers(self):
        for offer, status in ((self.offer, "OPEN"), (self.closed, "CLOSED")):
            body = offer_body(hostTutorId=str(self.colleague.id), status=status)
            self.ok(self.admin, "PUT", f"/api/offers/{offer.id}", body)
        for path in self.paths:
            self.refused(self.host_tutor, "GET", path, 404, "NOT_FOUND")
        self.assert_everything_passed()

    def test_without_a_tutor_in_the_body_the_offer_keeps_its_own(self):
        absent = offer_body()
        del absent["hostTutorId"]
        for body in (absent, offer_body(hostTutorId=None)):
            made = self.ok(self.admin, "PUT", f"/api/offers/{self.offer.id}", body)
            self.assertEqual(made["hostTutor"]["id"], str(self.host_tutor.id))

    def test_the_replacement_is_needed_and_must_be_an_active_colleague(self):
        off = self.tutor("off@acme.test", self.host_organization, status="DISABLED")
        answer = self.deactivate(self.host_tutor, status=409)
        self.assertEqual(answer["code"], "REPLACEMENT_HOST_TUTOR_REQUIRED")
        for replacement in (
            self.host_tutor.id,
            self.other_host_tutor.id,
            off.id,
            self.admin.id,
            self.trainee.id,
        ):
            with self.subTest(replacement=replacement):
                answer = self.deactivate(self.host_tutor, replacement, 422)
                self.assertEqual(
                    (answer["code"], answer["errors"][0]["field"]),
                    ("VALIDATION_ERROR", "replacementHostTutorId"),
                )
        reload(self.host_tutor)
        self.assertEqual(self.host_tutor.status, "ACTIVE")
        self.assertEqual(rows(Offer).filter(host_tutor=self.host_tutor).count(), 2)

    def test_the_replacement_of_a_promoter_tutor_does_not_serve_here(self):
        body = {"replacementPromoterTutorId": str(self.colleague.id)}
        path = f"/api/users/{self.host_tutor.id}/deactivate"
        self.refused(self.admin, "POST", path, 409, "REPLACEMENT_HOST_TUTOR_REQUIRED", body)


class NeverEnteredTests(ColleagueTestCase):
    def assert_deleted_and_email_free(self, tutor, replacement=None):
        body = {"replacementHostTutorId": str(replacement.id)} if replacement else {}
        response = self.call(self.admin, "POST", f"/api/users/{tutor.id}/deactivate", body)
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertFalse(rows(User).filter(pk=tutor.pk).exists())
        path = f"/api/host-organizations/{self.host_organization.id}/tutors"
        body = {"email": tutor.email, "firstName": "a", "lastName": "b"}
        self.ok(self.admin, "POST", path, body, 201)

    def test_without_offers(self):
        give_temporary_password(self.colleague)
        self.assert_deleted_and_email_free(self.colleague)

    def test_with_offers_a_replacement_is_still_needed(self):
        give_temporary_password(self.host_tutor)
        answer = self.deactivate(self.host_tutor, status=409)
        self.assertEqual(answer["code"], "REPLACEMENT_HOST_TUTOR_REQUIRED")
        self.assert_deleted_and_email_free(self.host_tutor, self.colleague)
        reload(self.offer)
        self.assertEqual(self.offer.host_tutor_id, self.colleague.pk)

    def test_who_has_already_signed_in_once_is_kept(self):
        self.tokens_for(self.colleague, Browser())
        give_temporary_password(self.colleague)  # A later reset does not make them new again.
        self.assertEqual(self.deactivate(self.colleague)["status"], "DISABLED")


class LastTutorAndReactivationTests(ColleagueTestCase):
    def setUp(self):
        super().setUp()
        self.deactivate(self.colleague)

    def test_the_last_tutor_with_offers_waits_for_a_new_one(self):
        answer = self.deactivate(self.host_tutor, status=409)
        self.assertEqual(answer["code"], "REPLACEMENT_HOST_TUTOR_REQUIRED")
        path = f"/api/host-organizations/{self.host_organization.id}/tutors"
        body = {"email": "nuovo@acme.test", "firstName": "a", "lastName": "b"}
        made = self.ok(self.admin, "POST", path, body, 201)["user"]
        self.assertEqual(
            (made["role"], made["hostOrganizationId"], made["mustChangePassword"]),
            ("HOST_TUTOR", str(self.host_organization.id), True),
        )
        self.deactivate(self.host_tutor, made["id"])
        listed = self.ok(self.admin, "GET", path)
        self.assertEqual(
            {(t["email"], t["status"]) for t in listed},
            {
                ("hr@acme.test", "DISABLED"),
                ("collega@acme.test", "DISABLED"),
                ("nuovo@acme.test", "ACTIVE"),
            },
        )

    def test_the_last_tutor_without_offers_leaves_the_organization_without(self):
        self.deactivate(self.other_host_tutor)
        organization = rows(HostOrganization).get(pk=self.other_host_organization.pk)
        tutors = rows(User).filter(host_organization_id=organization.pk, status="ACTIVE")
        self.assertFalse(tutors.exists())
        body = offer_body(hostTutorId=str(self.other_host_tutor.id))
        self.refused(self.admin, "POST", "/api/offers", 422, "HOST_TUTOR_REQUIRED", body)

    def test_reactivated_in_the_same_organization_without_the_offers(self):
        made = self.ok(self.admin, "POST", f"/api/users/{self.colleague.id}/reactivate")
        self.assertEqual(
            (made["user"]["status"], made["user"]["hostOrganizationId"]),
            ("ACTIVE", str(self.host_organization.id)),
        )
        self.deactivate(self.host_tutor, self.colleague.id)
        answer = self.ok(self.admin, "POST", f"/api/users/{self.host_tutor.id}/reactivate")
        self.assertTrue(answer["user"]["mustChangePassword"])
        self.assertFalse(rows(Offer).filter(host_tutor=self.host_tutor).exists())


class TakenAwayMeanwhileTests(ColleagueTestCase):
    """The tutor is deactivated after the request has named it and before the organization is
    locked."""

    def deactivated_before_the_lock(self):
        def meanwhile(session):
            colleague = update(User).where(User.id == self.colleague.pk)
            unseen = {"synchronize_session": False}
            session.execute(colleague.values(status="DISABLED"), execution_options=unseen)

        return before_lock(HostOrganization, meanwhile)

    def test_a_new_offer_of_the_administrator(self):
        body = offer_body(hostTutorId=str(self.colleague.id))
        self.bearer(self.admin)
        with self.deactivated_before_the_lock():
            self.refused(self.admin, "POST", "/api/offers", 422, "HOST_TUTOR_REQUIRED", body)
        self.assertEqual(rows(Offer).count(), 1)

    def test_the_own_offer_of_the_deactivated_tutor(self):
        self.bearer(self.colleague)
        with self.deactivated_before_the_lock():
            self.refused(self.colleague, "POST", "/api/offers", 403, "FORBIDDEN", offer_body())
        self.assertEqual(rows(Offer).count(), 1)


class WritingTests(ColleagueTestCase):
    def test_after_the_hand_over_the_former_tutor_writes_nothing_with_the_same_token(self):
        active = self.internship("ACTIVE")
        base = f"/api/internships/{active.id}/register"
        entry = self.ok(self.trainee, "POST", base + "/entries", entry_body(), 201)
        former = self.bearer(self.host_tutor)
        body = offer_body(hostTutorId=str(self.colleague.id))
        self.ok(self.admin, "PUT", f"/api/offers/{self.offer.id}", body)
        seen = {"entries": [{"id": entry["id"], "version": 1}]}
        self.refused(self.host_tutor, "POST", base + "/approvals", 404, "NOT_FOUND", seen)
        self.assertEqual(self.bearer(self.host_tutor), former)
        self.ok(self.colleague, "POST", base + "/approvals", seen, 204)


class NewTutorTests(ColleagueTestCase):
    def test_a_bad_request_creates_nothing(self):
        path = f"/api/host-organizations/{self.host_organization.id}/tutors"
        good = {"email": "n@acme.test", "firstName": "a", "lastName": "b"}
        before = rows(User).count()
        for change, status, code, field in (
            ({"email": "not an email"}, 422, "VALIDATION_ERROR", "email"),
            ({"firstName": " "}, 422, "VALIDATION_ERROR", "firstName"),
            ({"role": "ADMIN"}, 422, "VALIDATION_ERROR", "role"),
            (
                {"hostOrganizationId": str(self.other_host_organization.id)},
                422,
                "VALIDATION_ERROR",
                "hostOrganizationId",
            ),
            ({"email": "ADMIN@ente.test"}, 409, "EMAIL_ALREADY_USED", "email"),
        ):
            with self.subTest(change=change):
                response = self.refused(
                    self.admin, "POST", path, status, code, good | change, field=field
                )
                self.assertNotIn(b"temporaryPassword", response.content)
        self.assertEqual(rows(User).count(), before)
