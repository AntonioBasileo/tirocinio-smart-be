"""A reactivated user chooses a new password by email, and the warnings of the administrator's
actions (decisions of the user)."""

import secrets
from unittest import mock

from django.core import mail

from tests.browser import Browser
from tests.support import PASSWORD, make_user
from tests.world import WorldTestCase, token_in_the_last_email
from tirocinio.models import Role, User

NEW_PASSWORD = secrets.token_urlsafe(16)
RESET = "/api/auth/password-reset"


class ReactivationTestCase(WorldTestCase):
    def post(self, user, action, body=None, status=200):
        return self.ok(self.admin, "POST", f"/api/users/{user.id}/{action}", body, status)

    def deactivate(self, user):
        body = {}
        if user == self.professor:
            body = {"replacementProfessorId": str(self.other_professor.id)}
        return self.post(user, "deactivate", body)

    def lookup(self, token):
        return self.call(None, "POST", "/api/invitations/lookup", {"token": token})

    def accept(self, token, password=NEW_PASSWORD):
        body = {"token": token, "firstName": "Ada", "lastName": "Neri", "password": password}
        return self.call(None, "POST", "/api/invitations/accept", body)

    def assert_no_sign_in(self, user, password=PASSWORD):
        self.assertEqual(Browser().sign_in(user.email, password).status_code, 401)

    def assert_dead(self, token):
        for response in (self.lookup(token), self.accept(token)):
            self.assert_problem(response, 422, "TOKEN_INVALID")


class NewPasswordTests(ReactivationTestCase):
    def test_nothing_of_before_works_and_the_link_gives_a_new_password(self):
        for user in (self.professor, make_user("admin2@unisa.it", Role.ADMIN)):
            with self.subTest(role=user.role):
                self.check(user)

    def check(self, user):
        browser = Browser()
        tokens = self.tokens_for(user, browser)
        self.ok(None, "POST", RESET + "/request", {"email": user.email}, 202)
        reset = token_in_the_last_email()
        self.deactivate(user)
        mail.outbox.clear()

        self.assertEqual(self.post(user, "reactivate")["status"], "INVITED")

        (message,) = mail.outbox
        self.assertEqual(message.to, [user.email])
        self.assertIn("https://app.example.test/invito#token=", message.body)
        link = token_in_the_last_email()
        self.assertFalse(User.objects.get(pk=user.pk).has_usable_password())
        self.assert_no_sign_in(user)
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        response = self.authorize("a" * 43, browser=browser)
        self.assertTrue(response["Location"].startswith("/accedi"), response["Location"])
        body = {"token": reset, "password": NEW_PASSWORD}
        self.assert_problem(self.call(None, "POST", RESET + "/confirm", body), 422, "TOKEN_INVALID")
        sent = len(mail.outbox)
        self.ok(None, "POST", RESET + "/request", {"email": user.email}, 202)
        self.assertEqual(len(mail.outbox), sent)

        self.assertEqual(self.lookup(link).json()["email"], user.email)
        self.assertEqual(self.accept(link).status_code, 204)
        self.assertEqual(Browser().sign_in(user.email, NEW_PASSWORD).status_code, 200)
        self.assert_no_sign_in(user)
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
        self.assertEqual(User.objects.get(pk=user.pk).status, "ACTIVE")
        self.assert_dead(link)

    def test_not_listed_until_the_link_is_used(self):
        self.deactivate(self.professor)
        self.post(self.professor, "reactivate")
        found = self.ok(self.admin, "GET", "/api/professors")
        self.assertEqual([p["id"] for p in found], [str(self.other_professor.id)])

    def test_never_had_a_password(self):
        body = {"email": "inv@unisa.it", "firstName": "A", "lastName": "B", "role": "PROFESSOR"}
        made = self.ok(self.admin, "POST", "/api/users/invitations", body, 201)
        first = token_in_the_last_email()
        user = User.objects.get(pk=made["id"])
        self.deactivate(user)
        self.assert_dead(first)
        self.assertEqual(self.post(user, "reactivate")["status"], "INVITED")
        second = token_in_the_last_email()
        self.assert_dead(first)
        self.assertEqual(self.accept(second).status_code, 204)
        self.assertEqual(Browser().sign_in("inv@unisa.it", NEW_PASSWORD).status_code, 200)

    def test_the_link_can_be_sent_again(self):
        self.deactivate(self.professor)
        self.post(self.professor, "reactivate")
        first = token_in_the_last_email()
        for _ in range(3):
            self.post(self.professor, "invitation", status=204)
        self.post(self.professor, "invitation", status=429)
        self.assert_dead(first)
        self.assertEqual(mail.outbox[-1].to, [self.professor.email])
        self.assertEqual(self.accept(token_in_the_last_email()).status_code, 204)

    def test_deactivating_again_kills_the_link(self):
        self.deactivate(self.professor)
        self.post(self.professor, "reactivate")
        link = token_in_the_last_email()
        self.post(self.professor, "deactivate", {})
        self.assert_dead(link)
        self.assert_no_sign_in(self.professor)


class WarningTests(ReactivationTestCase):
    def replace(self, email="nuovo@acme.test"):
        body = {"email": email, "firstName": "Zelinda", "lastName": "Quarantotto"}
        return self.ok(self.admin, "PUT", f"/api/companies/{self.company.id}/delegate", body)

    def assert_warning(self, message, address):
        self.assertEqual((message.to, message.cc, message.bcc), ([address], [], []))
        text = f"{message.subject} {message.body}".lower()
        for typed in (
            "zelinda",
            "quarantotto",
            "nuovo@",
            "acme",
            "dele ",
            "mario",
            "bianchi",
            "verdi",
            "prof",
            "@",
            "token",
            "http",
        ):
            self.assertNotIn(typed, text)

    def test_the_deactivated_professor(self):
        self.deactivate(self.professor)
        (message,) = mail.outbox
        self.assert_warning(message, self.professor.email)
        self.post(self.professor, "deactivate", {})
        self.assertEqual(len(mail.outbox), 1)

    def test_no_warning_to_an_administrator_or_to_who_was_already_deactivated(self):
        self.deactivate(make_user("admin2@unisa.it", Role.ADMIN))
        self.deactivate(make_user("off@unisa.it", Role.PROFESSOR, status="DISABLED"))
        self.assertEqual(mail.outbox, [])

    def test_the_previous_delegate(self):
        self.replace()
        warning, invitation = mail.outbox
        self.assert_warning(warning, self.delegate.email)
        self.assertEqual(invitation.to, ["nuovo@acme.test"])
        # Also one who never accepted, and whose account is deleted.
        mail.outbox.clear()
        self.replace("terzo@acme.test")
        warning, invitation = mail.outbox
        self.assert_warning(warning, "nuovo@acme.test")
        self.assertEqual(invitation.to, ["terzo@acme.test"])
        self.assertFalse(User.objects.filter(email="nuovo@acme.test").exists())

    def test_a_mail_failure_does_not_undo_the_action_and_logs_only_its_type(self):
        error = OSError(f"refused {self.professor.email} {self.delegate.email}")
        actions = (
            ("Deactivation", lambda: self.deactivate(self.professor), 1),
            ("Reactivation", lambda: self.post(self.professor, "reactivate"), 1),
            ("Delegate revocation", self.replace, 2),  # The invitation is tried too.
        )
        for kind, action, emails in actions:
            with self.subTest(kind=kind):
                with (
                    mock.patch(
                        "tirocinio.services.admin.send_mail", side_effect=error
                    ) as send_mail,
                    self.assertLogs("tirocinio.services.admin", "ERROR") as logs,
                ):
                    action()
                self.assertEqual(send_mail.call_count, emails)
                self.assertEqual(logs.records[0].getMessage(), f"{kind} email not sent: OSError")
                self.assertNotIn("@", "".join(logs.output))
                self.assertTrue(all(record.exc_info is None for record in logs.records))
        self.professor.refresh_from_db()
        self.delegate.refresh_from_db()
        self.assertEqual((self.professor.status, self.delegate.status), ("INVITED", "DISABLED"))
