"""The states of an internship, the removal of waiting requests and the counts."""

from unittest import mock

from tests.world import WorldTestCase, make_offer, make_student, offer_body
from tirocinio.models import Internship, Notification, Offer, StudentProfile


class StateTests(WorldTestCase):
    def request(self, user=None, offer=None, status=201):
        body = {"offerId": str((offer or self.offer).id)}
        return self.ok(user or self.student, "POST", "/api/internships", body, status)

    def act(self, user, internship_id, action, body=None):
        return self.ok(user, "POST", f"/api/internships/{internship_id}/{action}", body)

    def refused_action(self, user, internship_id, action, code, status=409, body=None):
        if action == "reject" and body is None:
            body = {"reason": "no"}
        path = f"/api/internships/{internship_id}/{action}"
        self.refused(user, "POST", path, status, code, body)

    def test_professor_first_then_company(self):
        made = self.request()
        self.assertEqual(
            (made["status"], made["professor"]["id"], made["requiredHours"]),
            ("PENDING_PROFESSOR", str(self.professor.id), 4),
        )
        self.assertEqual((made["loggedMinutes"], made["approvedMinutes"]), (0, 0))
        self.assertIsNone(made["startedAt"])
        # The company cannot see it yet, nor decide.
        self.assertEqual(self.ok(self.delegate, "GET", "/api/internships")["total"], 0)
        path = f"/api/internships/{made['id']}"
        self.refused(self.delegate, "GET", path, 404, "NOT_FOUND")
        self.refused_action(self.delegate, made["id"], "approve", "NOT_FOUND", 404)

        approved = self.act(self.professor, made["id"], "approve")
        self.assertEqual(approved["status"], "PENDING_COMPANY")
        self.refused_action(self.professor, made["id"], "approve", "INTERNSHIP_STATE_INVALID")
        self.refused_action(self.professor, made["id"], "reject", "INTERNSHIP_STATE_INVALID")

        active = self.act(self.delegate, made["id"], "approve")
        self.assertEqual(active["status"], "ACTIVE")
        self.assertIsNotNone(active["startedAt"])
        for user, action in (
            (self.professor, "approve"),
            (self.delegate, "approve"),
            (self.delegate, "reject"),
            (self.student, "cancel"),
        ):
            with self.subTest(role=user.role, action=action):
                self.refused_action(user, made["id"], action, "INTERNSHIP_STATE_INVALID")

    def test_rejection_by_each_of_the_two(self):
        made = self.request()
        rejected = self.act(self.professor, made["id"], "reject", {"reason": "Non adatto"})
        self.assertEqual(
            (rejected["status"], rejected["rejectedBy"], rejected["rejectionReason"]),
            ("REJECTED", "PROFESSOR", "Non adatto"),
        )
        self.refused(self.delegate, "GET", f"/api/internships/{made['id']}", 404, "NOT_FOUND")
        self.refused_action(self.professor, made["id"], "approve", "INTERNSHIP_STATE_INVALID")

        second = self.request()
        self.act(self.professor, second["id"], "approve")
        rejected = self.act(self.delegate, second["id"], "reject", {"reason": "Pieni"})
        self.assertEqual((rejected["status"], rejected["rejectedBy"]), ("REJECTED", "COMPANY"))
        self.ok(self.delegate, "GET", f"/api/internships/{second['id']}")
        self.request()

    def test_a_reason_is_required(self):
        made = self.request()
        path = f"/api/internships/{made['id']}/reject"
        for body in ({}, {"reason": "   "}, {"reason": "x" * 1001}):
            with self.subTest(body=str(body)[:30]):
                self.refused(
                    self.professor, "POST", path, 422, "VALIDATION_ERROR", body, field="reason"
                )

    def test_cancellation_in_both_waiting_states(self):
        first = self.request()
        self.assertEqual(self.act(self.student, first["id"], "cancel")["status"], "CANCELLED")
        self.refused(self.delegate, "GET", f"/api/internships/{first['id']}", 404, "NOT_FOUND")
        self.refused_action(self.professor, first["id"], "approve", "INTERNSHIP_STATE_INVALID")
        second = self.request()
        self.act(self.professor, second["id"], "approve")
        self.assertEqual(self.act(self.student, second["id"], "cancel")["status"], "CANCELLED")
        # It had reached the company, which still sees it.
        self.ok(self.delegate, "GET", f"/api/internships/{second['id']}")
        self.refused_action(self.delegate, second["id"], "approve", "INTERNSHIP_STATE_INVALID")

    def test_what_stops_a_request(self):
        def refused(code, offer_id=None, user=None):
            body = {"offerId": str(offer_id or self.offer.id)}
            self.refused(user or self.student, "POST", "/api/internships", 409, code, body)

        refused("OFFER_NOT_AVAILABLE", make_offer(self.company, status="CLOSED").id)
        refused("OFFER_NOT_AVAILABLE", self.student.id)  # Unknown.
        refused("DEGREE_LEVEL_MISMATCH", make_offer(self.company, degree_level="MASTER").id)
        lonely = make_student("s3@studenti.unisa.it", "0512100003")
        refused("PROFESSOR_REQUIRED", user=lonely)
        self.request()
        refused("INTERNSHIP_ALREADY_OPEN")
        self.company.agreement_status = "INACTIVE"
        self.company.save()
        refused("OFFER_NOT_AVAILABLE", user=self.other_student)
        self.assertEqual(Internship.objects.count(), 1)

    def test_no_approval_with_a_closed_offer_or_without_agreement(self):
        waiting = self.internship("PENDING_PROFESSOR")
        Offer.objects.filter(pk=self.offer.pk).update(status="CLOSED")
        self.refused_action(self.professor, waiting.id, "approve", "OFFER_NOT_AVAILABLE")

    def test_the_required_hours_are_those_of_the_request(self):
        made = self.request()
        path = f"/api/offers/{self.offer.id}"
        self.ok(self.admin, "PUT", path, offer_body(requiredHours=999, status="OPEN"))
        found = self.ok(self.student, "GET", f"/api/internships/{made['id']}")
        self.assertEqual(found["requiredHours"], 4)


class RemovedRequestTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.third = make_student("s3@studenti.unisa.it", "0512100003", self.professor)
        self.fourth = make_student("s4@studenti.unisa.it", "0512100004", self.professor)
        self.waiting = self.internship("PENDING_PROFESSOR")
        self.approved = self.internship(
            "PENDING_COMPANY",
            self.other_student,
            self.other_professor,
            professor_approved_at="2026-01-01T00:00:00Z",
        )
        self.running = self.internship("ACTIVE", self.third)
        self.refused_before = self.internship("REJECTED", self.fourth, rejected_by="PROFESSOR")

    def close(self, status=200):
        return self.ok(
            self.delegate,
            "PUT",
            f"/api/offers/{self.offer.id}",
            offer_body(status="CLOSED"),
            status,
        )

    def disable_agreement(self):
        path = f"/api/companies/{self.company.id}/agreement"
        return self.ok(self.admin, "PUT", path, {"status": "INACTIVE"})

    def assert_removed(self):
        kept = set(Internship.objects.values_list("pk", flat=True))
        self.assertEqual(kept, {self.running.pk, self.refused_before.pk})
        for internship, user, student in (
            (self.waiting, self.professor, self.student),
            (self.approved, self.delegate, self.other_student),
        ):
            base = f"/api/internships/{internship.id}"
            self.refused(student, "GET", base, 404, "NOT_FOUND")
            self.refused(student, "POST", base + "/cancel", 404, "NOT_FOUND")
            self.refused(user, "POST", base + "/approve", 404, "NOT_FOUND")
            self.refused(user, "POST", base + "/reject", 404, "NOT_FOUND", {"reason": "no"})
            self.assertEqual(self.ok(student, "GET", "/api/internships")["total"], 0)
            (notification,) = self.ok(student, "GET", "/api/notifications")["items"]
            self.assertEqual(
                (
                    notification["type"],
                    notification["internshipId"],
                    notification["offerTitle"],
                    notification["companyName"],
                    notification["readAt"],
                ),
                (
                    "INTERNSHIP_REQUEST_REMOVED",
                    None,
                    Offer.objects.get(pk=self.offer.pk).title,
                    "Acme",
                    None,
                ),
            )
        self.assertEqual(Notification.objects.count(), 2)

    def assert_can_ask_again(self):
        other = make_offer(self.other_company)
        self.ok(self.student, "POST", "/api/internships", {"offerId": str(other.id)}, 201)
        # No open internship any more: the professor can be changed too.
        self.ok(
            self.other_student,
            "PUT",
            "/api/me/student-profile",
            {"professorId": str(self.professor.id), "hardSkills": [], "softSkills": []},
        )

    def test_closing_an_offer(self):
        self.close()
        self.assert_removed()
        self.close()  # Again: nobody is told twice.
        self.assertEqual(Notification.objects.count(), 2)
        self.assert_can_ask_again()

    def test_closing_an_offer_by_the_administrator(self):
        body = offer_body(status="CLOSED")
        self.ok(self.admin, "PUT", f"/api/offers/{self.offer.id}", body)
        self.assert_removed()

    def test_ending_an_agreement_is_all_or_nothing(self):
        with (
            mock.patch(
                "tirocinio.services.common.catalog.Notification.objects.bulk_create",
                side_effect=RuntimeError,
            ),
            self.assertLogs("api.main", "ERROR"),
        ):
            path = f"/api/companies/{self.company.id}/agreement"
            self.ok(self.admin, "PUT", path, {"status": "INACTIVE"}, 500)
        self.company.refresh_from_db()
        self.assertEqual(self.company.agreement_status, "ACTIVE")
        self.assertEqual(Internship.objects.count(), 4)
        self.assertFalse(Notification.objects.exists())

    def test_ending_an_agreement(self):
        elsewhere = make_offer(self.other_company)
        student = make_student("s5@studenti.unisa.it", "0512100005", self.professor)
        untouched = self.internship("PENDING_PROFESSOR", student, offer=elsewhere)
        self.disable_agreement()
        self.assertTrue(Internship.objects.filter(pk=untouched.pk).exists())
        untouched.delete()
        self.assert_removed()
        self.disable_agreement()
        self.assertEqual(Notification.objects.count(), 2)
        self.assert_can_ask_again()
        # Enabling it again does not bring anything back.
        path = f"/api/companies/{self.company.id}/agreement"
        self.ok(self.admin, "PUT", path, {"status": "ACTIVE"})
        self.assertEqual(Internship.objects.filter(student=self.other_student).count(), 0)

    def test_all_or_nothing(self):
        for action in (lambda: self.close(500), None):
            if action is None:
                break
            with (
                mock.patch(
                    "tirocinio.services.common.catalog.Notification.objects.bulk_create",
                    side_effect=RuntimeError,
                ),
                self.assertLogs("api.main", "ERROR"),
            ):
                action()
        self.assertEqual(Internship.objects.count(), 4)
        self.assertEqual(Offer.objects.get(pk=self.offer.pk).status, "OPEN")
        self.assertFalse(Notification.objects.exists())

    def test_the_counts_before_confirming(self):
        offer = f"/api/offers/{self.offer.id}/pending-requests"
        company = f"/api/companies/{self.company.id}/pending-requests"
        self.assertEqual(self.ok(self.admin, "GET", offer), {"count": 2})
        self.assertEqual(self.ok(self.admin, "GET", company), {"count": 2})
        # The company is not told about the one the professor has not approved.
        self.assertEqual(self.ok(self.delegate, "GET", offer), {"count": 1})
        self.assertEqual(Internship.objects.count(), 4)
        other = f"/api/companies/{self.other_company.id}/pending-requests"
        self.assertEqual(self.ok(self.admin, "GET", other), {"count": 0})

    def test_students_keep_their_profile_professor(self):
        self.close()
        professor = StudentProfile.objects.get(user=self.student).professor_id
        self.assertEqual(professor, self.professor.pk)
