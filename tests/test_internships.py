"""The states of an internship, the removal of waiting requests and the counts."""

from unittest import mock

from tests.world import WorldTestCase, make_offer, make_trainee, offer_body
from tirocinio_smart.models import (
    HostOrganization,
    Internship,
    Notification,
    Offer,
    TraineeProfile,
    User,
)


class StateTests(WorldTestCase):
    def request(self, user=None, offer=None, status=201):
        body = {"offerId": str((offer or self.offer).id)}
        return self.ok(user or self.trainee, "POST", "/api/internships", body, status)

    def act(self, user, internship_id, action, body=None):
        return self.ok(user, "POST", f"/api/internships/{internship_id}/{action}", body)

    def refused_action(self, user, internship_id, action, code, status=409, body=None):
        if action == "reject" and body is None:
            body = {"reason": "no"}
        path = f"/api/internships/{internship_id}/{action}"
        self.refused(user, "POST", path, status, code, body)

    def test_host_tutor_first_then_promoter_tutor(self):
        made = self.request()
        self.assertEqual(
            (made["status"], made["promoterTutor"]["id"], made["requiredHours"]),
            ("PENDING_HOST", str(self.promoter_tutor.id), 4),
        )
        self.assertEqual(made["hostTutor"]["id"], str(self.host_tutor.id))
        self.assertEqual((made["loggedMinutes"], made["approvedMinutes"]), (0, 0))
        self.assertIsNone(made["startedAt"])
        # Both see it, but it is not the turn of the promoter tutor.
        for user in (self.host_tutor, self.promoter_tutor):
            self.assertEqual(self.ok(user, "GET", "/api/internships")["total"], 1)
        self.refused_action(self.promoter_tutor, made["id"], "approve", "INTERNSHIP_STATE_INVALID")
        self.refused_action(self.promoter_tutor, made["id"], "reject", "INTERNSHIP_STATE_INVALID")

        accepted = self.act(self.host_tutor, made["id"], "approve")
        self.assertEqual((accepted["status"], accepted["startedAt"]), ("PENDING_PROMOTER", None))
        # A double approval of the same step.
        self.refused_action(self.host_tutor, made["id"], "approve", "INTERNSHIP_STATE_INVALID")
        self.refused_action(self.host_tutor, made["id"], "reject", "INTERNSHIP_STATE_INVALID")

        active = self.act(self.promoter_tutor, made["id"], "approve")
        self.assertEqual(active["status"], "ACTIVE")
        self.assertIsNotNone(active["startedAt"])
        for user, action in (
            (self.promoter_tutor, "approve"),
            (self.host_tutor, "approve"),
            (self.host_tutor, "reject"),
            (self.trainee, "cancel"),
        ):
            with self.subTest(role=user.role, action=action):
                self.refused_action(user, made["id"], action, "INTERNSHIP_STATE_INVALID")

    def test_rejection_by_each_of_the_two(self):
        made = self.request()
        rejected = self.act(self.host_tutor, made["id"], "reject", {"reason": "Pieni"})
        self.assertEqual(
            (rejected["status"], rejected["rejectedBy"], rejected["rejectionReason"]),
            ("REJECTED", "HOST", "Pieni"),
        )
        self.refused_action(self.host_tutor, made["id"], "approve", "INTERNSHIP_STATE_INVALID")

        second = self.request()
        self.act(self.host_tutor, second["id"], "approve")
        rejected = self.act(self.promoter_tutor, second["id"], "reject", {"reason": "Non adatto"})
        self.assertEqual((rejected["status"], rejected["rejectedBy"]), ("REJECTED", "PROMOTER"))
        self.ok(self.host_tutor, "GET", f"/api/internships/{second['id']}")
        self.request()

    def test_a_reason_is_required(self):
        made = self.request()
        path = f"/api/internships/{made['id']}/reject"
        for body in ({}, {"reason": "   "}, {"reason": "x" * 1001}):
            with self.subTest(body=str(body)[:30]):
                self.refused(
                    self.host_tutor, "POST", path, 422, "VALIDATION_ERROR", body, field="reason"
                )

    def test_cancellation_in_both_waiting_states(self):
        first = self.request()
        self.assertEqual(self.act(self.trainee, first["id"], "cancel")["status"], "CANCELLED")
        # It had reached the host tutor, who still sees it.
        self.ok(self.host_tutor, "GET", f"/api/internships/{first['id']}")
        self.refused_action(self.host_tutor, first["id"], "approve", "INTERNSHIP_STATE_INVALID")
        second = self.request()
        self.act(self.host_tutor, second["id"], "approve")
        self.assertEqual(self.act(self.trainee, second["id"], "cancel")["status"], "CANCELLED")
        self.refused_action(
            self.promoter_tutor, second["id"], "approve", "INTERNSHIP_STATE_INVALID"
        )

    def test_what_stops_a_request(self):
        def refused(code, offer_id=None, user=None):
            body = {"offerId": str(offer_id or self.offer.id)}
            self.refused(user or self.trainee, "POST", "/api/internships", 409, code, body)

        refused("OFFER_NOT_AVAILABLE", make_offer(self.host_organization, status="CLOSED").id)
        refused("OFFER_NOT_AVAILABLE", self.trainee.id)  # Unknown.
        lonely = make_trainee("s3@studenti.ente.test", "0512100003")
        refused("PROMOTER_TUTOR_REQUIRED", user=lonely)
        self.request()
        refused("INTERNSHIP_ALREADY_OPEN")
        self.host_organization.agreement_status = "INACTIVE"
        self.host_organization.save()
        refused("OFFER_NOT_AVAILABLE", user=self.other_trainee)
        self.assertEqual(Internship.objects.count(), 1)

    def test_which_refusal_comes_first(self):
        def refused(code, offer, user=None):
            body = {"offerId": str(offer.id)}
            self.refused(user or self.trainee, "POST", "/api/internships", 409, code, body)

        closed = make_offer(self.host_organization, status="CLOSED")
        lonely = make_trainee("s3@studenti.ente.test", "0512100003")
        refused("PROMOTER_TUTOR_REQUIRED", closed, lonely)
        self.request()
        refused("OFFER_NOT_AVAILABLE", closed)
        User.objects.filter(pk=self.promoter_tutor.pk).update(status="DISABLED")
        refused("PROMOTER_TUTOR_REQUIRED", self.offer)

    def test_no_approval_with_a_closed_offer_or_without_agreement(self):
        waiting = self.internship("PENDING_HOST")
        Offer.objects.filter(pk=self.offer.pk).update(status="CLOSED")
        self.refused_action(self.host_tutor, waiting.id, "approve", "OFFER_NOT_AVAILABLE")

    def test_the_second_step_checks_the_offer_and_the_agreement_again(self):
        waiting = self.internship("PENDING_PROMOTER")
        for model, field, broken, sound in (
            (Offer, "status", "CLOSED", "OPEN"),
            (HostOrganization, "agreement_status", "INACTIVE", "ACTIVE"),
        ):
            with self.subTest(model=model.__name__):
                # Directly: the endpoints would remove the request.
                model.objects.update(**{field: broken})
                self.refused_action(
                    self.promoter_tutor, waiting.id, "approve", "OFFER_NOT_AVAILABLE"
                )
                model.objects.update(**{field: sound})
        self.assertEqual(self.act(self.promoter_tutor, waiting.id, "approve")["status"], "ACTIVE")

    def test_the_promoter_tutor_changed_between_the_request_and_the_activation(self):
        made = self.request()
        path = f"/api/users/{self.promoter_tutor.id}/deactivate"
        body = {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)}
        self.ok(self.admin, "POST", path, body)
        self.act(self.host_tutor, made["id"], "approve")
        active = self.act(self.other_promoter_tutor, made["id"], "approve")
        self.assertEqual(
            (active["status"], active["promoterTutor"]["id"]),
            ("ACTIVE", str(self.other_promoter_tutor.id)),
        )
        stored = Internship.objects.get(pk=made["id"])
        self.assertEqual(stored.promoter_tutor_id, self.other_promoter_tutor.pk)

    def test_the_required_hours_are_those_of_the_request(self):
        made = self.request()
        path = f"/api/offers/{self.offer.id}"
        self.ok(self.admin, "PUT", path, offer_body(requiredHours=999, status="OPEN"))
        found = self.ok(self.trainee, "GET", f"/api/internships/{made['id']}")
        self.assertEqual(found["requiredHours"], 4)


class RemovedRequestTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.third = make_trainee("s3@studenti.ente.test", "0512100003", self.promoter_tutor)
        self.fourth = make_trainee("s4@studenti.ente.test", "0512100004", self.promoter_tutor)
        self.waiting = self.internship("PENDING_HOST")
        self.approved = self.internship(
            "PENDING_PROMOTER",
            self.other_trainee,
            self.other_promoter_tutor,
        )
        self.running = self.internship("ACTIVE", self.third)
        self.refused_before = self.internship("REJECTED", self.fourth, rejected_by="PROMOTER")

    def close(self, status=200):
        return self.ok(
            self.host_tutor,
            "PUT",
            f"/api/offers/{self.offer.id}",
            offer_body(status="CLOSED"),
            status,
        )

    def disable_agreement(self):
        path = f"/api/host-organizations/{self.host_organization.id}/agreement"
        return self.ok(self.admin, "PUT", path, {"status": "INACTIVE"})

    def assert_removed(self):
        kept = set(Internship.objects.values_list("pk", flat=True))
        self.assertEqual(kept, {self.running.pk, self.refused_before.pk})
        for internship, user, trainee in (
            (self.waiting, self.host_tutor, self.trainee),
            (self.approved, self.other_promoter_tutor, self.other_trainee),
        ):
            base = f"/api/internships/{internship.id}"
            self.refused(trainee, "GET", base, 404, "NOT_FOUND")
            self.refused(trainee, "POST", base + "/cancel", 404, "NOT_FOUND")
            self.refused(user, "POST", base + "/approve", 404, "NOT_FOUND")
            self.refused(user, "POST", base + "/reject", 404, "NOT_FOUND", {"reason": "no"})
            self.assertEqual(self.ok(trainee, "GET", "/api/internships")["total"], 0)
            (notification,) = self.ok(trainee, "GET", "/api/notifications")["items"]
            self.assertEqual(
                (
                    notification["type"],
                    notification["internshipId"],
                    notification["offerTitle"],
                    notification["hostOrganizationName"],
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
        other = make_offer(self.other_host_organization)
        self.ok(self.trainee, "POST", "/api/internships", {"offerId": str(other.id)}, 201)
        # No open internship any more: the promoter_tutor can be changed too.
        self.ok(
            self.other_trainee,
            "PUT",
            "/api/me/trainee-profile",
            {"promoterTutorId": str(self.promoter_tutor.id), "hardSkills": [], "softSkills": []},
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
                "tirocinio_smart.services.common.catalog.Notification.objects.bulk_create",
                side_effect=RuntimeError,
            ),
            self.assertLogs("api.main", "ERROR"),
        ):
            path = f"/api/host-organizations/{self.host_organization.id}/agreement"
            self.ok(self.admin, "PUT", path, {"status": "INACTIVE"}, 500)
        self.host_organization.refresh_from_db()
        self.assertEqual(self.host_organization.agreement_status, "ACTIVE")
        self.assertEqual(Internship.objects.count(), 4)
        self.assertFalse(Notification.objects.exists())

    def test_ending_an_agreement(self):
        elsewhere = make_offer(self.other_host_organization)
        trainee = make_trainee("s5@studenti.ente.test", "0512100005", self.promoter_tutor)
        untouched = self.internship("PENDING_HOST", trainee, offer=elsewhere)
        self.disable_agreement()
        self.assertTrue(Internship.objects.filter(pk=untouched.pk).exists())
        untouched.delete()
        self.assert_removed()
        self.disable_agreement()
        self.assertEqual(Notification.objects.count(), 2)
        self.assert_can_ask_again()
        # Enabling it again does not bring anything back.
        path = f"/api/host-organizations/{self.host_organization.id}/agreement"
        self.ok(self.admin, "PUT", path, {"status": "ACTIVE"})
        self.assertEqual(Internship.objects.filter(trainee=self.other_trainee).count(), 0)

    def test_all_or_nothing(self):
        for action in (lambda: self.close(500), None):
            if action is None:
                break
            with (
                mock.patch(
                    "tirocinio_smart.services.common.catalog.Notification.objects.bulk_create",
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
        host_organization = f"/api/host-organizations/{self.host_organization.id}/pending-requests"
        self.assertEqual(self.ok(self.admin, "GET", offer), {"count": 2})
        self.assertEqual(self.ok(self.admin, "GET", host_organization), {"count": 2})
        # Both waiting steps have reached the host tutor of the offer.
        self.assertEqual(self.ok(self.host_tutor, "GET", offer), {"count": 2})
        self.assertEqual(Internship.objects.count(), 4)
        other = f"/api/host-organizations/{self.other_host_organization.id}/pending-requests"
        self.assertEqual(self.ok(self.admin, "GET", other), {"count": 0})

    def test_trainees_keep_their_profile_promoter_tutor(self):
        self.close()
        promoter_tutor = TraineeProfile.objects.get(user=self.trainee).promoter_tutor_id
        self.assertEqual(promoter_tutor, self.promoter_tutor.pk)
