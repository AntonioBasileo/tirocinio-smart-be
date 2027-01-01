"""Who is told what by the actions of an administrator, and the section of the notifications."""

import ast
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from tests.support import frozen_at, make_user
from tests.world import (
    WorldTestCase,
    give_temporary_password,
    make_offer,
    make_trainee,
    offer_body,
)
from tirocinio_smart.models import Notification, Role
from tirocinio_smart.services import admin as admin_services

ROOT = Path(__file__).resolve().parent.parent
PATH = "/api/notifications"
HOST_TUTOR = {"email": "nuovo@acme.test", "firstName": "Nina", "lastName": "Nuova"}


class EventTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.second = make_user("admin2@ente.test", Role.ADMIN)
        make_user("admin3@ente.test", Role.ADMIN, status="DISABLED")

    def told(self):
        """(recipient, type, promoter_tutor, host_organization) of every notification."""
        return sorted(
            (n.user.email, n.type, n.promoter_tutor_id, n.host_organization_id)
            for n in Notification.objects.select_related("user")
        )

    def expect(self, *rows):
        expected = sorted(
            (
                user.email,
                kind,
                promoter_tutor and promoter_tutor.pk,
                host_organization and host_organization.pk,
            )
            for user, kind, promoter_tutor, host_organization in rows
        )
        self.assertEqual(self.told(), expected)

    def post(self, user, action, body=None, status=200):
        return self.ok(self.admin, "POST", f"/api/users/{user.id}/{action}", body, status)


class PromoterTutorDeactivationTests(EventTestCase):
    def test_trainees_replacement_administrators_and_the_promoter_tutor(self):
        third = make_trainee("s3@studenti.ente.test", "0512100003", self.promoter_tutor)
        self.internship("PENDING_HOST")  # Of a trainee already among the followed.
        self.internship("COMPLETED", third)
        body = {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)}

        self.post(self.promoter_tutor, "deactivate", body)

        self.expect(
            (self.trainee, "PROMOTER_TUTOR_CHANGED", self.other_promoter_tutor, None),
            (third, "PROMOTER_TUTOR_CHANGED", self.other_promoter_tutor, None),
            (self.other_promoter_tutor, "TRAINEES_ASSIGNED", self.promoter_tutor, None),
            (self.second, "PROMOTER_TUTOR_DEACTIVATED", self.promoter_tutor, None),
            (self.promoter_tutor, "ACCOUNT_DEACTIVATED", None, None),
        )
        self.post(self.promoter_tutor, "deactivate", body)  # Again: nobody is told twice.
        self.assertEqual(Notification.objects.count(), 5)

        (seen,) = self.ok(self.trainee, "GET", PATH)["items"]
        self.assertEqual(
            seen["promoterTutor"],
            {"id": str(self.other_promoter_tutor.id), "firstName": "Mario", "lastName": "Verdi"},
        )
        self.assertEqual(
            (seen["internshipId"], seen["offerTitle"], seen["hostOrganizationName"]),
            (None, None, None),
        )
        (seen,) = self.ok(self.other_promoter_tutor, "GET", PATH)["items"]
        self.assertEqual(seen["promoterTutor"]["lastName"], "Bianchi")
        self.assertNotIn("s3@", str(seen))

    def test_without_trainees_only_administrators_and_the_promoter_tutor(self):
        lonely = make_user("lonely@ente.test", Role.PROMOTER_TUTOR)
        self.post(lonely, "deactivate", {"replacementPromoterTutorId": str(self.promoter_tutor.id)})
        self.expect(
            (self.second, "PROMOTER_TUTOR_DEACTIVATED", lonely, None),
            (lonely, "ACCOUNT_DEACTIVATED", None, None),
        )

    def test_the_promoter_tutor_reads_it_once_reactivated(self):
        lonely = make_user("lonely@ente.test", Role.PROMOTER_TUTOR)
        self.post(lonely, "deactivate", {})
        self.post(lonely, "reactivate")
        types = Notification.objects.filter(user=lonely).values_list("type", flat=True)
        self.assertEqual(sorted(types), ["ACCOUNT_DEACTIVATED", "PASSWORD_RESET_BY_ADMIN"])

    def test_an_administrator_with_nobody_else_to_tell(self):
        self.post(self.second, "deactivate", {})
        self.assertEqual(self.told(), [])


class AdministratorNotificationTests(EventTestCase):
    """What happens to an administrator is told to the other active ones, never to who acted."""

    def setUp(self):
        super().setUp()
        self.third = make_user("admin4@ente.test", Role.ADMIN, first_name="Carla")

    def among_administrators(self):
        return sorted(
            (n.user.email, n.type, n.administrator_id, n.actor_id)
            for n in Notification.objects.filter(type__startswith="ADMIN_").select_related("user")
        )

    def row(self, recipient, kind):
        return (recipient.email, kind, self.second.pk, self.admin.pk)

    def test_a_deactivation(self):
        self.post(self.second, "deactivate", {})
        self.post(self.second, "deactivate", {})  # Again: nobody is told twice.
        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(self.among_administrators(), [self.row(self.third, "ADMIN_DEACTIVATED")])

        (seen,) = self.ok(self.third, "GET", PATH)["items"]
        self.assertEqual(
            seen["administrator"],
            {"id": str(self.second.id), "firstName": "Mario", "lastName": "Rossi"},
        )
        self.assertEqual(
            seen["actor"], {"id": str(self.admin.id), "firstName": "Mario", "lastName": "Rossi"}
        )
        for name in ("promoterTutor", "hostOrganizationName", "internshipId", "offerTitle"):
            self.assertIsNone(seen[name], name)

    def test_a_new_password_and_a_reactivation(self):
        self.post(self.second, "temporary-password")
        expected = [self.row(self.third, "ADMIN_PASSWORD_RESET")]
        self.assertEqual(self.among_administrators(), expected)
        (own,) = Notification.objects.filter(user=self.second)
        self.assertEqual(
            (own.type, own.administrator_id, own.actor_id), ("PASSWORD_RESET_BY_ADMIN", None, None)
        )

        self.post(self.second, "deactivate", {})
        Notification.objects.all().delete()
        self.post(self.second, "reactivate")
        self.assertEqual(self.among_administrators(), expected)
        self.assertEqual(Notification.objects.count(), 2)

    def test_two_events_are_two_notifications(self):
        self.post(self.second, "temporary-password")
        self.post(self.second, "temporary-password")
        self.assertEqual(
            self.among_administrators(), [self.row(self.third, "ADMIN_PASSWORD_RESET")] * 2
        )

    def test_only_two_administrators(self):
        self.third.delete()
        self.post(self.second, "temporary-password")
        self.post(self.second, "deactivate", {})
        self.post(self.second, "reactivate")
        self.assertEqual(self.among_administrators(), [])

    def test_only_about_administrators_and_only_to_them(self):
        self.post(self.promoter_tutor, "temporary-password")
        self.post(self.trainee, "temporary-password")
        self.post(self.host_tutor, "temporary-password")
        self.assertEqual(self.among_administrators(), [])

        self.post(self.second, "temporary-password")
        for user in (self.other_promoter_tutor, self.other_trainee, self.other_host_tutor):
            self.assertEqual(self.ok(user, "GET", PATH)["total"], 0)
        (seen,) = self.ok(self.third, "GET", PATH)["items"]
        self.refused(
            self.other_promoter_tutor, "POST", f"{PATH}/{seen['id']}/read", 404, "NOT_FOUND"
        )

    def test_undone_with_the_action(self):
        self.bearer(self.admin)
        base = f"/api/users/{self.second.id}"
        off = make_user("admin5@ente.test", Role.ADMIN, status="DISABLED")
        actions = (
            (f"{base}/deactivate", {}),
            (f"{base}/temporary-password", None),
            (f"/api/users/{off.id}/reactivate", None),
        )
        failures = (
            (Notification.objects, "bulk_create"),
            (admin_services, "managed_users"),  # After the notifications were written.
        )
        for path, body in actions:
            for target, name in failures:
                with self.subTest(path=path, failing=name):
                    with (
                        mock.patch.object(target, name, side_effect=RuntimeError),
                        self.assertLogs("api.main", "ERROR"),
                    ):
                        self.ok(self.admin, "POST", path, body, 500)
                    self.assertEqual(Notification.objects.count(), 0)
                    self.second.refresh_from_db()
                    off.refresh_from_db()
                    self.assertEqual(
                        (self.second.status, self.second.must_change_password, off.status),
                        ("ACTIVE", False, "DISABLED"),
                    )


class PasswordNotificationTests(EventTestCase):
    def test_only_the_user(self):
        self.post(self.trainee, "temporary-password")
        self.expect((self.trainee, "PASSWORD_RESET_BY_ADMIN", None, None))

    def test_creating_an_account_tells_nobody(self):
        body = {
            "email": "new@ente.test",
            "firstName": "A",
            "lastName": "B",
            "role": "PROMOTER_TUTOR",
        }
        self.ok(self.admin, "POST", "/api/users", body, 201)
        host_organization = {"name": "Nuova", "vatNumber": "IT9", "tutor": HOST_TUTOR}
        self.ok(self.admin, "POST", "/api/host-organizations", host_organization, 201)
        self.assertEqual(self.told(), [])


class HostTutorNotificationTests(EventTestCase):
    def setUp(self):
        super().setUp()
        self.colleague = make_user(
            "collega@acme.test",
            Role.HOST_TUTOR,
            host_organization=self.host_organization,
            first_name="Cora",
        )

    def deactivate(self, status=200):
        body = {"replacementHostTutorId": str(self.colleague.id)}
        return self.post(self.host_tutor, "deactivate", body, status)

    def trainee_with(self, number, status, promoter_tutor, offer=None):
        trainee = make_trainee(f"n{number}@studenti.ente.test", f"9{number}", promoter_tutor)
        self.internship(status, trainee, promoter_tutor, offer)
        return trainee

    def test_trainees_with_an_open_internship_their_promoter_tutor_and_administrators(self):
        third = make_user("prof3@ente.test", Role.PROMOTER_TUTOR)
        gone = make_user("prof4@ente.test", Role.PROMOTER_TUTOR, status="DISABLED")
        active = self.trainee_with(1, "ACTIVE", self.promoter_tutor)
        accepted = self.trainee_with(2, "PENDING_PROMOTER", self.promoter_tutor)
        orphan = self.trainee_with(3, "PENDING_HOST", gone)
        # The promoter tutor now, not the one written in the internship.
        moved = make_trainee("m@studenti.ente.test", "99", third)
        self.internship("ACTIVE", moved, self.other_promoter_tutor)
        for number, status in ((4, "COMPLETED"), (5, "INTERRUPTED"), (6, "REJECTED")):
            self.trainee_with(number, status, self.other_promoter_tutor)
        elsewhere = make_offer(self.other_host_organization)
        self.trainee_with(7, "ACTIVE", self.other_promoter_tutor, elsewhere)

        self.deactivate()
        self.deactivate()  # Again: nobody is told twice.

        changed = (active, accepted, orphan, moved, self.promoter_tutor, third)
        organization = self.host_organization
        self.expect(
            *((user, "HOST_TUTOR_CHANGED", None, organization) for user in changed),
            (self.colleague, "OFFERS_ASSIGNED", None, organization),
            (self.second, "HOST_TUTOR_DEACTIVATED", None, organization),
            (self.host_tutor, "ACCOUNT_DEACTIVATED", None, None),
        )
        named = {(n.type, n.host_tutor_id) for n in Notification.objects.exclude(host_tutor=None)}
        self.assertEqual(
            named,
            {
                ("HOST_TUTOR_CHANGED", self.colleague.pk),
                ("HOST_TUTOR_DEACTIVATED", self.host_tutor.pk),
            },
        )
        (seen,) = self.ok(self.promoter_tutor, "GET", PATH)["items"]
        self.assertEqual(
            (seen["hostOrganizationName"], seen["hostTutor"]["firstName"]), ("Acme", "Cora")
        )
        self.assertEqual(
            (seen["promoterTutor"], seen["internshipId"], seen["offerTitle"]), (None, None, None)
        )
        (seen,) = self.ok(self.second, "GET", PATH)["items"]
        self.assertEqual(seen["hostTutor"]["id"], str(self.host_tutor.id))

    def test_without_internships_the_new_tutor_and_the_other_administrators(self):
        self.deactivate()
        self.expect(
            (self.colleague, "OFFERS_ASSIGNED", None, self.host_organization),
            (self.second, "HOST_TUTOR_DEACTIVATED", None, self.host_organization),
            (self.host_tutor, "ACCOUNT_DEACTIVATED", None, None),
        )

    def test_the_offer_given_by_the_administrator_to_a_colleague(self):
        active = self.trainee_with(1, "ACTIVE", self.promoter_tutor)
        path = f"/api/offers/{self.offer.id}"
        body = offer_body(hostTutorId=str(self.colleague.id))
        self.ok(self.admin, "PUT", path, body)
        self.ok(self.admin, "PUT", path, body)  # Again: the tutor is already that one.
        self.expect(
            (active, "HOST_TUTOR_CHANGED", None, self.host_organization),
            (self.promoter_tutor, "HOST_TUTOR_CHANGED", None, self.host_organization),
            (self.colleague, "OFFERS_ASSIGNED", None, self.host_organization),
        )

    def test_the_tutor_of_a_deleted_account_is_null(self):
        active = self.trainee_with(1, "ACTIVE", self.promoter_tutor)
        self.deactivate()
        # The new tutor never entered: deactivating deletes the account.
        give_temporary_password(self.colleague)
        third = make_user(
            "terzo@acme.test", Role.HOST_TUTOR, host_organization=self.host_organization
        )
        self.post(self.colleague, "deactivate", {"replacementHostTutorId": str(third.id)}, 204)
        seen = self.ok(active, "GET", PATH)["items"]
        self.assertEqual(sorted(n["hostTutor"] is None for n in seen), [False, True], seen)
        self.assertEqual({n["hostOrganizationName"] for n in seen}, {"Acme"})
        # A deleted account is not a deactivation: the administrators were told of the first only.
        told = Notification.objects.filter(type="HOST_TUTOR_DEACTIVATED")
        self.assertEqual(told.count(), 1)


class UndoneTogetherTests(EventTestCase):
    def test_no_notification_without_the_action_and_the_other_way_round(self):
        self.internship("ACTIVE")
        colleague = make_user(
            "collega@acme.test", Role.HOST_TUTOR, host_organization=self.host_organization
        )
        self.bearer(self.admin)
        moved = {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)}
        given = {"replacementHostTutorId": str(colleague.id)}
        for method, path, body in (
            ("POST", f"/api/users/{self.promoter_tutor.id}/deactivate", moved),
            ("POST", f"/api/users/{self.trainee.id}/temporary-password", None),
            ("POST", f"/api/users/{self.host_tutor.id}/deactivate", given),
            ("PUT", f"/api/offers/{self.offer.id}", offer_body(hostTutorId=str(colleague.id))),
        ):
            with self.subTest(path=path):
                with (
                    mock.patch.object(
                        Notification.objects, "bulk_create", side_effect=RuntimeError
                    ),
                    self.assertLogs("api.main", "ERROR"),
                ):
                    self.ok(self.admin, method, path, body, 500)
                for row in (self.promoter_tutor, self.host_tutor, self.trainee, self.offer):
                    row.refresh_from_db()
                self.assertEqual(
                    (self.promoter_tutor.status, self.host_tutor.status), ("ACTIVE", "ACTIVE")
                )
                self.assertEqual(self.offer.host_tutor_id, self.host_tutor.pk)
                self.assertFalse(self.trainee.must_change_password)
                self.assertEqual(Notification.objects.count(), 0)


class ErasureNotificationTests(EventTestCase):
    def test_nothing_about_the_trainee_stays_with_the_others(self):
        self.internship("PENDING_HOST")
        colleague = make_user(
            "collega@acme.test", Role.HOST_TUTOR, host_organization=self.host_organization
        )
        self.post(self.host_tutor, "deactivate", {"replacementHostTutorId": str(colleague.id)})
        self.post(
            self.promoter_tutor,
            "deactivate",
            {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)},
        )
        self.post(self.trainee, "temporary-password")
        others = Notification.objects.exclude(user=self.trainee).count()

        body = {"confirmEmail": self.trainee.email}
        self.post(self.trainee, "erase", body, 204)

        self.assertEqual(Notification.objects.count(), others)
        self.assertNotIn(self.trainee.email, str(list(Notification.objects.values())))
        for user in (self.other_promoter_tutor, self.second, colleague):
            found = str(self.ok(user, "GET", PATH))
            self.assertNotIn(self.trainee.email, found)
            self.assertNotIn(str(self.trainee.id), found)


class SectionTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        for hour in range(25):
            with frozen_at(datetime(2026, 1, 1 + hour // 24, hour % 24, tzinfo=UTC)):
                Notification.objects.create(user=self.trainee, type="HOURS_REACHED")
        self.theirs = Notification.objects.create(user=self.other_trainee, type="HOURS_REACHED")

    def page(self, query="", user=None):
        return self.ok(user or self.trainee, "GET", PATH + query)

    def unread(self, user=None):
        return self.ok(user or self.trainee, "GET", PATH + "/unread-count")

    def read(self, notification_id):
        self.ok(self.trainee, "POST", f"{PATH}/{notification_id}/read", status=204)

    def test_pages_from_the_newest_without_overlaps(self):
        first, second = self.page(), self.page("?page=1")
        self.assertEqual(
            (first["total"], first["page"], first["size"], len(first["items"])), (25, 0, 20, 20)
        )
        self.assertEqual(len(second["items"]), 5)
        times = [n["createdAt"] for n in first["items"] + second["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertEqual(len({n["id"] for n in first["items"] + second["items"]}), 25)
        self.assertEqual(self.page("?page=5")["items"], [])
        self.assertEqual(len(self.page("?size=100")["items"]), 25)

    def test_bad_queries(self):
        for query in ("?size=101", "?size=0", "?page=-1", "?read=maybe", "?sort=createdAt"):
            with self.subTest(query=query):
                self.refused(self.trainee, "GET", PATH + query, 422, "VALIDATION_ERROR")

    def test_filter_and_count(self):
        newest = self.page("?size=2")["items"]
        self.read(newest[0]["id"])
        self.assertEqual(self.unread(), {"count": 24})
        read = self.page("?read=true")
        self.assertEqual((read["total"], read["items"][0]["id"]), (1, newest[0]["id"]))
        self.assertIsNotNone(read["items"][0]["readAt"])
        unread = self.page("?read=false")
        self.assertEqual((unread["total"], unread["items"][0]["id"]), (24, newest[1]["id"]))
        self.assertIsNone(unread["items"][0]["readAt"])
        self.assertEqual(self.page()["total"], 25)

    def test_read_all_touches_only_mine_and_keeps_the_dates(self):
        first = self.page("?size=1")["items"][0]["id"]
        with frozen_at(datetime(2026, 2, 1, tzinfo=UTC)):
            self.read(first)
        with frozen_at(datetime(2026, 2, 2, tzinfo=UTC)):
            self.ok(self.trainee, "POST", PATH + "/read-all", status=204)
        self.ok(self.trainee, "POST", PATH + "/read-all", status=204)
        self.assertEqual(self.unread(), {"count": 0})
        self.assertEqual(self.page("?read=false")["total"], 0)
        self.assertEqual(
            Notification.objects.get(pk=first).read_at, datetime(2026, 2, 1, tzinfo=UTC)
        )
        self.theirs.refresh_from_db()
        self.assertIsNone(self.theirs.read_at)
        self.assertEqual(self.unread(self.other_trainee), {"count": 1})

    def test_each_one_has_their_own(self):
        self.assertEqual(
            [n["id"] for n in self.page(user=self.other_trainee)["items"]], [str(self.theirs.id)]
        )
        for user in (self.admin, self.promoter_tutor, self.host_tutor):
            with self.subTest(role=user.role):
                self.assertEqual(self.page(user=user)["total"], 0)
                self.assertEqual(self.unread(user), {"count": 0})
        self.refused(self.trainee, "POST", f"{PATH}/{self.theirs.id}/read", 404, "NOT_FOUND")


class NoEmailTests(SimpleTestCase):
    def test_no_code_can_send_one(self):
        senders = ("django.core.mail", "smtplib", "email.mime", "email.message")
        for folder in ("api", "config", "tirocinio_smart"):
            for path in (ROOT / folder).rglob("*.py"):
                imports = []
                for node in ast.walk(ast.parse(path.read_text())):
                    if isinstance(node, ast.ImportFrom):
                        imports += [f"{node.module}.{a.name}" for a in node.names]
                    elif isinstance(node, ast.Import):
                        imports += [a.name for a in node.names]
                    elif isinstance(node, ast.Attribute) and node.attr == "email_user":
                        imports.append("django.core.mail")
                with self.subTest(path=str(path.relative_to(ROOT))):
                    self.assertEqual([i for i in imports if i.startswith(senders)], [])
