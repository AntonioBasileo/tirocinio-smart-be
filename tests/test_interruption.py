"""An administrator stops an active internship (contract §7, decision of the user)."""

from datetime import UTC, datetime
from unittest import mock

from tests.world import (
    WorldTestCase,
    entry_body,
    make_entry,
    make_offer,
    offer_body,
)
from tirocinio.models import Feedback, Internship, Notification, RegisterEntry, User

REASON = "Lo studente non si presenta"


class InterruptionTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.active = self.internship("ACTIVE", professor_approved_at="2026-01-01T00:00:00Z")
        self.base = f"/api/internships/{self.active.id}"
        self.register = self.base + "/register"

    def interrupt(self, reason=REASON):
        return self.ok(self.admin, "POST", self.base + "/interrupt", {"reason": reason})


class InterruptTests(InterruptionTestCase):
    def test_state_and_reason_read_by_everyone_involved(self):
        made = self.interrupt(f"  {REASON}  ")
        self.assertEqual(
            (made["status"], made["interruptionReason"], made["completedAt"]),
            ("INTERRUPTED", REASON, None),
        )
        self.assertIsNotNone(made["interruptedAt"])
        for user in (self.student, self.professor, self.delegate, self.admin):
            with self.subTest(role=user.role):
                found = self.ok(user, "GET", self.base)
                self.assertEqual(found["interruptionReason"], REASON)
                listed = self.ok(user, "GET", "/api/internships?status=INTERRUPTED")
                self.assertEqual([i["id"] for i in listed["items"]], [str(self.active.id)])
        for user in (self.other_student, self.other_professor, self.other_delegate):
            self.refused(user, "GET", self.base, 404, "NOT_FOUND")

    def test_others_have_no_reason_or_date(self):
        found = self.ok(self.student, "GET", self.base)
        self.assertEqual((found["interruptedAt"], found["interruptionReason"]), (None, None))

    def test_only_an_administrator(self):
        for user in (self.student, self.professor, self.delegate):
            self.refused(user, "POST", self.base + "/interrupt", 403, "FORBIDDEN", {"reason": "no"})
        self.active.refresh_from_db()
        self.assertEqual(self.active.status, "ACTIVE")

    def test_the_reason_is_required(self):
        for body in ({}, {"reason": ""}, {"reason": "   "}, {"reason": "x" * 1001}):
            with self.subTest(body=str(body)[:30]):
                path = self.base + "/interrupt"
                self.refused(
                    self.admin, "POST", path, 422, "VALIDATION_ERROR", body, field="reason"
                )
        self.assertFalse(Notification.objects.exists())
        self.interrupt("x" * 1000)

    def test_only_an_active_internship(self):
        for status in (
            "PENDING_PROFESSOR",
            "PENDING_COMPANY",
            "REJECTED",
            "CANCELLED",
            "COMPLETED",
        ):
            self.active.status = status
            self.active.save()
            with self.subTest(status=status):
                self.refused(
                    self.admin,
                    "POST",
                    self.base + "/interrupt",
                    409,
                    "INTERNSHIP_NOT_ACTIVE",
                    {"reason": "no"},
                )
        self.assertFalse(Notification.objects.exists())

    def test_it_cannot_be_repeated_or_undone(self):
        self.interrupt()
        path = self.base + "/interrupt"
        body = {"reason": "Altro motivo"}
        self.refused(self.admin, "POST", path, 409, "INTERNSHIP_NOT_ACTIVE", body)
        for user in (self.professor, self.delegate):
            self.refused(user, "POST", self.base + "/approve", 409, "INTERNSHIP_STATE_INVALID")
        self.refused(self.student, "POST", self.base + "/cancel", 409, "INTERNSHIP_STATE_INVALID")
        self.assertEqual(self.ok(self.admin, "GET", self.base)["interruptionReason"], REASON)
        self.assertEqual(Notification.objects.count(), 1)

    def test_only_the_student_is_told(self):
        self.interrupt()
        (notification,) = self.ok(self.student, "GET", "/api/notifications")["items"]
        self.assertEqual(
            (
                notification["type"],
                notification["internshipId"],
                notification["offerTitle"],
                notification["companyName"],
            ),
            ("INTERNSHIP_INTERRUPTED", str(self.active.id), "Stage", "Acme"),
        )
        for user in (self.professor, self.delegate, self.admin):
            self.assertEqual(self.ok(user, "GET", "/api/notifications")["items"], [])

    def test_all_or_nothing(self):
        with (
            mock.patch(
                "tirocinio.services.admin.Notification.objects.create", side_effect=RuntimeError
            ),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.ok(self.admin, "POST", self.base + "/interrupt", {"reason": "no"}, 500)
        self.active.refresh_from_db()
        self.assertEqual((self.active.status, self.active.interrupted_at), ("ACTIVE", None))


class AfterInterruptionTests(InterruptionTestCase):
    def setUp(self):
        super().setUp()
        self.entry = make_entry(self.active, 9, 11)
        self.approved = make_entry(self.active, 12, 14, status="APPROVED")
        Feedback.objects.create(internship=self.active, author=self.delegate, text="Prima")
        self.interrupt()

    def test_the_register_is_read_only(self):
        for user in (self.student, self.professor, self.delegate):
            found = self.ok(user, "GET", self.register)
            self.assertEqual(
                (len(found["entries"]), found["approvedMinutes"], found["finalApproval"]),
                (2, 120, None),
            )
        self.refused(self.admin, "GET", self.register, 403, "FORBIDDEN")
        entry = f"{self.register}/entries/{self.entry.id}"
        for user, method, path, body in (
            (self.student, "POST", self.register + "/entries", entry_body("15:00", "16:00")),
            (self.professor, "PUT", entry, entry_body()),
            (self.student, "DELETE", entry, None),
            (
                self.delegate,
                "POST",
                self.register + "/approvals",
                {"entries": [{"id": str(self.entry.id), "version": 1}]},
            ),
            (self.delegate, "POST", entry + "/reject", {"version": 1, "reason": "no"}),
            (
                self.professor,
                "POST",
                self.register + "/final-approval",
                {"approvedMinutes": 120},
            ),
        ):
            with self.subTest(method=method, path=path):
                self.refused(user, method, path, 409, "INTERNSHIP_NOT_ACTIVE", body)
        self.assertEqual(RegisterEntry.objects.count(), 2)

    def test_no_new_feedback_but_the_old_one_stays(self):
        path = self.base + "/feedback"
        self.refused(self.delegate, "POST", path, 409, "INTERNSHIP_NOT_ACTIVE", {"text": "Dopo"})
        for user in (self.delegate, self.professor):
            self.assertEqual([f["text"] for f in self.ok(user, "GET", path)], ["Prima"])

    def test_a_new_request_starts_from_zero(self):
        body = {"offerId": str(self.offer.id)}
        made = self.ok(self.student, "POST", "/api/internships", body, 201)
        self.assertEqual(
            (made["status"], made["loggedMinutes"], made["approvedMinutes"]),
            ("PENDING_PROFESSOR", 0, 0),
        )
        self.assertEqual((made["interruptedAt"], made["interruptionReason"]), (None, None))
        new = f"/api/internships/{made['id']}"
        self.ok(self.professor, "POST", new + "/approve")
        self.ok(self.delegate, "POST", new + "/approve")
        found = self.ok(self.student, "GET", new + "/register")
        self.assertEqual(
            (found["entries"], found["loggedMinutes"], found["approvedMinutes"]), ([], 0, 0)
        )
        self.refused(
            self.professor,
            "POST",
            new + "/register/final-approval",
            409,
            "REGISTER_NOT_APPROVABLE",
            {"approvedMinutes": 120},
        )

    def test_the_professor_can_be_changed(self):
        body = {
            "professorId": str(self.other_professor.id),
            "hardSkills": [],
            "softSkills": [],
        }
        self.ok(self.student, "PUT", "/api/me/student-profile", body)
        self.assertEqual(self.ok(self.other_professor, "GET", self.base)["status"], "INTERRUPTED")
        self.refused(self.professor, "GET", self.base, 404, "NOT_FOUND")

    def test_the_student_can_then_be_erased(self):
        path = f"/api/users/{self.student.id}/erase"
        with self.assertLogs("tirocinio.services.admin", "WARNING"):
            self.ok(self.admin, "POST", path, {"confirmEmail": self.student.email}, 204)
        for model in (Internship, RegisterEntry, Feedback, Notification):
            self.assertFalse(model.objects.exists(), model.__name__)
        self.assertFalse(User.objects.filter(pk=self.student.pk).exists())

    def test_the_professor_can_be_deactivated_and_history_stays(self):
        body = {"replacementProfessorId": str(self.other_professor.id)}
        self.ok(self.admin, "POST", f"/api/users/{self.professor.id}/deactivate", body)
        self.active.refresh_from_db()
        self.assertEqual(self.active.professor_id, self.professor.pk)
        self.ok(self.other_professor, "GET", self.register)

    def test_closing_the_offer_does_not_remove_it(self):
        self.ok(self.admin, "PUT", f"/api/offers/{self.offer.id}", offer_body(status="CLOSED"))
        self.assertEqual(Internship.objects.get().status, "INTERRUPTED")
        self.assertEqual(Notification.objects.count(), 1)


class LevelChangeTests(WorldTestCase):
    def test_a_waiting_request_goes_on(self):
        waiting = self.internship("PENDING_PROFESSOR", requested_at=datetime.now(UTC))
        path = f"/api/offers/{self.offer.id}"
        self.ok(self.admin, "PUT", path, offer_body(degreeLevel="MASTER"))
        base = f"/api/internships/{waiting.id}"
        made = self.ok(self.professor, "POST", base + "/approve")
        self.assertEqual(made["status"], "PENDING_COMPANY")
        self.assertEqual(self.ok(self.delegate, "POST", base + "/approve")["status"], "ACTIVE")
        # But a new request checks the level.
        other = make_offer(self.company, degree_level="MASTER")
        self.refused(
            self.other_student,
            "POST",
            "/api/internships",
            409,
            "DEGREE_LEVEL_MISMATCH",
            {"offerId": str(other.id)},
        )
