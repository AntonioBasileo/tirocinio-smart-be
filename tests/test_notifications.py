"""Who is told what by the actions of an administrator, and the section of the notifications."""

import ast
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from tests.support import frozen_at, make_user
from tests.world import WorldTestCase, make_offer, make_student
from tirocinio.models import Notification, Role
from tirocinio.services import admin as admin_services

ROOT = Path(__file__).resolve().parent.parent
PATH = "/api/notifications"
DELEGATE = {"email": "nuovo@acme.test", "firstName": "Nina", "lastName": "Nuova"}


class EventTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.second = make_user("admin2@unisa.it", Role.ADMIN)
        make_user("admin3@unisa.it", Role.ADMIN, status="DISABLED")

    def told(self):
        """(recipient, type, professor, company) of every notification."""
        return sorted(
            (n.user.email, n.type, n.professor_id, n.company_id)
            for n in Notification.objects.select_related("user")
        )

    def expect(self, *rows):
        expected = sorted(
            (user.email, kind, professor and professor.pk, company and company.pk)
            for user, kind, professor, company in rows
        )
        self.assertEqual(self.told(), expected)

    def post(self, user, action, body=None, status=200):
        return self.ok(self.admin, "POST", f"/api/users/{user.id}/{action}", body, status)


class ProfessorDeactivationTests(EventTestCase):
    def test_students_replacement_administrators_and_the_professor(self):
        third = make_student("s3@studenti.unisa.it", "0512100003", self.professor)
        self.internship("PENDING_PROFESSOR")  # Of a student already among the followed.
        self.internship("COMPLETED", third)
        body = {"replacementProfessorId": str(self.other_professor.id)}

        self.post(self.professor, "deactivate", body)

        self.expect(
            (self.student, "PROFESSOR_CHANGED", self.other_professor, None),
            (third, "PROFESSOR_CHANGED", self.other_professor, None),
            (self.other_professor, "STUDENTS_ASSIGNED", self.professor, None),
            (self.second, "PROFESSOR_DEACTIVATED", self.professor, None),
            (self.professor, "ACCOUNT_DEACTIVATED", None, None),
        )
        self.post(self.professor, "deactivate", body)  # Again: nobody is told twice.
        self.assertEqual(Notification.objects.count(), 5)

        (seen,) = self.ok(self.student, "GET", PATH)["items"]
        self.assertEqual(
            seen["professor"],
            {"id": str(self.other_professor.id), "firstName": "Mario", "lastName": "Verdi"},
        )
        self.assertEqual(
            (seen["internshipId"], seen["offerTitle"], seen["companyName"]), (None, None, None)
        )
        (seen,) = self.ok(self.other_professor, "GET", PATH)["items"]
        self.assertEqual(seen["professor"]["lastName"], "Bianchi")
        self.assertNotIn("s3@", str(seen))

    def test_without_students_only_administrators_and_the_professor(self):
        lonely = make_user("lonely@unisa.it", Role.PROFESSOR)
        self.post(lonely, "deactivate", {"replacementProfessorId": str(self.professor.id)})
        self.expect(
            (self.second, "PROFESSOR_DEACTIVATED", lonely, None),
            (lonely, "ACCOUNT_DEACTIVATED", None, None),
        )

    def test_the_professor_reads_it_once_reactivated(self):
        lonely = make_user("lonely@unisa.it", Role.PROFESSOR)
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
        self.third = make_user("admin4@unisa.it", Role.ADMIN, first_name="Carla")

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
        for name in ("professor", "companyName", "internshipId", "offerTitle"):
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
        self.post(self.professor, "temporary-password")
        self.post(self.student, "temporary-password")
        self.post(self.delegate, "temporary-password")
        self.assertEqual(self.among_administrators(), [])

        self.post(self.second, "temporary-password")
        for user in (self.other_professor, self.other_student, self.other_delegate):
            self.assertEqual(self.ok(user, "GET", PATH)["total"], 0)
        (seen,) = self.ok(self.third, "GET", PATH)["items"]
        self.refused(self.other_professor, "POST", f"{PATH}/{seen['id']}/read", 404, "NOT_FOUND")

    def test_undone_with_the_action(self):
        self.bearer(self.admin)
        base = f"/api/users/{self.second.id}"
        off = make_user("admin5@unisa.it", Role.ADMIN, status="DISABLED")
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
        self.post(self.student, "temporary-password")
        self.expect((self.student, "PASSWORD_RESET_BY_ADMIN", None, None))

    def test_creating_an_account_tells_nobody(self):
        body = {"email": "new@unisa.it", "firstName": "A", "lastName": "B", "role": "PROFESSOR"}
        self.ok(self.admin, "POST", "/api/users", body, 201)
        company = {"name": "Nuova", "vatNumber": "IT9", "delegate": DELEGATE}
        self.ok(self.admin, "POST", "/api/companies", company, 201)
        self.assertEqual(self.told(), [])


class DelegateNotificationTests(EventTestCase):
    def replace(self, status=200):
        path = f"/api/companies/{self.company.id}/delegate"
        return self.ok(self.admin, "PUT", path, DELEGATE, status)

    def student_with(self, number, status, professor, offer=None):
        student = make_student(f"n{number}@studenti.unisa.it", f"9{number}", professor)
        self.internship(status, student, professor, offer)
        return student

    def test_students_with_an_open_internship_their_professor_and_administrators(self):
        third = make_user("prof3@unisa.it", Role.PROFESSOR)
        gone = make_user("prof4@unisa.it", Role.PROFESSOR, status="DISABLED")
        active = self.student_with(1, "ACTIVE", self.professor)
        by_company = self.student_with(2, "PENDING_COMPANY", self.professor)
        by_professor = self.student_with(3, "PENDING_PROFESSOR", gone)
        # The professor now, not the one written in the internship.
        moved = make_student("m@studenti.unisa.it", "99", third)
        self.internship("ACTIVE", moved, self.other_professor)
        for number, status in ((4, "COMPLETED"), (5, "INTERRUPTED"), (6, "REJECTED")):
            self.student_with(number, status, self.other_professor)
        elsewhere = make_offer(self.other_company)
        self.student_with(7, "ACTIVE", self.other_professor, elsewhere)

        self.replace()

        expected = (active, by_company, by_professor, moved, self.professor, third, self.second)
        self.expect(*((u, "DELEGATE_REPLACED", None, self.company) for u in expected))
        (seen,) = self.ok(self.professor, "GET", PATH)["items"]
        self.assertEqual(seen["companyName"], "Acme")
        self.assertEqual(
            (seen["professor"], seen["internshipId"], seen["offerTitle"]), (None, None, None)
        )

    def test_without_internships_only_the_other_administrators(self):
        self.replace()
        self.expect((self.second, "DELEGATE_REPLACED", None, self.company))


class UndoneTogetherTests(EventTestCase):
    def test_no_notification_without_the_action_and_the_other_way_round(self):
        self.internship("ACTIVE")
        self.bearer(self.admin)
        moved = {"replacementProfessorId": str(self.other_professor.id)}
        for method, path, body in (
            ("POST", f"/api/users/{self.professor.id}/deactivate", moved),
            ("POST", f"/api/users/{self.student.id}/temporary-password", None),
            ("PUT", f"/api/companies/{self.company.id}/delegate", DELEGATE),
        ):
            with self.subTest(path=path):
                with (
                    mock.patch.object(
                        Notification.objects, "bulk_create", side_effect=RuntimeError
                    ),
                    self.assertLogs("api.main", "ERROR"),
                ):
                    self.ok(self.admin, method, path, body, 500)
                self.professor.refresh_from_db()
                self.company.refresh_from_db()
                self.student.refresh_from_db()
                self.assertEqual(self.professor.status, "ACTIVE")
                self.assertEqual(self.company.delegate_id, self.delegate.pk)
                self.assertFalse(self.student.must_change_password)
                self.assertEqual(Notification.objects.count(), 0)


class ErasureNotificationTests(EventTestCase):
    def test_nothing_about_the_student_stays_with_the_others(self):
        self.internship("PENDING_PROFESSOR")
        path = f"/api/companies/{self.company.id}/delegate"
        self.ok(self.admin, "PUT", path, DELEGATE)
        self.post(
            self.professor, "deactivate", {"replacementProfessorId": str(self.other_professor.id)}
        )
        self.post(self.student, "temporary-password")
        others = Notification.objects.exclude(user=self.student).count()

        body = {"confirmEmail": self.student.email}
        self.post(self.student, "erase", body, 204)

        self.assertEqual(Notification.objects.count(), others)
        self.assertNotIn(self.student.email, str(list(Notification.objects.values())))
        for user in (self.other_professor, self.second):
            found = str(self.ok(user, "GET", PATH))
            self.assertNotIn(self.student.email, found)
            self.assertNotIn(str(self.student.id), found)


class SectionTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        for hour in range(25):
            with frozen_at(datetime(2026, 1, 1 + hour // 24, hour % 24, tzinfo=UTC)):
                Notification.objects.create(user=self.student, type="HOURS_REACHED")
        self.theirs = Notification.objects.create(user=self.other_student, type="HOURS_REACHED")

    def page(self, query="", user=None):
        return self.ok(user or self.student, "GET", PATH + query)

    def unread(self, user=None):
        return self.ok(user or self.student, "GET", PATH + "/unread-count")

    def read(self, notification_id):
        self.ok(self.student, "POST", f"{PATH}/{notification_id}/read", status=204)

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
                self.refused(self.student, "GET", PATH + query, 422, "VALIDATION_ERROR")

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
            self.ok(self.student, "POST", PATH + "/read-all", status=204)
        self.ok(self.student, "POST", PATH + "/read-all", status=204)
        self.assertEqual(self.unread(), {"count": 0})
        self.assertEqual(self.page("?read=false")["total"], 0)
        self.assertEqual(
            Notification.objects.get(pk=first).read_at, datetime(2026, 2, 1, tzinfo=UTC)
        )
        self.theirs.refresh_from_db()
        self.assertIsNone(self.theirs.read_at)
        self.assertEqual(self.unread(self.other_student), {"count": 1})

    def test_each_one_has_their_own(self):
        self.assertEqual(
            [n["id"] for n in self.page(user=self.other_student)["items"]], [str(self.theirs.id)]
        )
        for user in (self.admin, self.professor, self.delegate):
            with self.subTest(role=user.role):
                self.assertEqual(self.page(user=user)["total"], 0)
                self.assertEqual(self.unread(user), {"count": 0})
        self.refused(self.student, "POST", f"{PATH}/{self.theirs.id}/read", 404, "NOT_FOUND")


class NoEmailTests(SimpleTestCase):
    def test_no_code_can_send_one(self):
        senders = ("django.core.mail", "smtplib", "email.mime", "email.message")
        for folder in ("api", "config", "tirocinio"):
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
