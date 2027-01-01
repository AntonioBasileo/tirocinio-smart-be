"""An administrator stops an active internship (contract §7, decision of the user)."""

from unittest import mock

from tests.world import (
    WorldTestCase,
    entry_body,
    make_entry,
    offer_body,
)
from tirocinio_smart.models import Feedback, Internship, Notification, RegisterEntry, User

REASON = "Lo traineee non si presenta"


class InterruptionTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.active = self.internship("ACTIVE")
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
        for user in (self.trainee, self.promoter_tutor, self.host_tutor, self.admin):
            with self.subTest(role=user.role):
                found = self.ok(user, "GET", self.base)
                self.assertEqual(found["interruptionReason"], REASON)
                listed = self.ok(user, "GET", "/api/internships?status=INTERRUPTED")
                self.assertEqual([i["id"] for i in listed["items"]], [str(self.active.id)])
        for user in (self.other_trainee, self.other_promoter_tutor, self.other_host_tutor):
            self.refused(user, "GET", self.base, 404, "NOT_FOUND")

    def test_others_have_no_reason_or_date(self):
        found = self.ok(self.trainee, "GET", self.base)
        self.assertEqual((found["interruptedAt"], found["interruptionReason"]), (None, None))

    def test_only_an_administrator(self):
        for user in (self.trainee, self.promoter_tutor, self.host_tutor):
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
            "PENDING_HOST",
            "PENDING_PROMOTER",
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
        for user in (self.promoter_tutor, self.host_tutor):
            self.refused(user, "POST", self.base + "/approve", 409, "INTERNSHIP_STATE_INVALID")
        self.refused(self.trainee, "POST", self.base + "/cancel", 409, "INTERNSHIP_STATE_INVALID")
        self.assertEqual(self.ok(self.admin, "GET", self.base)["interruptionReason"], REASON)
        self.assertEqual(Notification.objects.count(), 1)

    def test_only_the_trainee_is_told(self):
        self.interrupt()
        (notification,) = self.ok(self.trainee, "GET", "/api/notifications")["items"]
        self.assertEqual(
            (
                notification["type"],
                notification["internshipId"],
                notification["offerTitle"],
                notification["hostOrganizationName"],
            ),
            ("INTERNSHIP_INTERRUPTED", str(self.active.id), "Stage", "Acme"),
        )
        for user in (self.promoter_tutor, self.host_tutor, self.admin):
            self.assertEqual(self.ok(user, "GET", "/api/notifications")["items"], [])

    def test_all_or_nothing(self):
        with (
            mock.patch(
                "tirocinio_smart.services.admin.Notification.objects.create",
                side_effect=RuntimeError,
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
        Feedback.objects.create(internship=self.active, author=self.host_tutor, text="Prima")
        self.interrupt()

    def test_the_register_is_read_only(self):
        for user in (self.trainee, self.promoter_tutor, self.host_tutor):
            found = self.ok(user, "GET", self.register)
            self.assertEqual(
                (len(found["entries"]), found["approvedMinutes"], found["finalApproval"]),
                (2, 120, None),
            )
        self.refused(self.admin, "GET", self.register, 403, "FORBIDDEN")
        entry = f"{self.register}/entries/{self.entry.id}"
        for user, method, path, body in (
            (self.trainee, "POST", self.register + "/entries", entry_body("15:00", "16:00")),
            (self.promoter_tutor, "PUT", entry, entry_body()),
            (self.trainee, "DELETE", entry, None),
            (
                self.host_tutor,
                "POST",
                self.register + "/approvals",
                {"entries": [{"id": str(self.entry.id), "version": 1}]},
            ),
            (self.host_tutor, "POST", entry + "/reject", {"version": 1, "reason": "no"}),
            (
                self.promoter_tutor,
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
        self.refused(self.host_tutor, "POST", path, 409, "INTERNSHIP_NOT_ACTIVE", {"text": "Dopo"})
        for user in (self.host_tutor, self.promoter_tutor):
            self.assertEqual([f["text"] for f in self.ok(user, "GET", path)], ["Prima"])

    def test_a_new_request_starts_from_zero(self):
        body = {"offerId": str(self.offer.id)}
        made = self.ok(self.trainee, "POST", "/api/internships", body, 201)
        self.assertEqual(
            (made["status"], made["loggedMinutes"], made["approvedMinutes"]),
            ("PENDING_HOST", 0, 0),
        )
        self.assertEqual((made["interruptedAt"], made["interruptionReason"]), (None, None))
        new = f"/api/internships/{made['id']}"
        self.ok(self.host_tutor, "POST", new + "/approve")
        self.ok(self.promoter_tutor, "POST", new + "/approve")
        found = self.ok(self.trainee, "GET", new + "/register")
        self.assertEqual(
            (found["entries"], found["loggedMinutes"], found["approvedMinutes"]), ([], 0, 0)
        )
        self.refused(
            self.promoter_tutor,
            "POST",
            new + "/register/final-approval",
            409,
            "REGISTER_NOT_APPROVABLE",
            {"approvedMinutes": 120},
        )

    def test_the_promoter_tutor_can_be_changed(self):
        body = {
            "promoterTutorId": str(self.other_promoter_tutor.id),
            "hardSkills": [],
            "softSkills": [],
        }
        self.ok(self.trainee, "PUT", "/api/me/trainee-profile", body)
        self.assertEqual(
            self.ok(self.other_promoter_tutor, "GET", self.base)["status"], "INTERRUPTED"
        )
        self.refused(self.promoter_tutor, "GET", self.base, 404, "NOT_FOUND")

    def test_the_trainee_can_then_be_erased(self):
        path = f"/api/users/{self.trainee.id}/erase"
        with self.assertLogs("tirocinio_smart.services.admin", "WARNING"):
            self.ok(self.admin, "POST", path, {"confirmEmail": self.trainee.email}, 204)
        for model in (Internship, RegisterEntry, Feedback, Notification):
            self.assertFalse(model.objects.exists(), model.__name__)
        self.assertFalse(User.objects.filter(pk=self.trainee.pk).exists())

    def test_the_promoter_tutor_can_be_deactivated_and_history_stays(self):
        body = {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)}
        self.ok(self.admin, "POST", f"/api/users/{self.promoter_tutor.id}/deactivate", body)
        self.active.refresh_from_db()
        self.assertEqual(self.active.promoter_tutor_id, self.promoter_tutor.pk)
        self.ok(self.other_promoter_tutor, "GET", self.register)

    def test_closing_the_offer_does_not_remove_it(self):
        self.ok(self.admin, "PUT", f"/api/offers/{self.offer.id}", offer_body(status="CLOSED"))
        self.assertEqual(Internship.objects.get().status, "INTERRUPTED")
        self.assertEqual(Notification.objects.count(), 1)
