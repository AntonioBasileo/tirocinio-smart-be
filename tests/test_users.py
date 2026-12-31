"""Creation of the accounts, deactivation with hand over, erasure of a student and change of
password."""

import json
import secrets
from unittest import mock
from uuid import uuid4

from django.db import IntegrityError

from tests.browser import Browser
from tests.support import PASSWORD, make_user
from tests.world import (
    ApiTestCase,
    WorldTestCase,
    database_rows,
    make_entry,
    make_student,
)
from tirocinio.models import (
    Company,
    Feedback,
    Internship,
    LoginSession,
    Notification,
    Proposal,
    RegisterEntry,
    Role,
    StudentProfile,
    User,
)
from tirocinio.services import admin as admin_services

NEW_PASSWORD = secrets.token_urlsafe(16)


def person(email="new@unisa.it", role="PROFESSOR", **fields):
    return {"email": email, "firstName": "Anna", "lastName": "Neri", "role": role} | fields


def student(email="new@studenti.unisa.it", **fields):
    return (
        person(email, "STUDENT")
        | {
            "studentNumber": "0512100009",
            "degreeLevel": "MASTER",
            "hardSkills": [" Java ", "java", ""],
            "softSkills": [],
        }
        | fields
    )


def company_body(email="boss@acme.test", vat="it 123", **fields):
    delegate = {"email": email, "firstName": "Luca", "lastName": "Capo"}
    return {"name": "Nuova", "vatNumber": vat, "delegate": delegate} | fields


class CreationTestCase(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user("admin@unisa.it", Role.ADMIN)

    def counts(self):
        return User.objects.count(), StudentProfile.objects.count(), Company.objects.count()

    def create(self, body, status=201, path="/api/users"):
        return self.ok(self.admin, "POST", path, body, status)

    def assert_nothing_created(self, body, status, code, field=None, path="/api/users"):
        before = self.counts()
        response = self.refused(self.admin, "POST", path, status, code, body, field=field)
        self.assertEqual(self.counts(), before)
        self.assertNotIn(b"temporaryPassword", response.content)

    def first_access(self, made):
        """The temporary password gives no access until it is replaced."""
        email, temporary = made["user"]["email"], made["temporaryPassword"]
        response = Browser().sign_in(email, temporary)
        self.assert_problem(response, 403, "PASSWORD_CHANGE_REQUIRED")
        body = {"email": email, "temporaryPassword": temporary, "newPassword": NEW_PASSWORD}
        response = self.call(None, "POST", "/api/auth/first-password", body)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


class NewUserTests(CreationTestCase):
    def test_a_professor_and_an_administrator(self):
        for role in ("PROFESSOR", "ADMIN"):
            with self.subTest(role=role):
                made = self.create(person(f" New.{role}@Unisa.IT ", role))
                user = made["user"]
                self.assertEqual(
                    (user["email"], user["role"], user["status"], user["mustChangePassword"]),
                    (f"new.{role.lower()}@unisa.it", role, "ACTIVE", True),
                )
                self.assertEqual(len(made["temporaryPassword"]), 16)
                self.assertEqual(user["temporaryPasswordExpiresAt"], made["expiresAt"])
                self.assertIsNone(user["studentNumber"])
                self.assertEqual(self.first_access(made)["role"], role)

    def test_a_student_comes_with_the_profile(self):
        professor = make_user("prof@unisa.it", Role.PROFESSOR)
        for index, professor_id in enumerate((None, str(professor.id))):
            with self.subTest(professor=professor_id):
                made = self.create(
                    student(
                        f"N{index}@Studenti.Unisa.it",
                        studentNumber=f" 05{index} ",
                        professorId=professor_id,
                    )
                )
                self.assertEqual(made["user"]["studentNumber"], f"05{index}")
                profile = StudentProfile.objects.get(user_id=made["user"]["id"])
                self.assertEqual(
                    (profile.degree_level, profile.hard_skills, str(profile.professor_id)),
                    ("MASTER", ["Java"], str(professor_id)),
                )
                self.assertEqual(self.first_access(made)["role"], "STUDENT")

    def test_passwords_are_different_and_the_list_shows_the_state(self):
        first, second = self.create(person("a@unisa.it")), self.create(person("b@unisa.it"))
        self.assertNotEqual(first["temporaryPassword"], second["temporaryPassword"])
        listed = self.ok(self.admin, "GET", "/api/users?q=a@unisa.it")["items"][0]
        self.assertEqual(
            (listed["mustChangePassword"], listed["temporaryPasswordExpiresAt"]),
            (True, first["expiresAt"]),
        )

    def test_the_role_decides_the_fields(self):
        for body, field in (
            (person(role="COMPANY"), "role"),
            (person(role="ROOT"), "role"),
            ({"email": "new@unisa.it", "firstName": "a", "lastName": "b"}, "role"),
            (person(studentNumber="1"), "studentNumber"),
            (person(password=NEW_PASSWORD), "password"),
            (person(status="DISABLED"), "status"),
            (person(firstName=" "), "firstName"),
            (person(lastName="x" * 101), "lastName"),
            (person("not an email"), "email"),
            (student("new@unisa.it"), "email"),
            (student("new@studenti.unisa.it.example.com"), "email"),
            (student("new@sub.studenti.unisa.it"), "email"),
            (student(studentNumber="x" * 21), "studentNumber"),
            (student(studentNumber=" "), "studentNumber"),
            (student(degreeLevel="PHD"), "degreeLevel"),
            (student(professorId="x"), "professorId"),
        ):
            with self.subTest(body=body):
                self.assert_nothing_created(body, 422, "VALIDATION_ERROR", field)
        without_number = student()
        del without_number["studentNumber"]
        self.assert_nothing_created(without_number, 422, "VALIDATION_ERROR", "studentNumber")

    def test_the_limits_of_the_skills(self):
        self.assert_nothing_created(student(hardSkills=["x" * 51]), 422, "SKILL_TOO_LONG")
        many = [str(i) for i in range(31)]
        self.assert_nothing_created(student(softSkills=many), 422, "TOO_MANY_SKILLS")

    def test_only_an_active_professor_can_follow(self):
        off = make_user("off@unisa.it", Role.PROFESSOR, status="DISABLED")
        other = make_student("s@studenti.unisa.it", "1")
        for professor_id in (off.id, other.id, self.admin.id, uuid4()):
            with self.subTest(professor=professor_id):
                body = student(professorId=str(professor_id))
                self.assert_nothing_created(body, 422, "VALIDATION_ERROR", "professorId")

    def test_email_and_student_number_already_used(self):
        self.create(student())
        for body, code, field in (
            (person("ADMIN@unisa.it"), "EMAIL_ALREADY_USED", "email"),
            (student("NEW@studenti.unisa.it", studentNumber="2"), "EMAIL_ALREADY_USED", "email"),
            (student("other@studenti.unisa.it"), "STUDENT_NUMBER_TAKEN", "studentNumber"),
        ):
            with self.subTest(code=code, body=body["email"]):
                self.assert_nothing_created(body, 409, code, field)

    def test_taken_meanwhile(self):
        self.create(student())
        with mock.patch.object(admin_services, "_number_taken", return_value=False):
            self.assert_nothing_created(
                student("other@studenti.unisa.it"), 409, "STUDENT_NUMBER_TAKEN", "studentNumber"
            )
        with mock.patch.object(User.objects, "create_user", side_effect=IntegrityError):
            self.assert_nothing_created(person("race@unisa.it"), 409, "EMAIL_ALREADY_USED", "email")

    def test_a_failure_at_the_last_step_leaves_no_half_user(self):
        before = self.counts()
        with (
            mock.patch(
                "tirocinio.services.common.temporary_passwords.issue", side_effect=RuntimeError
            ),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.create(student(), 500)
            self.create(company_body(), 500, "/api/companies")
        self.assertEqual(self.counts(), before)

    def test_only_the_administrator(self):
        professor = make_user("prof@unisa.it", Role.PROFESSOR)
        self.refused(professor, "POST", "/api/users", 403, "FORBIDDEN", person())
        self.assert_problem(self.call(None, "POST", "/api/users", person()), 401, "UNAUTHENTICATED")


class NewCompanyTests(CreationTestCase):
    def test_company_and_delegate(self):
        made = self.create(company_body(city="  ", website=None), path="/api/companies")
        company = made["company"]
        self.assertEqual(
            (company["vatNumber"], company["agreementStatus"], company["city"], company["website"]),
            ("IT123", "ACTIVE", None, None),
        )
        delegate = company["delegate"]
        self.assertEqual(
            (delegate["role"], delegate["status"], delegate["mustChangePassword"]),
            ("COMPANY", "ACTIVE", True),
        )
        self.assertEqual(delegate["companyId"], company["id"])
        signed_in = self.first_access(made | {"user": delegate})
        self.assertEqual(signed_in["companyId"], company["id"])

    def test_duplicates_create_nothing(self):
        self.create(company_body(), path="/api/companies")
        for body, code, field in (
            (company_body("x@acme.test", " IT1 23 "), "VAT_NUMBER_ALREADY_USED", "vatNumber"),
            (company_body("BOSS@acme.test", "IT999"), "EMAIL_ALREADY_USED", "email"),
            (company_body("Admin@unisa.it", "IT998"), "EMAIL_ALREADY_USED", "email"),
        ):
            with self.subTest(code=code):
                self.assert_nothing_created(body, 409, code, field, path="/api/companies")

    def test_website_and_extra_fields(self):
        for body, field in (
            (company_body(website="javascript:alert(1)"), "website"),
            (company_body(website="ftp://a.test"), "website"),
            (company_body(agreementStatus="INACTIVE"), "agreementStatus"),
        ):
            with self.subTest(body=body):
                self.assert_nothing_created(
                    body, 422, "VALIDATION_ERROR", field, path="/api/companies"
                )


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
        off = make_user("off@unisa.it", Role.PROFESSOR, status="DISABLED")
        for bad in (self.professor, self.admin, off, self.student):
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
        temporary = self.reactivate(self.professor)["temporaryPassword"]
        body = {"email": self.professor.email, "temporaryPassword": temporary}
        body["newPassword"] = NEW_PASSWORD
        browser = Browser()
        response = browser.post("/api/auth/first-password", json.dumps(body))
        self.assertEqual(response.status_code, 200, response.content)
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

    def test_reactivation_of_the_active_is_refused(self):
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
            )
        )

    def test_nothing_about_the_student_is_left(self):
        users = User.objects.count()
        with self.assertLogs("tirocinio.services.admin", "WARNING") as logs:
            self.erase(" S1@Studenti.Unisa.IT ")
        self.assertNotIn("s1@", "".join(logs.output).lower())
        self.assertEqual(self.counts(), (users - 1, 1, 1, 1, 0, 0, 0))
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
        self.ok(self.admin, "POST", base + "/temporary-password")  # Leaves a notification.
        Browser().sign_in(student.email, "wrong")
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
        before = str(database_rows()).lower()
        for trace in ("zelinda", student.email, "0777999999", student.id.hex, running.id.hex):
            self.assertIn(trace, before)  # The control: the search does find them.

        with self.assertLogs(level="DEBUG") as logs:
            self.ok(self.admin, "POST", base + "/erase", {"confirmEmail": student.email}, 204)

        rows = [(table, row.lower()) for table, row in database_rows()]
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
    """A step that fails after the password has changed leaves everything as it was."""

    def state(self):
        models = (User, Company, StudentProfile, Internship, Notification)
        return [list(model.objects.order_by("pk").values()) for model in models]

    def assert_undone(self, method, path, body=None, target="managed_users"):
        self.bearer(self.admin)
        before = self.state()
        with (
            mock.patch.object(admin_services, target, side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.ok(self.admin, method, path, body, 500)
        self.assertEqual(self.state(), before)

    def test_creations(self):
        self.assert_undone("POST", "/api/users", person())
        self.assert_undone("POST", "/api/users", student())
        with (
            mock.patch.object(Company.objects, "create", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            before = self.state()
            self.ok(self.admin, "POST", "/api/companies", company_body(), 500)
        self.assertEqual(self.state(), before)

    def test_a_new_temporary_password_and_a_reactivation(self):
        tokens = self.tokens_for(self.professor, Browser())
        self.assert_undone("POST", f"/api/users/{self.professor.id}/temporary-password")
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
        self.assertEqual(Browser().sign_in(self.professor.email, PASSWORD).status_code, 200)
        off = make_user("off@unisa.it", Role.PROFESSOR, status="DISABLED")
        self.assert_undone("POST", f"/api/users/{off.id}/reactivate")

    def test_a_deactivation_and_a_new_delegate(self):
        self.internship("ACTIVE")
        body = {"replacementProfessorId": str(self.other_professor.id)}
        self.assert_undone("POST", f"/api/users/{self.professor.id}/deactivate", body)
        delegate = company_body()["delegate"]
        path = f"/api/companies/{self.company.id}/delegate"
        self.assert_undone("PUT", path, delegate, "companies")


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
