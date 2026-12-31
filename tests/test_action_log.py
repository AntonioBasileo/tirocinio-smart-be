"""The line of the server log that says which administrator did what (decision of the user)."""

import io
import logging
import re
import sys
from unittest import mock

from django.test import SimpleTestCase

from tests.test_config import load_settings
from tests.world import WorldTestCase, make_entry, offer_body
from tirocinio.models import (
    Company,
    InternshipHoursSettings,
    Role,
    User,
)
from tirocinio.services import admin as admin_services
from tirocinio.services.common import catalog as catalog_services

LOGGER = "tirocinio.services.admin.actions"
UUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
LINE = re.compile(
    rf"Administrator action: admin={UUID} action=[a-z_]+( (user|company|offer|previous|replacement)"
    rf"={UUID})*"
)
NEW = {"firstName": "Zelinda", "lastName": "Quarantotto"}


class ActionLogTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.bearer(self.admin)

    def act(self, method, path, body=None, status=200):
        """The action, its answer and its only line as a dictionary."""
        with self.assertLogs("tirocinio", "DEBUG") as logs:
            made = self.ok(self.admin, method, path, body, status)
        lines = [record for record in logs.records if record.name == LOGGER]
        self.assertEqual(len(lines), 1, logs.output)
        message = lines[0].getMessage()
        self.assertEqual(lines[0].levelname, "WARNING")
        self.assertRegex(message, f"^{LINE.pattern}$")
        found = dict(part.split("=") for part in message.split()[2:])
        self.assertEqual(found.pop("admin"), str(self.admin.pk))
        return made, found

    def assert_line(self, method, path, action, body=None, status=200, **ids):
        made, found = self.act(method, path, body, status)
        expected = {"action": action} | {name: str(value) for name, value in ids.items()}
        self.assertEqual(found, expected)
        return made

    def assert_silent(self, user, method, path, body=None, status=200):
        with self.assertNoLogs(LOGGER, "DEBUG"):
            self.ok(user, method, path, body, status)


class LineTests(ActionLogTestCase):
    def test_accounts_of_staff(self):
        for role in ("PROFESSOR", "ADMIN"):
            with self.subTest(role=role):
                body = NEW | {"email": f"z.{role.lower()}@unisa.it", "role": role}
                made, found = self.act("POST", "/api/users", body, 201)
                self.assertEqual(
                    found, {"action": f"create_{role.lower()}", "user": made["user"]["id"]}
                )

    def test_a_company_and_its_delegates(self):
        delegate = NEW | {"email": "z@nuova.test"}
        body = {"name": "Nuova", "vatNumber": "IT9", "delegate": delegate}
        made, found = self.act("POST", "/api/companies", body, 201)
        company = made["company"]
        self.assertEqual(
            found,
            {
                "action": "create_company",
                "company": company["id"],
                "user": company["delegate"]["id"],
            },
        )
        first = company["delegate"]["id"]
        path = f"/api/companies/{company['id']}/delegate"
        made, found = self.act("PUT", path, NEW | {"email": "z2@nuova.test"})
        self.assertEqual(
            found,
            {
                "action": "replace_delegate",
                "company": company["id"],
                "previous": first,  # Deleted, as they never signed in.
                "user": made["company"]["delegate"]["id"],
            },
        )

    def test_passwords_deactivations_and_reactivations(self):
        second = User.objects.create_user("admin2@unisa.it", role=Role.ADMIN)
        for user, role in ((self.professor, "professor"), (second, "admin")):
            with self.subTest(role=role):
                base = f"/api/users/{user.id}"
                self.assert_line(
                    "POST", base + "/temporary-password", f"reset_password_{role}", user=user.id
                )
                body, ids = {}, {"user": user.id}
                if user == self.professor:
                    body = {"replacementProfessorId": str(self.other_professor.id)}
                    ids["replacement"] = self.other_professor.id
                self.assert_line("POST", base + "/deactivate", f"deactivate_{role}", body, **ids)
                self.assert_silent(self.admin, "POST", base + "/deactivate", body)
                self.assert_line("POST", base + "/reactivate", f"reactivate_{role}", user=user.id)
        base = f"/api/users/{self.delegate.id}"
        self.assert_line(
            "POST",
            base + "/temporary-password",
            "reset_password_delegate",
            user=self.delegate.id,
        )

    def test_a_professor_without_students_names_no_replacement(self):
        lonely = User.objects.create_user("lonely@unisa.it", role=Role.PROFESSOR)
        body = {"replacementProfessorId": str(self.professor.id)}
        path = f"/api/users/{lonely.id}/deactivate"
        self.assert_line("POST", path, "deactivate_professor", body, user=lonely.id)

    def test_companies_hours_and_offers(self):
        agreement = f"/api/companies/{self.company.id}/agreement"
        for status, action in (("INACTIVE", "end_agreement"), ("ACTIVE", "activate_agreement")):
            self.assert_line("PUT", agreement, action, {"status": status}, company=self.company.id)
            self.assert_silent(self.admin, "PUT", agreement, {"status": status})

        hours = "/api/settings/internship-hours"
        current = self.ok(self.admin, "GET", hours)
        self.assert_silent(self.admin, "PUT", hours, current)  # The defaults, still unsaved.
        changed = current | {"master": current["master"] + 1}
        self.assert_line("PUT", hours, "set_default_hours", changed)
        self.assert_silent(self.admin, "PUT", hours, changed)

        body = offer_body(companyId=str(self.company.id), title="Segreta")
        made, found = self.act("POST", "/api/offers", body, 201)
        ids = {"offer": made["id"], "company": str(self.company.id)}
        self.assertEqual(found, {"action": "create_offer"} | ids)
        path = f"/api/offers/{made['id']}"
        self.assert_silent(self.admin, "PUT", path, body)
        # The same once cleaned.
        self.assert_silent(self.admin, "PUT", path, body | {"hardSkills": [" Java ", "java"]})
        for change in ({"title": "Altra"}, {"status": "CLOSED"}):
            with self.subTest(change=change):
                self.assert_line("PUT", path, "update_offer", body | change, **ids)
                body |= change

    def test_the_offers_of_a_delegate_are_not_logged(self):
        with self.assertNoLogs(LOGGER, "DEBUG"):
            made = self.ok(self.delegate, "POST", "/api/offers", offer_body(), 201)
            path = f"/api/offers/{made['id']}"
            self.ok(self.delegate, "PUT", path, offer_body(status="CLOSED"))


class StudentLineTests(ActionLogTestCase):
    """Nothing that leads back to the student: a log cannot be cleaned."""

    def test_every_action_about_a_student(self):
        body = NEW | {
            "email": "zelinda@studenti.unisa.it",
            "role": "STUDENT",
            "studentNumber": "0777123456",
            "degreeLevel": "BACHELOR",
            "hardSkills": [],
            "softSkills": [],
        }
        with self.assertLogs("tirocinio", "DEBUG") as logs:
            made = self.assert_line_in("POST", "/api/users", "create_student", body, 201)
            student = User.objects.get(pk=made["user"]["id"])
            temporary = made["temporaryPassword"]
            base = f"/api/users/{student.id}"
            number = {"studentNumber": "0777999999"}
            self.assert_line_in("PUT", base + "/student-number", "set_student_number", number)
            made = self.assert_line_in(
                "POST", base + "/temporary-password", "reset_password_student"
            )
            User.objects.filter(pk=student.pk).update(status=User.Status.DISABLED)
            again = self.assert_line_in("POST", base + "/reactivate", "reactivate_student")
            running = self.internship("ACTIVE", student)
            make_entry(running)
            reason = {"reason": "motivo riservatissimo"}
            path = f"/api/internships/{running.id}/interrupt"
            self.assert_line_in("POST", path, "interrupt_internship", reason)
            confirm = {"confirmEmail": student.email}
            self.assert_line_in("POST", base + "/erase", "erase_student", confirm, 204)

        everything = "\n".join(logs.output).lower()
        for trace in (
            "zelinda",
            "quarantotto",
            "0777",
            "riservatissimo",
            str(student.id),
            student.id.hex,
            str(running.id),
            running.id.hex,
            temporary.lower(),
            made["temporaryPassword"].lower(),
            again["temporaryPassword"].lower(),
        ):
            self.assertNotIn(trace, everything)

    def assert_line_in(self, method, path, action, body=None, status=200):
        """Inside a wider capture: the line holds the administrator and the action only."""
        logger = logging.getLogger(LOGGER)
        lines = []
        handler = logging.Handler()
        handler.emit = lambda record: lines.append(record.getMessage())
        logger.addHandler(handler)
        try:
            made = self.ok(self.admin, method, path, body, status)
        finally:
            logger.removeHandler(handler)
        self.assertEqual(
            lines, [f"Administrator action: admin={self.admin.pk} action={action}"], path
        )
        return made

    def test_the_same_number_again_writes_nothing(self):
        path = f"/api/users/{self.student.id}/student-number"
        self.assert_silent(self.admin, "PUT", path, {"studentNumber": "0512100001"})


class NoLineTests(ActionLogTestCase):
    def test_refused_actions(self):
        base = f"/api/users/{self.student.id}"
        for method, path, body, status in (
            ("POST", "/api/users", NEW | {"email": self.admin.email, "role": "ADMIN"}, 409),
            ("POST", f"/api/users/{self.admin.id}/temporary-password", None, 409),
            ("POST", f"/api/users/{self.admin.id}/deactivate", {}, 409),
            ("POST", f"/api/users/{self.professor.id}/deactivate", {}, 409),
            ("POST", f"/api/users/{self.professor.id}/reactivate", None, 409),
            ("POST", base + "/erase", {"confirmEmail": "x@studenti.unisa.it"}, 422),
            ("PUT", base + "/student-number", {"studentNumber": "0512100002"}, 409),
            (
                "POST",
                "/api/companies",
                {"name": "x", "vatNumber": "IT001", "delegate": NEW | {"email": "n@x.test"}},
                409,
            ),
            (
                "PUT",
                f"/api/companies/{self.company.id}/delegate",
                NEW | {"email": self.admin.email},
                409,
            ),
            ("POST", "/api/offers", offer_body(), 422),
            (
                "POST",
                f"/api/internships/{self.internship('PENDING_PROFESSOR').id}/interrupt",
                {"reason": "x"},
                409,
            ),
        ):
            with self.subTest(method=method, path=path):
                self.assert_silent(self.admin, method, path, body, status)

    def test_who_is_not_an_administrator(self):
        path = f"/api/users/{self.student.id}/temporary-password"
        self.assert_silent(self.professor, "POST", path, status=403)

    def test_an_action_undone(self):
        professor = f"/api/users/{self.professor.id}"
        student = f"/api/users/{self.student.id}"
        second = User.objects.create_user("off@unisa.it", role=Role.PROFESSOR, status="DISABLED")
        company = f"/api/companies/{self.company.id}"
        running = self.internship("ACTIVE", self.other_student, self.other_professor)
        staff = NEW | {"email": "n@unisa.it", "role": "PROFESSOR"}
        firm = {"name": "x", "vatNumber": "IT9", "delegate": NEW | {"email": "n@x.test"}}
        offer = f"/api/offers/{self.offer.id}"
        after_record = (admin_services, "managed_users")
        for method, path, body, (target, name) in (
            ("POST", "/api/users", staff, after_record),
            ("POST", professor + "/temporary-password", None, after_record),
            (
                "POST",
                professor + "/deactivate",
                {"replacementProfessorId": str(self.other_professor.id)},
                after_record,
            ),
            ("POST", f"/api/users/{second.id}/reactivate", None, after_record),
            ("PUT", student + "/student-number", {"studentNumber": "9"}, after_record),
            (
                "POST",
                student + "/erase",
                {"confirmEmail": self.student.email},
                (User, "delete"),
            ),
            ("POST", "/api/companies", firm, (Company.objects, "create")),
            (
                "PUT",
                company + "/delegate",
                NEW | {"email": "n2@x.test"},
                (admin_services, "companies"),
            ),
            (
                "PUT",
                company + "/agreement",
                {"status": "INACTIVE"},
                (catalog_services, "remove_pending"),
            ),
            (
                "PUT",
                "/api/settings/internship-hours",
                {"bachelor": 7, "master": 9},
                (InternshipHoursSettings.objects, "update_or_create"),
            ),
            (
                "PUT",
                offer,
                offer_body(status="CLOSED"),
                (catalog_services, "remove_pending"),
            ),
            (
                "POST",
                f"/api/internships/{running.id}/interrupt",
                {"reason": "x"},
                (admin_services.internships, "internship"),
            ),
        ):
            with (
                self.subTest(method=method, path=path),
                mock.patch.object(target, name, side_effect=RuntimeError),
                self.assertLogs("api.main", "ERROR"),
                self.assertNoLogs(LOGGER, "DEBUG"),
            ):
                self.ok(self.admin, method, path, body, 500)


class RaisingLoggerTests(ActionLogTestCase):
    """The action is committed, and its answer may be the only place of a password."""

    def test_the_answer_stays_whole(self):
        off = User.objects.create_user("off@unisa.it", role=Role.PROFESSOR, status="DISABLED")
        staff = NEW | {"email": "n@unisa.it", "role": "PROFESSOR"}
        delegate = NEW | {"email": "n@x.test"}
        given = []
        with (
            mock.patch.object(logging.getLogger(LOGGER), "warning", side_effect=RuntimeError),
            self.assertLogs("django.db.backends.base", "ERROR") as logs,
        ):
            for method, path, body, status in (
                ("POST", "/api/users", staff, 201),
                ("POST", f"/api/users/{self.student.id}/temporary-password", None, 200),
                ("POST", f"/api/users/{off.id}/reactivate", None, 200),
                ("PUT", f"/api/companies/{self.company.id}/delegate", delegate, 200),
            ):
                with self.subTest(path=path):
                    made = self.ok(self.admin, method, path, body, status)
                    given.append(made["temporaryPassword"])
        self.assertEqual(len(logs.records), 4)
        emails = ("n@unisa.it", self.student.email, off.email, "n@x.test")
        for email, temporary in zip(emails, given, strict=True):
            user = User.objects.get(email=email)
            self.assertTrue(user.must_change_password)
            self.assertTrue(user.check_password(temporary))
            self.assertNotIn(temporary, "".join(logs.output))


class Broken(io.StringIO):
    def write(self, text):
        raise OSError(28, "No space left on device")


class BrokenLogTests(ActionLogTestCase):
    def test_a_line_that_cannot_be_written_changes_nothing_of_the_answer(self):
        (handler,) = logging.getLogger("tirocinio").handlers
        errors = io.StringIO()
        with (
            mock.patch.object(handler, "stream", Broken()),
            mock.patch.object(sys, "stderr", errors),
        ):
            body = NEW | {"email": "n@unisa.it", "role": "PROFESSOR"}
            made = self.ok(self.admin, "POST", "/api/users", body, 201)
            self.ok(self.admin, "POST", f"/api/users/{self.professor.id}/temporary-password")
        self.assertIn("Logging error", errors.getvalue())  # The write was tried, and failed.
        self.assertTrue(User.objects.filter(pk=made["user"]["id"]).exists())
        self.professor.refresh_from_db()
        self.assertTrue(self.professor.must_change_password)
        for trace in (made["temporaryPassword"], "n@unisa.it", "Zelinda"):
            self.assertNotIn(trace, errors.getvalue())


class ServerConfigurationTests(SimpleTestCase):
    """A child process: the configuration of the logs as the server applies it."""

    def test_written_once_on_the_standard_error_with_debug_off(self):
        code = """
import types, uvicorn
from django.db import transaction
uvicorn.Config("config.asgi:app", log_level="error").load()
from django.conf import settings
from tirocinio.services.common import audit
assert settings.DEBUG is False
with transaction.atomic():
    audit.record(types.SimpleNamespace(pk="probe"), "before_commit")
    print("not committed yet", file=__import__("sys").stderr, flush=True)
"""
        result = load_settings(code, DJANGO_SETTINGS_MODULE="config.test_settings")
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        line = "WARNING " + LOGGER + ": Administrator action: admin=probe action=before_commit"
        self.assertEqual(result.stderr.count(line), 1, result.stderr)
        self.assertRegex(result.stderr, rf"(?m)^\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d,\d{{3}} {line}$")
        self.assertLess(result.stderr.index("not committed yet"), result.stderr.index(line))
        self.assertNotIn("probe", result.stdout)
