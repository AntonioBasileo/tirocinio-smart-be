"""Invitations, deactivation with hand over, erasure of a student and change of password."""

import secrets
from unittest import mock

from django.core import mail
from django.db import connection

from tests.browser import Browser
from tests.support import PASSWORD, later, make_user
from tests.world import (
    ApiTestCase,
    WorldTestCase,
    make_entry,
    make_student,
    token_in_the_last_email,
)
from tirocinio.models import (
    Company,
    Feedback,
    Internship,
    LoginSession,
    Notification,
    OneTimeToken,
    PendingRegistration,
    Proposal,
    RegisterEntry,
    Role,
    StudentProfile,
    User,
)

NEW_PASSWORD = secrets.token_urlsafe(16)


class InvitationTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user("admin@unisa.it", Role.ADMIN)

    def invite(self, email="new@unisa.it", role="PROFESSOR", status=201):
        body = {"email": email, "firstName": "Anna", "lastName": "Neri", "role": role}
        return self.ok(self.admin, "POST", "/api/users/invitations", body, status)

    def company(self, email="boss@acme.test", vat="it 123", status=201, **fields):
        body = {
            "name": "Acme",
            "vatNumber": vat,
            "delegate": {"email": email, "firstName": "Luca", "lastName": "Capo"},
        } | fields
        return self.ok(self.admin, "POST", "/api/companies", body, status)

    def lookup(self, token):
        return self.call(None, "POST", "/api/invitations/lookup", {"token": token})

    def accept(self, token, password=NEW_PASSWORD):
        body = {"token": token, "firstName": "Ada", "lastName": "Neri", "password": password}
        return self.call(None, "POST", "/api/invitations/accept", body)

    def test_from_the_invitation_to_the_sign_in(self):
        made = self.invite(" New@Unisa.IT ")
        self.assertEqual(
            (made["email"], made["status"], made["role"]),
            ("new@unisa.it", "INVITED", "PROFESSOR"),
        )
        self.assertEqual(mail.outbox[-1].to, ["new@unisa.it"])
        self.assertIn("https://app.example.test/invito#token=", mail.outbox[-1].body)
        token = token_in_the_last_email()
        self.assertFalse(OneTimeToken.objects.filter(token_hash=token).exists())
        self.assertEqual(
            self.lookup(token).json(),
            {
                "email": "new@unisa.it",
                "role": "PROFESSOR",
                "firstName": "Anna",
                "lastName": "Neri",
                "companyName": None,
            },
        )
        self.assertEqual(self.accept(token).status_code, 204)
        self.assertEqual(Browser().sign_in("new@unisa.it", NEW_PASSWORD).status_code, 200)
        self.assertEqual(User.objects.get(email="new@unisa.it").first_name, "Ada")
        for response in (self.accept(token), self.lookup(token)):
            self.assert_problem(response, 422, "TOKEN_INVALID")

    def test_company_and_delegate(self):
        made = self.company(city="  ", website=None)
        self.assertEqual(
            (made["vatNumber"], made["agreementStatus"], made["city"], made["website"]),
            ("IT123", "ACTIVE", None, None),
        )
        self.assertEqual(
            (made["delegate"]["role"], made["delegate"]["status"]), ("COMPANY", "INVITED")
        )
        self.assertEqual(made["delegate"]["companyId"], made["id"])
        token = token_in_the_last_email()
        self.assertEqual(self.lookup(token).json()["companyName"], "Acme")
        self.assertEqual(self.accept(token).status_code, 204)

    def test_duplicates_create_nothing(self):
        self.company()
        sent = len(mail.outbox)
        users = User.objects.count()
        for response_body, code in (
            (self.company("x@acme.test", " IT1 23 ", 409), "VAT_NUMBER_ALREADY_USED"),
            (self.company("BOSS@acme.test", "IT999", 409), "EMAIL_ALREADY_USED"),
            (self.invite("Admin@unisa.it", status=409), "EMAIL_ALREADY_USED"),
        ):
            self.assertEqual(response_body["code"], code)
        self.assertEqual(
            (Company.objects.count(), User.objects.count(), len(mail.outbox)), (1, users, sent)
        )

    def test_company_website_and_extra_fields(self):
        for website in ("javascript:alert(1)", "ftp://a.test"):
            with self.subTest(website=website):
                body = self.company(website=website, status=422)
                self.assertEqual(body["errors"][0]["field"], "website")
        self.assertEqual(self.company(agreementStatus="INACTIVE", status=422)["status"], 422)

    def test_only_admins_and_professors_are_invited(self):
        for role in ("STUDENT", "COMPANY", "ROOT"):
            with self.subTest(role=role):
                self.invite(role=role, status=422)
        self.assertEqual(User.objects.count(), 1)

    def test_resend_replaces_the_link_and_is_limited(self):
        made = self.invite()
        first = token_in_the_last_email()
        path = f"/api/users/{made['id']}/invitation"
        for _ in range(3):
            self.ok(self.admin, "POST", path, status=204)
        self.refused(self.admin, "POST", path, 429, "TOO_MANY_REQUESTS")
        self.assert_problem(self.lookup(first), 422, "TOKEN_INVALID")
        self.assertEqual(self.accept(token_in_the_last_email()).status_code, 204)
        with later(minutes=16):
            self._bearers.clear()
            self.refused(self.admin, "POST", path, 409, "INVITATION_ALREADY_ACCEPTED")

    def test_a_student_has_no_invitation(self):
        student = make_user()
        path = f"/api/users/{student.id}/invitation"
        self.refused(self.admin, "POST", path, 404, "NOT_FOUND")

    def test_expiry_weak_password_and_bad_tokens(self):
        self.invite()
        token = token_in_the_last_email()
        with later(days=7, seconds=5):
            self.assert_problem(self.lookup(token), 422, "TOKEN_INVALID")
            self.assert_problem(self.accept(token), 422, "TOKEN_INVALID")
        response = self.accept(token, "password")
        self.assert_problem(response, 422, "VALIDATION_ERROR")
        self.assertEqual(response.json()["errors"][0]["field"], "password")
        for bad in ("unknown", "è", "x" * 200):
            with self.subTest(bad=bad[:10]):
                self.assert_problem(self.lookup(bad), 422, "TOKEN_INVALID")
        for bad in ("", "x" * 201):
            for response in (self.lookup(bad), self.accept(bad)):
                self.assert_problem(response, 422, "VALIDATION_ERROR")
                self.assertEqual(response.json()["errors"][0]["field"], "token")
        self.assertEqual(self.accept(token).status_code, 204)

    def test_attempts_per_address_are_limited(self):
        with mock.patch("tirocinio.services.common.invitations.MAX_TOKEN_ATTEMPTS", 2):
            for _ in range(2):
                self.assert_problem(self.lookup("x"), 422, "TOKEN_INVALID")
            self.assert_problem(self.lookup("x"), 429, "TOO_MANY_REQUESTS")

    def test_a_mail_failure_does_not_fail_the_request(self):
        with (
            mock.patch("tirocinio.services.admin.send_mail", side_effect=OSError("boss@acme.test")),
            self.assertLogs("tirocinio.services.admin", "ERROR") as logs,
        ):
            self.company()
        self.assertNotIn("boss@", "".join(logs.output))


class DeactivationTests(WorldTestCase):
    def deactivate(self, user, replacement=None, status=200):
        body = {"replacementProfessorId": str(replacement.id)} if replacement else {}
        return self.ok(self.admin, "POST", f"/api/users/{user.id}/deactivate", body, status)

    def reactivate(self, user, status=200):
        return self.ok(self.admin, "POST", f"/api/users/{user.id}/reactivate", status=status)

    def test_only_who_may_be_deactivated(self):
        for user, code in (
            (self.admin, "CANNOT_DEACTIVATE_SELF"),
            (self.student, "STUDENT_MUST_BE_ERASED"),
            (self.delegate, "DELEGATE_CANNOT_BE_DEACTIVATED"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.deactivate(user, status=409)["code"], code)
        self.assertEqual(User.objects.filter(status="DISABLED").count(), 0)

    def test_a_replacement_is_needed_and_must_be_another_active_professor(self):
        self.assertEqual(
            self.deactivate(self.professor, status=409)["code"], "REPLACEMENT_PROFESSOR_REQUIRED"
        )
        invited = make_user("inv@unisa.it", Role.PROFESSOR, status="INVITED")
        for bad in (self.professor, self.admin, invited, self.student):
            with self.subTest(replacement=bad.email):
                body = self.deactivate(self.professor, bad, 422)
                self.assertEqual(body["errors"][0]["field"], "replacementProfessorId")
        self.professor.refresh_from_db()
        self.assertEqual(self.professor.status, "ACTIVE")

    def test_students_and_open_internships_pass_to_the_replacement(self):
        third = make_student("s3@studenti.unisa.it", "0512100003", self.professor)
        fourth = make_student("s4@studenti.unisa.it", "0512100004", self.professor)
        waiting = self.internship("PENDING_PROFESSOR")
        running = self.internship("ACTIVE", third)
        done = self.internship("COMPLETED", fourth)
        entry = make_entry(running)
        Feedback.objects.create(internship=running, author=self.delegate, text="ok")
        Proposal.objects.create(student=self.student, professor=self.professor, offer=self.offer)
        former = self.bearer(self.professor)

        made = self.deactivate(self.professor, self.other_professor)
        self.assertEqual(made["status"], "DISABLED")

        self.assertEqual(Browser().get("/api/me", former).status_code, 401)
        self.assertEqual(Browser().sign_in(self.professor.email, PASSWORD).status_code, 401)
        followed = StudentProfile.objects.filter(professor=self.other_professor).count()
        self.assertEqual(followed, 4)
        for internship, professor in (
            (waiting, self.other_professor),
            (running, self.other_professor),
            (done, self.professor),  # History stays.
        ):
            internship.refresh_from_db()
            self.assertEqual(internship.professor_id, professor.pk, internship.status)
        for internship in (waiting, running, done):
            self.ok(self.other_professor, "GET", f"/api/internships/{internship.id}")
        register = f"/api/internships/{running.id}/register"
        self.assertEqual(
            self.ok(self.other_professor, "GET", register)["entries"][0]["id"], str(entry.id)
        )
        feedback = f"/api/internships/{running.id}/feedback"
        self.assertEqual(len(self.ok(self.other_professor, "GET", feedback)), 1)
        approve = f"/api/internships/{waiting.id}/approve"
        self.ok(self.other_professor, "POST", approve)

        # Again changes nothing, and reactivating does not give the students back.
        self.deactivate(self.professor)
        self.assertEqual(self.reactivate(self.professor)["status"], "INVITED")
        # Back only with the link received by email.
        body = {"token": token_in_the_last_email(), "firstName": "Mario", "lastName": "Bianchi"}
        body["password"] = NEW_PASSWORD
        self.ok(None, "POST", "/api/invitations/accept", body, 204)
        self._bearers.clear()
        browser = Browser()
        self.assertEqual(browser.sign_in(self.professor.email, NEW_PASSWORD).status_code, 200)
        tokens = self.exchange(*self.code_from_session(browser)).json()
        self._bearers[self.professor.pk] = {"authorization": f"Bearer {tokens['access_token']}"}
        self.assertEqual(self.ok(self.professor, "GET", "/api/students")["total"], 0)
        for internship in (waiting, running, done):
            path = f"/api/internships/{internship.id}"
            self.refused(self.professor, "GET", path, 404, "NOT_FOUND")
        # What the professor had sent stays visible to the professor.
        self.assertEqual(len(self.ok(self.professor, "GET", "/api/proposals")), 1)

    def test_all_or_nothing(self):
        waiting = self.internship("PENDING_PROFESSOR")
        with (
            mock.patch(
                "tirocinio.services.common.accounts.sign_out_everywhere", side_effect=RuntimeError
            ),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.deactivate(self.professor, self.other_professor, 500)
        waiting.refresh_from_db()
        self.professor.refresh_from_db()
        self.assertEqual(
            (waiting.professor_id, self.professor.status), (self.professor.pk, "ACTIVE")
        )
        self.assertEqual(StudentProfile.objects.filter(professor=self.professor).count(), 1)

    def test_without_students_no_replacement_and_administrators(self):
        lonely = make_user("lonely@unisa.it", Role.PROFESSOR)
        self.assertEqual(self.deactivate(lonely)["status"], "DISABLED")
        second = make_user("admin2@unisa.it", Role.ADMIN)
        self.bearer(second)
        self.assertEqual(self.deactivate(second)["status"], "DISABLED")
        self.assertEqual(self.call(second, "GET", "/api/users").status_code, 401)

    def test_reactivation_of_the_never_invited_and_of_the_active(self):
        invited = make_user("inv@unisa.it", Role.PROFESSOR, status="INVITED")
        invited.set_unusable_password()
        invited.save()
        OneTimeToken.objects.create(
            user=invited,
            purpose="INVITATION",
            token_hash="h",  # noqa: S106  (not a secret)
            expires_at="2099-01-01T00:00:00Z",
        )
        self.deactivate(invited)
        self.assertFalse(OneTimeToken.objects.filter(user=invited).exists())
        path = f"/api/users/{invited.id}/invitation"
        self.refused(self.admin, "POST", path, 409, "USER_DEACTIVATED")
        self.assertEqual(self.reactivate(invited)["status"], "INVITED")
        self.ok(self.admin, "POST", path, status=204)
        self.assertEqual(self.reactivate(self.professor, 409)["code"], "USER_NOT_DEACTIVATED")


class ErasureTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.past = self.internship("COMPLETED")
        make_entry(self.past)
        Feedback.objects.create(internship=self.past, author=self.delegate, text="ok")
        Notification.objects.create(user=self.student, type="HOURS_REACHED", internship=self.past)
        self.internship("PENDING_PROFESSOR")
        Proposal.objects.create(student=self.student, professor=self.professor, offer=self.offer)
        PendingRegistration.objects.create(
            email=self.student.email,
            token_hash="h",  # noqa: S106  (not a secret)
            expires_at="2099-01-01T00:00:00Z",
        )
        self.theirs = self.internship("COMPLETED", self.other_student, self.other_professor)
        make_entry(self.theirs)
        self.browser = Browser()
        self.tokens = self.tokens_for(self.student, self.browser)
        self.path = f"/api/users/{self.student.id}/erase"

    def erase(self, email=None, status=204):
        body = {"confirmEmail": email or self.student.email}
        return self.ok(self.admin, "POST", self.path, body, status)

    def counts(self):
        return tuple(
            model.objects.count()
            for model in (
                User,
                StudentProfile,
                Internship,
                RegisterEntry,
                Feedback,
                Notification,
                Proposal,
                PendingRegistration,
            )
        )

    def test_nothing_about_the_student_is_left(self):
        users = User.objects.count()
        with self.assertLogs("tirocinio.services.admin", "WARNING") as logs:
            self.erase(" S1@Studenti.Unisa.IT ")
        self.assertNotIn("s1@", "".join(logs.output).lower())
        self.assertEqual(self.counts(), (users - 1, 1, 1, 1, 0, 0, 0, 0))
        self.assertTrue(Internship.objects.filter(pk=self.theirs.pk).exists())
        self.assertFalse(LoginSession.objects.filter(user_id=self.student.id).exists())
        self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 401)
        self.assertEqual(self.refresh(self.tokens["refresh_token"]).status_code, 400)
        self.assertEqual(Browser().sign_in(self.student.email, PASSWORD).status_code, 401)
        self.assertEqual(self.ok(self.professor, "GET", "/api/students")["total"], 0)
        self.refused(
            self.admin,
            "POST",
            self.path,
            404,
            "NOT_FOUND",
            {"confirmEmail": self.student.email},
        )
        make_student(self.student.email, "0512100001")  # Email and number are free again.

    def rows(self):
        """Every row of every table, as lowercase text."""
        found = []
        with connection.cursor() as cursor:
            for table in connection.introspection.table_names(cursor):
                cursor.execute(f'SELECT * FROM "{table}"')  # noqa: S608  (names of the schema)
                found += [(table, str(row).lower()) for row in cursor.fetchall()]
        return found

    def test_no_trace_in_the_database_nor_in_the_logs(self):
        student = make_student(
            "zelinda.q@studenti.unisa.it",
            "0777123456",
            self.professor,
            first_name="Zelinda",
            last_name="Quarantotto",
        )
        base = f"/api/users/{student.id}"
        self.ok(self.admin, "PUT", base + "/student-number", {"studentNumber": "0777999999"})
        running = self.internship("ACTIVE", student)
        make_entry(running)
        self.ok(self.admin, "POST", f"/api/internships/{running.id}/interrupt", {"reason": "x"})
        self.tokens_for(student, Browser())
        self.ok(None, "POST", "/api/auth/password-reset/request", {"email": student.email}, 202)
        traces = (
            "zelinda",
            "quarantotto",
            student.email,
            "0777999999",
            str(student.id),
            student.id.hex,
            str(running.id),
            running.id.hex,
        )
        before = str(self.rows())
        for trace in ("zelinda", student.email, "0777999999", student.id.hex, running.id.hex):
            self.assertIn(trace, before)  # The control: the search does find them.

        with self.assertLogs(level="DEBUG") as logs:
            self.ok(self.admin, "POST", base + "/erase", {"confirmEmail": student.email}, 204)

        rows = self.rows()
        for trace in (*traces, "0777123456"):
            with self.subTest(trace=trace):
                self.assertEqual([table for table, row in rows if trace in row], [])
                self.assertNotIn(trace, "\n".join(logs.output).lower())

    def test_all_or_nothing(self):
        before = self.counts()
        with (
            mock.patch("tirocinio.models.User.delete", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.erase(status=500)
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 200)

    def test_refused(self):
        before = self.counts()
        self.assertEqual(self.erase("s2@studenti.unisa.it", 422)["code"], "CONFIRMATION_MISMATCH")
        self.refused(
            self.admin,
            "POST",
            f"/api/users/{self.professor.id}/erase",
            409,
            "NOT_A_STUDENT",
            {"confirmEmail": self.professor.email},
        )
        Internship.objects.filter(pk=self.past.pk).update(status="ACTIVE")
        self.assertEqual(self.erase(status=409)["code"], "STUDENT_HAS_ACTIVE_INTERNSHIP")
        self.assertEqual(self.counts(), before)


class UndoneActionTests(WorldTestCase):
    """A step that fails leaves everything as it was, and sends no email."""

    def state(self):
        return [
            list(model.objects.order_by("pk").values()) for model in (User, Company, OneTimeToken)
        ]

    def assert_undone(self, method, path, body=None):
        self.bearer(self.admin)
        before = self.state()
        sent = len(mail.outbox)
        with (
            mock.patch.object(OneTimeToken.objects, "create", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.ok(self.admin, method, path, body, 500)
        self.assertEqual(self.state(), before)
        self.assertEqual(len(mail.outbox), sent)

    def test_invitation_and_new_company(self):
        person = {"email": "new@unisa.it", "firstName": "A", "lastName": "B"}
        self.assert_undone("POST", "/api/users/invitations", person | {"role": "PROFESSOR"})
        company = {"name": "Nuova", "vatNumber": "IT777", "delegate": person}
        self.assert_undone("POST", "/api/companies", company)

    def test_a_failed_resend_keeps_the_old_link(self):
        person = {"email": "new@unisa.it", "firstName": "A", "lastName": "B", "role": "ADMIN"}
        made = self.ok(self.admin, "POST", "/api/users/invitations", person, 201)
        link = token_in_the_last_email()
        self.assert_undone("POST", f"/api/users/{made['id']}/invitation")
        self.ok(None, "POST", "/api/invitations/lookup", {"token": link})

    def test_reactivation(self):
        user = make_user("off@unisa.it", Role.PROFESSOR, status="DISABLED")
        self.assert_undone("POST", f"/api/users/{user.id}/reactivate")


class StudentNumberAndListTests(WorldTestCase):
    def test_correction(self):
        path = f"/api/users/{self.student.id}/student-number"
        made = self.ok(self.admin, "PUT", path, {"studentNumber": " 0599 "})
        self.assertEqual(made["studentNumber"], "0599")
        self.ok(self.admin, "PUT", path, {"studentNumber": "0599"})
        self.refused(
            self.admin,
            "PUT",
            path,
            409,
            "STUDENT_NUMBER_TAKEN",
            {"studentNumber": "0512100002"},
            field="studentNumber",
        )
        for value in ("", "x" * 21):
            self.refused(self.admin, "PUT", path, 422, "VALIDATION_ERROR", {"studentNumber": value})
        other = f"/api/users/{self.professor.id}/student-number"
        self.refused(self.admin, "PUT", other, 404, "NOT_FOUND", {"studentNumber": "1"})

    def test_the_list_of_users(self):
        found = self.ok(self.admin, "GET", "/api/users?role=STUDENT")
        self.assertEqual(found["total"], 2)
        self.assertEqual({u["studentNumber"] for u in found["items"]}, {"0512100001", "0512100002"})
        self.assertNotIn("password", found["items"][0])
        by_email = self.ok(self.admin, "GET", "/api/users?q=PROF2")
        self.assertEqual([u["email"] for u in by_email["items"]], ["prof2@unisa.it"])
        ordered = self.ok(self.admin, "GET", "/api/users?sort=email,desc&size=2&page=0")
        self.assertEqual(
            [u["email"] for u in ordered["items"]], ["s2@studenti.unisa.it", "s1@studenti.unisa.it"]
        )


class PasswordChangeTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.device = Browser()
        self.tokens = self.tokens_for(self.user, self.device)
        self.other_tokens = self.tokens_for(self.user, Browser())

    def change(self, current=PASSWORD, new=NEW_PASSWORD, token=None):
        headers = {
            "authorization": f"Bearer {token or self.tokens['access_token']}",
            "content-type": "application/json",
        }
        body = f'{{"currentPassword": "{current}", "newPassword": "{new}"}}'.encode()
        return self.device.request("POST", "/api/me/password", body, headers)

    def test_every_session_ends_and_a_new_cookie_arrives(self):
        cookie = dict((k, v.value) for k, v in self.device.cookies.items())
        response = self.change()
        self.assertEqual(response.status_code, 204, response.content)
        self.assertNotEqual({k: v.value for k, v in self.device.cookies.items()}, cookie)
        for tokens in (self.tokens, self.other_tokens):
            self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
            self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        code, verifier = self.code_from_session(self.device)  # Without password.
        self.assertEqual(self.exchange(code, verifier).status_code, 200)
        self.assertEqual(Browser().sign_in(self.user.email, PASSWORD).status_code, 401)
        self.assertEqual(Browser().sign_in(self.user.email, NEW_PASSWORD).status_code, 200)

    def test_refusals_change_nothing(self):
        self.assert_problem(self.change("wrong-password"), 422, "WRONG_PASSWORD")
        for new in ("short", "password", "x" * 129):
            with self.subTest(new=new[:10]):
                response = self.change(new=new)
                self.assert_problem(response, 422, "VALIDATION_ERROR")
                self.assertEqual(response.json()["errors"][0]["field"], "newPassword")
        self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 200)

    def test_five_attempts_every_15_minutes(self):
        for _ in range(5):
            self.assert_problem(self.change("wrong-password"), 422, "WRONG_PASSWORD")
        response = self.change()
        self.assert_problem(response, 429, "TOO_MANY_REQUESTS")
        self.assertEqual(response["Retry-After"], "900")
