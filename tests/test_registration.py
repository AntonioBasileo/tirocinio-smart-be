"""Sign-up of a student: only the email first, then the rest with the link."""

import secrets
from unittest import mock

from django.core import mail

from tests.browser import Browser
from tests.support import later, make_user
from tests.world import ApiTestCase, make_student, token_in_the_last_email
from tirocinio.models import PendingRegistration, Role, StudentProfile, User

EMAIL = "new@studenti.unisa.it"
PASSWORD = secrets.token_urlsafe(16)
REGISTER = "/api/auth/register"
VERIFY = "/api/auth/verify-email"


def data(token, **fields):
    return {
        "token": token,
        "password": PASSWORD,
        "firstName": "Nuovo",
        "lastName": "Studente",
        "studentNumber": "0512100009",
        "degreeLevel": "MASTER",
        "hardSkills": [" Java ", "java", ""],
        "softSkills": [],
    } | fields


class RegistrationTestCase(ApiTestCase):
    def register(self, email=EMAIL):
        return self.call(None, "POST", REGISTER, {"email": email})

    def link(self, email=EMAIL):
        self.assertEqual(self.register(email).status_code, 202)
        return token_in_the_last_email()

    def verify(self, token, **fields):
        return self.call(None, "POST", VERIFY, data(token, **fields))


class RequestTests(RegistrationTestCase):
    def test_nothing_exists_until_the_link_is_followed(self):
        token = self.link(" New@Studenti.Unisa.IT ")
        self.assertEqual(mail.outbox[-1].to, [EMAIL])
        self.assertIn("https://app.example.test/verifica-email#token=", mail.outbox[-1].body)
        self.assertFalse(User.objects.exists())
        self.assertFalse(StudentProfile.objects.exists())
        self.assertFalse(PendingRegistration.objects.filter(token_hash=token).exists())

    def test_the_same_answer_whether_the_account_exists(self):
        make_user("old@studenti.unisa.it")
        new, old = self.register(), self.register("old@studenti.unisa.it")
        self.assertEqual((new.status_code, new.content), (old.status_code, old.content))
        self.assertEqual((old.status_code, old.content), (202, b"null"))
        self.assertIn("/password-dimenticata", mail.outbox[-1].body)
        self.assertNotIn("#token=", mail.outbox[-1].body)

    def test_only_student_addresses(self):
        for email in (
            "x@unisa.it",
            "x@studenti.unisa.it.example.com",
            "x@gmail.com",
            "@studenti.unisa.it",
            "x@sub.studenti.unisa.it",
            "",
            "a b@studenti.unisa.it",
        ):
            with self.subTest(email=email):
                response = self.register(email)
                self.assert_problem(response, 422, "VALIDATION_ERROR")
                self.assertEqual(response.json()["errors"][0]["field"], "email")
        self.assertEqual(mail.outbox, [])

    def test_no_other_data_is_accepted(self):
        response = self.call(None, "POST", REGISTER, {"email": EMAIL, "password": PASSWORD})
        self.assert_problem(response, 422, "VALIDATION_ERROR")

    def test_three_emails_per_mailbox_then_silently_nothing(self):
        for alias in ("new", "new+1", "NEW+2", "new+3", "new"):
            self.assertEqual(self.register(f"{alias}@studenti.unisa.it").status_code, 202)
        self.assertEqual(len(mail.outbox), 3)
        with later(minutes=16):
            self.register()
        self.assertEqual(len(mail.outbox), 4)

    def test_requests_per_address_are_limited_silently(self):
        with mock.patch("tirocinio.services.student.MAX_REQUESTS_PER_ADDRESS", 2):
            for index in range(4):
                response = self.register(f"u{index}@studenti.unisa.it")
                self.assertEqual(response.status_code, 202)
        self.assertEqual(len(mail.outbox), 2)

    def test_a_foreign_origin_is_refused(self):
        response = Browser().post(
            REGISTER, f'{{"email": "{EMAIL}"}}', headers={"origin": "https://evil.example.test"}
        )
        self.assert_problem(response, 403, "CSRF_FAILED")

    def test_a_mail_failure_is_invisible(self):
        with (
            mock.patch("tirocinio.services.student.send_mail", side_effect=OSError(EMAIL)),
            self.assertLogs("tirocinio.services.student", "ERROR") as logs,
        ):
            self.assertEqual(self.register().status_code, 202)
        self.assertNotIn(EMAIL, "".join(logs.output))


class VerificationTests(RegistrationTestCase):
    def test_creates_the_account_without_signing_in(self):
        response = self.verify(self.link())
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertEqual(list(response.cookies), [])
        user = User.objects.get(email=EMAIL)
        self.assertEqual((user.role, user.status), (Role.STUDENT, "ACTIVE"))
        profile = user.student_profile
        self.assertEqual(
            (profile.student_number, profile.degree_level, profile.hard_skills, profile.professor),
            ("0512100009", "MASTER", ["Java"], None),
        )
        self.assertEqual(Browser().sign_in(EMAIL, PASSWORD).status_code, 200)

    def test_every_link_works_until_one_is_used(self):
        first, second = self.link(), self.link()
        self.assertEqual(self.verify(first).status_code, 204)
        for token in (first, second):
            self.assert_problem(self.verify(token), 422, "TOKEN_INVALID")
        self.assertFalse(PendingRegistration.objects.exists())
        self.assertEqual(User.objects.count(), 1)

    def test_an_older_link_still_works_after_a_newer_request(self):
        first = self.link()
        self.link()
        self.assertEqual(self.verify(first).status_code, 204)

    def test_the_link_lasts_24_hours(self):
        token = self.link()
        with later(hours=23, minutes=59):
            self.assert_problem(self.verify(token, password="x"), 422, "VALIDATION_ERROR")  # noqa: S106
        with later(hours=24, seconds=5):
            self.assert_problem(self.verify(token), 422, "TOKEN_INVALID")
        self.assertFalse(User.objects.exists())

    def test_the_first_to_confirm_gets_the_student_number(self):
        token = self.link()
        make_student("first@studenti.unisa.it", "0512100009")
        response = self.verify(token)
        self.assert_problem(response, 409, "STUDENT_NUMBER_TAKEN")
        self.assertEqual(response.json()["errors"][0]["field"], "studentNumber")
        self.assertEqual(self.verify(token, studentNumber="0512100010").status_code, 204)

    def test_a_number_taken_meanwhile(self):
        from tirocinio.services import student as registration

        token = self.link()
        make_student("first@studenti.unisa.it", "0512100009")
        real = registration._number_taken
        calls = []

        def late(number):
            calls.append(number)
            if len(calls) > 1:
                real(number)

        with mock.patch("tirocinio.services.student._number_taken", side_effect=late):
            self.assert_problem(self.verify(token), 409, "STUDENT_NUMBER_TAKEN")
        self.assertFalse(User.objects.filter(email=EMAIL).exists())
        self.assertTrue(PendingRegistration.objects.exists())

    def test_every_field_is_checked_and_the_link_survives(self):
        token = self.link()
        for field, value in (
            ("password", "short"),
            ("password", "password"),
            ("password", "x" * 129),
            ("firstName", " "),
            ("lastName", "x" * 101),
            ("studentNumber", "x" * 21),
            ("degreeLevel", "PHD"),
        ):
            with self.subTest(field=field, value=value[:10]):
                response = self.verify(token, **{field: value})
                self.assert_problem(response, 422, "VALIDATION_ERROR")
                self.assertEqual(response.json()["errors"][0]["field"], field)
        self.assert_problem(self.verify(token, hardSkills=["x" * 51]), 422, "SKILL_TOO_LONG")
        many = [str(i) for i in range(31)]
        self.assert_problem(self.verify(token, softSkills=many), 422, "TOO_MANY_SKILLS")
        self.assertFalse(User.objects.exists())
        self.assertEqual(self.verify(token).status_code, 204)

    def test_bad_tokens(self):
        for bad in ("unknown", "è"):
            self.assert_problem(self.verify(bad), 422, "TOKEN_INVALID")
        for bad in ("", "x" * 201):
            response = self.verify(bad)
            self.assert_problem(response, 422, "VALIDATION_ERROR")
            self.assertEqual(response.json()["errors"][0]["field"], "token")

    def test_ten_attempts_per_link_and_a_limit_per_address(self):
        token = self.link()
        for _ in range(10):
            self.assert_problem(self.verify(token, password="short"), 422, "VALIDATION_ERROR")  # noqa: S106
        self.assert_problem(self.verify(token), 429, "TOO_MANY_REQUESTS")
        with mock.patch("tirocinio.services.student.MAX_COMPLETIONS_PER_ADDRESS", 1):
            self.assert_problem(self.verify("other"), 429, "TOO_MANY_REQUESTS")

    def test_an_account_created_meanwhile_invalidates_the_link(self):
        token = self.link()
        make_user(EMAIL, Role.STUDENT)
        self.assert_problem(self.verify(token), 422, "TOKEN_INVALID")
