"""The line of the server log that says which administrator did what (decision of the user)."""

import io
import logging
import re
import sys
from unittest import TestCase, mock

from tests.orm import bare_user, failing_delete, failing_insert, failing_write, reload, rows
from tests.test_config import load_settings
from tests.world import WorldTestCase, app_settings_body, make_entry, offer_body
from tirocinio_smart import clock
from tirocinio_smart.models import (
    AppSettings,
    HostOrganization,
    InternshipHoursSettings,
    Role,
    User,
)
from tirocinio_smart.services import admin as admin_services
from tirocinio_smart.services.common import catalog as catalog_services

LOGGER = "tirocinio_smart.services.admin.actions"
UUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
LINE = re.compile(
    rf"Administrator action: admin={UUID} action=[a-z_]+"
    rf"( (user|host_organization|host_tutor|offer|replacement)={UUID}"
    r"| (feedback|proposals|recommendations|trainee_code_required|register_[a-z_]+)"
    r"=(True|False|None|[0-9]+))*"
)
NEW = {"firstName": "Zelinda", "lastName": "Quarantotto"}


class ActionLogTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.bearer(self.admin)

    def act(self, method, path, body=None, status=200):
        """The action, its answer and its only line as a dictionary."""
        with self.assertLogs("tirocinio_smart", "DEBUG") as logs:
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
        for role in ("PROMOTER_TUTOR", "ADMIN"):
            with self.subTest(role=role):
                body = NEW | {"email": f"z.{role.lower()}@ente.test", "role": role}
                made, found = self.act("POST", "/api/users", body, 201)
                self.assertEqual(
                    found, {"action": f"create_{role.lower()}", "user": made["user"]["id"]}
                )

    def test_a_host_organization_and_its_host_tutors(self):
        body = {"name": "Nuova", "vatNumber": "IT9", "tutor": NEW | {"email": "z@nuova.test"}}
        made, found = self.act("POST", "/api/host-organizations", body, 201)
        organization = made["hostOrganization"]["id"]
        first = rows(User).get(email="z@nuova.test")
        self.assertEqual(
            found,
            {
                "action": "create_host_organization",
                "host_organization": organization,
                "user": str(first.id),
            },
        )
        tutors = f"/api/host-organizations/{organization}/tutors"
        made, found = self.act("POST", tutors, NEW | {"email": "z2@nuova.test"}, 201)
        second = made["user"]["id"]
        self.assertEqual(
            found,
            {"action": "create_host_tutor", "host_organization": organization, "user": second},
        )
        body = offer_body(hostTutorId=str(first.id))
        made, found = self.act("POST", "/api/offers", body, 201)
        # Who never signed in is deleted, and the offers pass to the colleague.
        self.assert_line(
            "POST",
            f"/api/users/{first.id}/deactivate",
            "delete_host_tutor",
            {"replacementHostTutorId": second},
            status=204,
            user=first.id,
            replacement=second,
        )
        rows(User).filter(pk=self.other_host_tutor.pk).update(last_login=clock.now())
        self.assert_line(
            "POST",
            f"/api/users/{self.other_host_tutor.id}/deactivate",
            "deactivate_host_tutor",
            {},
            user=self.other_host_tutor.id,
        )
        self.assert_line(
            "POST",
            f"/api/users/{self.other_host_tutor.id}/reactivate",
            "reactivate_host_tutor",
            user=self.other_host_tutor.id,
        )

    def test_the_rules_and_the_features(self):
        path = "/api/settings/app"
        current = self.ok(self.admin, "GET", path)
        self.assert_silent(self.admin, "PUT", path, current)
        changed = {
            "version": current["version"],
            "features": current["features"] | {"feedback": False},
            "rules": current["rules"] | {"registerMaxHoursPerDay": 8},
        }
        _made, found = self.act("PUT", path, changed)
        self.assertEqual(
            found,
            {"action": "set_app_settings", "feedback": "False", "register_max_hours_per_day": "8"},
        )

    def test_passwords_deactivations_and_reactivations(self):
        second = bare_user("admin2@ente.test", role=Role.ADMIN)
        for user, role in ((self.promoter_tutor, "promoter_tutor"), (second, "admin")):
            with self.subTest(role=role):
                base = f"/api/users/{user.id}"
                self.assert_line(
                    "POST", base + "/temporary-password", f"reset_password_{role}", user=user.id
                )
                body, ids = {}, {"user": user.id}
                if user == self.promoter_tutor:
                    body = {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)}
                    ids["replacement"] = self.other_promoter_tutor.id
                self.assert_line("POST", base + "/deactivate", f"deactivate_{role}", body, **ids)
                self.assert_silent(self.admin, "POST", base + "/deactivate", body)
                self.assert_line("POST", base + "/reactivate", f"reactivate_{role}", user=user.id)
        base = f"/api/users/{self.host_tutor.id}"
        self.assert_line(
            "POST",
            base + "/temporary-password",
            "reset_password_host_tutor",
            user=self.host_tutor.id,
        )

    def test_a_promoter_tutor_without_trainees_names_no_replacement(self):
        lonely = bare_user("lonely@ente.test", role=Role.PROMOTER_TUTOR)
        body = {"replacementPromoterTutorId": str(self.promoter_tutor.id)}
        path = f"/api/users/{lonely.id}/deactivate"
        self.assert_line("POST", path, "deactivate_promoter_tutor", body, user=lonely.id)

    def test_host_organizations_hours_and_offers(self):
        agreement = f"/api/host-organizations/{self.host_organization.id}/agreement"
        for status, action in (("INACTIVE", "end_agreement"), ("ACTIVE", "activate_agreement")):
            self.assert_line(
                "PUT",
                agreement,
                action,
                {"status": status},
                host_organization=self.host_organization.id,
            )
            self.assert_silent(self.admin, "PUT", agreement, {"status": status})

        hours = "/api/settings/internship-hours"
        current = self.ok(self.admin, "GET", hours)
        self.assert_silent(self.admin, "PUT", hours, current)  # The defaults, still unsaved.
        changed = {"hours": current["hours"] + 1}
        self.assert_line("PUT", hours, "set_default_hours", changed)
        self.assert_silent(self.admin, "PUT", hours, changed)

        body = offer_body(hostTutorId=str(self.host_tutor.id), title="Segreta")
        made, found = self.act("POST", "/api/offers", body, 201)
        ids = {"offer": made["id"], "host_organization": str(self.host_organization.id)}
        tutor = {"host_tutor": str(self.host_tutor.id)}
        self.assertEqual(found, {"action": "create_offer"} | ids | tutor)
        path = f"/api/offers/{made['id']}"
        self.assert_silent(self.admin, "PUT", path, body)
        # The same once cleaned.
        self.assert_silent(self.admin, "PUT", path, body | {"hardSkills": [" Java ", "java"]})
        for change in ({"title": "Altra"}, {"status": "CLOSED"}):
            with self.subTest(change=change):
                self.assert_line("PUT", path, "update_offer", body | change, **ids)
                body |= change

    def test_the_offers_of_a_host_tutor_are_not_logged(self):
        with self.assertNoLogs(LOGGER, "DEBUG"):
            made = self.ok(self.host_tutor, "POST", "/api/offers", offer_body(), 201)
            path = f"/api/offers/{made['id']}"
            self.ok(self.host_tutor, "PUT", path, offer_body(status="CLOSED"))


class TraineeLineTests(ActionLogTestCase):
    """Nothing that leads back to the trainee: a log cannot be cleaned."""

    def test_every_action_about_a_trainee(self):
        body = NEW | {
            "email": "zelinda@studenti.ente.test",
            "role": "TRAINEE",
            "traineeCode": "0777123456",
            "hardSkills": [],
            "softSkills": [],
        }
        with self.assertLogs("tirocinio_smart", "DEBUG") as logs:
            made = self.assert_line_in("POST", "/api/users", "create_trainee", body, 201)
            trainee = rows(User).get(pk=made["user"]["id"])
            temporary = made["temporaryPassword"]
            base = f"/api/users/{trainee.id}"
            number = {"traineeCode": "0777999999"}
            self.assert_line_in("PUT", base + "/trainee-code", "set_trainee_code", number)
            made = self.assert_line_in(
                "POST", base + "/temporary-password", "reset_password_trainee"
            )
            rows(User).filter(pk=trainee.pk).update(status=User.Status.DISABLED)
            again = self.assert_line_in("POST", base + "/reactivate", "reactivate_trainee")
            running = self.internship("ACTIVE", trainee)
            make_entry(running)
            reason = {"reason": "motivo riservatissimo"}
            path = f"/api/internships/{running.id}/interrupt"
            self.assert_line_in("POST", path, "interrupt_internship", reason)
            confirm = {"confirmEmail": trainee.email}
            self.assert_line_in("POST", base + "/erase", "erase_trainee", confirm, 204)

        everything = "\n".join(logs.output).lower()
        for trace in (
            "zelinda",
            "quarantotto",
            "0777",
            "riservatissimo",
            str(trainee.id),
            trainee.id.hex,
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
        path = f"/api/users/{self.trainee.id}/trainee-code"
        self.assert_silent(self.admin, "PUT", path, {"traineeCode": "0512100001"})


class NoLineTests(ActionLogTestCase):
    def test_refused_actions(self):
        base = f"/api/users/{self.trainee.id}"
        for method, path, body, status in (
            ("POST", "/api/users", NEW | {"email": self.admin.email, "role": "ADMIN"}, 409),
            ("POST", f"/api/users/{self.admin.id}/temporary-password", None, 409),
            ("POST", f"/api/users/{self.admin.id}/deactivate", {}, 409),
            ("POST", f"/api/users/{self.promoter_tutor.id}/deactivate", {}, 409),
            ("POST", f"/api/users/{self.promoter_tutor.id}/reactivate", None, 409),
            ("POST", base + "/erase", {"confirmEmail": "x@studenti.ente.test"}, 422),
            ("PUT", base + "/trainee-code", {"traineeCode": "0512100002"}, 409),
            (
                "POST",
                "/api/host-organizations",
                {"name": "x", "vatNumber": "IT001", "tutor": NEW | {"email": "n@x.test"}},
                409,
            ),
            (
                "POST",
                f"/api/host-organizations/{self.host_organization.id}/tutors",
                NEW | {"email": self.admin.email},
                409,
            ),
            ("POST", "/api/offers", offer_body(), 422),
            (
                "POST",
                f"/api/internships/{self.internship('PENDING_HOST').id}/interrupt",
                {"reason": "x"},
                409,
            ),
        ):
            with self.subTest(method=method, path=path):
                self.assert_silent(self.admin, method, path, body, status)

    def test_who_is_not_an_administrator(self):
        path = f"/api/users/{self.trainee.id}/temporary-password"
        self.assert_silent(self.promoter_tutor, "POST", path, status=403)

    def test_an_action_undone(self):
        promoter_tutor = f"/api/users/{self.promoter_tutor.id}"
        trainee = f"/api/users/{self.trainee.id}"
        second = bare_user("off@ente.test", role=Role.PROMOTER_TUTOR, status="DISABLED")
        host_organization = f"/api/host-organizations/{self.host_organization.id}"
        running = self.internship("ACTIVE", self.other_trainee, self.other_promoter_tutor)
        staff = NEW | {"email": "n@ente.test", "role": "PROMOTER_TUTOR"}
        firm = {"name": "x", "vatNumber": "IT9", "tutor": NEW | {"email": "n@x.test"}}
        offer = f"/api/offers/{self.offer.id}"

        def broken(target, name):
            return lambda: mock.patch.object(target, name, side_effect=RuntimeError)

        after_record = broken(admin_services, "managed_users")
        for method, path, body, failure in (
            ("POST", "/api/users", staff, after_record),
            ("POST", promoter_tutor + "/temporary-password", None, after_record),
            (
                "POST",
                promoter_tutor + "/deactivate",
                {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)},
                after_record,
            ),
            ("POST", f"/api/users/{second.id}/reactivate", None, after_record),
            ("PUT", trainee + "/trainee-code", {"traineeCode": "9"}, after_record),
            (
                "POST",
                trainee + "/erase",
                {"confirmEmail": self.trainee.email},
                lambda: failing_delete(User),
            ),
            ("POST", "/api/host-organizations", firm, lambda: failing_insert(HostOrganization)),
            (
                "POST",
                host_organization + "/tutors",
                NEW | {"email": "n2@x.test"},
                after_record,
            ),
            (
                "PUT",
                "/api/settings/app",
                app_settings_body(feedback=False),
                lambda: failing_write(AppSettings),
            ),
            (
                "PUT",
                host_organization + "/agreement",
                {"status": "INACTIVE"},
                broken(catalog_services, "remove_pending"),
            ),
            (
                "PUT",
                "/api/settings/internship-hours",
                {"hours": 7},
                lambda: failing_write(InternshipHoursSettings),
            ),
            (
                "PUT",
                offer,
                offer_body(status="CLOSED"),
                broken(catalog_services, "remove_pending"),
            ),
            (
                "POST",
                f"/api/internships/{running.id}/interrupt",
                {"reason": "x"},
                broken(admin_services.internships, "internship"),
            ),
        ):
            with (
                self.subTest(method=method, path=path),
                failure(),
                self.assertLogs("api.main", "ERROR"),
                self.assertNoLogs(LOGGER, "DEBUG"),
            ):
                self.ok(self.admin, method, path, body, 500)


class RaisingLoggerTests(ActionLogTestCase):
    """The action is committed, and its answer may be the only place of a password."""

    def test_the_answer_stays_whole(self):
        off = bare_user("off@ente.test", role=Role.PROMOTER_TUTOR, status="DISABLED")
        staff = NEW | {"email": "n@ente.test", "role": "PROMOTER_TUTOR"}
        host_tutor = NEW | {"email": "n@x.test"}
        given = []
        with (
            mock.patch.object(logging.getLogger(LOGGER), "warning", side_effect=RuntimeError),
            self.assertLogs("tirocinio_smart.db", "ERROR") as logs,
        ):
            for method, path, body, status in (
                ("POST", "/api/users", staff, 201),
                ("POST", f"/api/users/{self.trainee.id}/temporary-password", None, 200),
                ("POST", f"/api/users/{off.id}/reactivate", None, 200),
                (
                    "POST",
                    f"/api/host-organizations/{self.host_organization.id}/tutors",
                    host_tutor,
                    201,
                ),
            ):
                with self.subTest(path=path):
                    made = self.ok(self.admin, method, path, body, status)
                    given.append(made["temporaryPassword"])
        self.assertEqual(len(logs.records), 4)
        emails = ("n@ente.test", self.trainee.email, off.email, "n@x.test")
        for email, temporary in zip(emails, given, strict=True):
            user = rows(User).get(email=email)
            self.assertTrue(user.must_change_password)
            self.assertTrue(user.check_password(temporary))
            self.assertNotIn(temporary, "".join(logs.output))


class Broken(io.StringIO):
    def write(self, text):
        raise OSError(28, "No space left on device")


class BrokenLogTests(ActionLogTestCase):
    def test_a_line_that_cannot_be_written_changes_nothing_of_the_answer(self):
        (handler,) = logging.getLogger("tirocinio_smart").handlers
        errors = io.StringIO()
        with (
            mock.patch.object(handler, "stream", Broken()),
            mock.patch.object(sys, "stderr", errors),
        ):
            body = NEW | {"email": "n@ente.test", "role": "PROMOTER_TUTOR"}
            made = self.ok(self.admin, "POST", "/api/users", body, 201)
            self.ok(self.admin, "POST", f"/api/users/{self.promoter_tutor.id}/temporary-password")
        self.assertIn("Logging error", errors.getvalue())  # The write was tried, and failed.
        self.assertTrue(rows(User).filter(pk=made["user"]["id"]).exists())
        reload(self.promoter_tutor)
        self.assertTrue(self.promoter_tutor.must_change_password)
        for trace in (made["temporaryPassword"], "n@ente.test", "Zelinda"):
            self.assertNotIn(trace, errors.getvalue())


class ServerConfigurationTests(TestCase):
    """A child process: the configuration of the logs as the server applies it."""

    def test_written_once_on_the_standard_error_with_debug_off(self):
        code = """
import types, uvicorn
import config.test_settings
uvicorn.Config("config.asgi:app", log_level="error").load()
from config import settings
from tirocinio_smart.db import atomic, new_session
from tirocinio_smart.services.common import audit
assert settings.DEBUG is False
with new_session() as session, atomic(session):
    audit.record(session, types.SimpleNamespace(pk="probe"), "before_commit")
    print("not committed yet", file=__import__("sys").stderr, flush=True)
"""
        result = load_settings(code)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        line = "WARNING " + LOGGER + ": Administrator action: admin=probe action=before_commit"
        self.assertEqual(result.stderr.count(line), 1, result.stderr)
        self.assertRegex(result.stderr, rf"(?m)^\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d,\d{{3}} {line}$")
        self.assertLess(result.stderr.index("not committed yet"), result.stderr.index(line))
        self.assertNotIn("probe", result.stdout)
