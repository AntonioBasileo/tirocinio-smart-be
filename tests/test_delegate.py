"""An administrator replaces the delegate of a company (contract §4, decision of the user)."""

import secrets
from unittest import mock

from django.core import mail

from tests.browser import Browser
from tests.support import PASSWORD
from tests.world import WorldTestCase, offer_body, token_in_the_last_email
from tirocinio.models import Company, Feedback, OneTimeToken, User

EMAIL = "nuovo@acme.test"
NEW_PASSWORD = secrets.token_urlsafe(16)


class DelegateTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.path = f"/api/companies/{self.company.id}/delegate"

    def replace(self, email=EMAIL, status=200):
        body = {"email": email, "firstName": "Nina", "lastName": "Nuova"}
        return self.ok(self.admin, "PUT", self.path, body, status)

    def accept(self, token):
        body = {"token": token, "firstName": "Nina", "lastName": "Nuova", "password": NEW_PASSWORD}
        return self.call(None, "POST", "/api/invitations/accept", body)

    def lookup(self, token):
        return self.call(None, "POST", "/api/invitations/lookup", {"token": token})

    def sign_in_new(self):
        self.assertEqual(self.accept(token_in_the_last_email()).status_code, 204)
        new = User.objects.get(email=EMAIL)
        tokens = self.exchange(*self.code_of(new))
        self._bearers[new.pk] = {"authorization": f"Bearer {tokens.json()['access_token']}"}
        return new

    def code_of(self, user):
        browser = Browser()
        self.assertEqual(browser.sign_in(user.email, NEW_PASSWORD).status_code, 200)
        return self.code_from_session(browser)


class ReplacementTests(DelegateTestCase):
    def test_the_new_one_is_invited(self):
        made = self.replace(" Nuovo@ACME.test ")
        delegate = made["delegate"]
        self.assertEqual(
            (delegate["email"], delegate["status"], delegate["role"], delegate["companyId"]),
            (EMAIL, "INVITED", "COMPANY", str(self.company.id)),
        )
        self.assertEqual(mail.outbox[-1].to, [EMAIL])
        self.assertIn("/invito#token=", mail.outbox[-1].body)
        self.assertEqual(self.lookup(token_in_the_last_email()).json()["companyName"], "Acme")

    def test_the_previous_one_loses_every_access_at_once(self):
        browser = Browser()
        tokens = self.tokens_for(self.delegate, browser)
        self.replace()
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        response = self.authorize("a" * 43, browser=browser)
        self.assertTrue(response["Location"].startswith("/accedi"), response["Location"])
        self.assertEqual(Browser().sign_in(self.delegate.email, PASSWORD).status_code, 401)
        self.delegate.refresh_from_db()
        self.assertEqual(self.delegate.status, "DISABLED")
        sent = len(mail.outbox)
        body = {"email": self.delegate.email}
        self.ok(None, "POST", "/api/auth/password-reset/request", body, 202)
        self.assertEqual(len(mail.outbox), sent)
        listed = self.ok(self.admin, "GET", f"/api/users?q={self.delegate.email}")["items"]
        self.assertEqual((listed[0]["status"], listed[0]["companyId"]), ("DISABLED", None))

    def test_the_previous_one_cannot_come_back(self):
        self.replace()
        base = f"/api/users/{self.delegate.id}"
        self.refused(self.admin, "POST", base + "/reactivate", 409, "DELEGATE_REPLACED")
        self.refused(self.admin, "POST", base + "/invitation", 409, "USER_DEACTIVATED")
        made = self.ok(self.admin, "POST", base + "/deactivate", {})
        self.assertEqual(made["status"], "DISABLED")
        self.assertEqual(self.replace(self.delegate.email, 409)["code"], "EMAIL_ALREADY_USED")
        self.delegate.refresh_from_db()
        self.assertEqual(self.delegate.status, "DISABLED")

    def test_an_invited_one_is_deleted_with_the_link(self):
        first = self.replace()["delegate"]["id"]
        old_link = token_in_the_last_email()
        made = self.replace("terzo@acme.test")
        self.assertNotEqual(made["delegate"]["id"], first)
        self.assertFalse(User.objects.filter(email=EMAIL).exists())
        self.assertFalse(OneTimeToken.objects.filter(user_id=first).exists())
        for response in (self.lookup(old_link), self.accept(old_link)):
            self.assert_problem(response, 422, "TOKEN_INVALID")
        self.assertEqual(self.accept(token_in_the_last_email()).status_code, 204)

    def test_an_email_already_used_changes_nothing(self):
        sent = len(mail.outbox)
        users = User.objects.count()
        for email in (
            self.delegate.email,
            self.delegate.email.upper(),
            self.other_delegate.email,
            self.student.email,
            self.professor.email,
            self.admin.email,
        ):
            with self.subTest(email=email):
                self.assertEqual(self.replace(email, 409)["code"], "EMAIL_ALREADY_USED")
        self.company.refresh_from_db()
        self.delegate.refresh_from_db()
        self.assertEqual(
            (self.company.delegate_id, self.delegate.status, User.objects.count()),
            (self.delegate.pk, "ACTIVE", users),
        )
        self.assertEqual(len(mail.outbox), sent)

    def test_bad_requests(self):
        for body, field in (
            ({"firstName": "a", "lastName": "b"}, "email"),
            ({"email": "x", "firstName": "a", "lastName": "b"}, "email"),
            ({"email": EMAIL, "firstName": " ", "lastName": "b"}, "firstName"),
            ({"email": EMAIL, "firstName": "a", "lastName": "b", "role": "ADMIN"}, "role"),
        ):
            with self.subTest(field=field):
                self.refused(
                    self.admin, "PUT", self.path, 422, "VALIDATION_ERROR", body, field=field
                )
        body = {"email": EMAIL, "firstName": "a", "lastName": "b"}
        for company in (self.student.id, "not-an-id"):
            path = f"/api/companies/{company}/delegate"
            self.refused(self.admin, "PUT", path, 404, "NOT_FOUND", body)
        for user in (self.student, self.professor, self.delegate, self.other_delegate):
            self.refused(user, "PUT", self.path, 403, "FORBIDDEN", body)

    def test_all_or_nothing(self):
        with (
            mock.patch("tirocinio.services.admin.retire_delegate", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.replace(status=500)
        self.assertEqual(Company.objects.get(pk=self.company.pk).delegate_id, self.delegate.pk)
        self.assertFalse(User.objects.filter(email=EMAIL).exists())

    def test_replaced_by_another_request_meanwhile(self):
        real = Company.objects.select_for_update
        other = User.objects.create_user("corsa@acme.test", role="COMPANY")

        def meanwhile(*args, **kwargs):
            Company.objects.filter(pk=self.company.pk).update(delegate=other)
            return real(*args, **kwargs)

        self.bearer(self.admin)
        with mock.patch.object(Company.objects, "select_for_update", side_effect=meanwhile):
            self.assertEqual(self.replace(status=409)["code"], "DELEGATE_REPLACED")
        self.assertFalse(User.objects.filter(email=EMAIL).exists())


class CompanyContinuityTests(DelegateTestCase):
    def setUp(self):
        super().setUp()
        self.active = self.internship("ACTIVE", professor_approved_at="2026-01-01T00:00:00Z")
        self.waiting = self.internship(
            "PENDING_COMPANY",
            self.other_student,
            self.other_professor,
            professor_approved_at="2026-01-01T00:00:00Z",
        )
        Feedback.objects.create(internship=self.active, author=self.delegate, text="Prima")

    def test_nobody_acts_until_the_new_one_accepts(self):
        former = self.bearer(self.delegate)
        self.replace()
        path = f"/api/internships/{self.waiting.id}/approve"
        self.assertEqual(Browser().request("POST", path, headers=former).status_code, 401)
        self.assertEqual(Browser().sign_in(EMAIL, NEW_PASSWORD).status_code, 401)

    def test_the_new_one_finds_everything_of_the_company(self):
        self.replace()
        new = self.sign_in_new()
        self.assertEqual(self.ok(new, "GET", "/api/me")["companyId"], str(self.company.id))
        found = self.ok(new, "GET", "/api/internships")
        self.assertEqual(
            {i["id"] for i in found["items"]}, {str(self.active.id), str(self.waiting.id)}
        )
        feedback = f"/api/internships/{self.active.id}/feedback"
        (first,) = self.ok(new, "GET", feedback)
        self.assertEqual(first["author"], {"firstName": "Dele", "lastName": "Acme"})
        made = self.ok(new, "POST", feedback, {"text": "Dopo"}, 201)
        self.assertEqual(made["author"], {"firstName": "Nina", "lastName": "Nuova"})
        self.ok(new, "PUT", f"/api/offers/{self.offer.id}", offer_body())
        self.ok(new, "POST", f"/api/internships/{self.waiting.id}/approve")
        # The professor still reads what the previous delegate wrote.
        self.assertEqual(len(self.ok(self.professor, "GET", feedback)), 2)
        other = f"/api/companies/{self.other_company.id}/delegate"
        self.refused(new, "PUT", other, 403, "FORBIDDEN", {})
