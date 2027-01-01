"""Creation of the accounts, deactivation with hand over, erasure of a trainee and change of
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
    make_trainee,
)
from tirocinio_smart.models import (
    Feedback,
    HostOrganization,
    Internship,
    LoginSession,
    Notification,
    Proposal,
    RegisterEntry,
    Role,
    TraineeProfile,
    User,
)
from tirocinio_smart.services import admin as admin_services

NEW_PASSWORD = secrets.token_urlsafe(16)


def person(email="new@ente.test", role="PROMOTER_TUTOR", **fields):
    return {"email": email, "firstName": "Anna", "lastName": "Neri", "role": role} | fields


def trainee(email="new@studenti.ente.test", **fields):
    return (
        person(email, "TRAINEE")
        | {
            "traineeCode": "0512100009",
            "hardSkills": [" Java ", "java", ""],
            "softSkills": [],
        }
        | fields
    )


def host_organization_body(email="boss@acme.test", vat="it 123", **fields):
    host_tutor = {"email": email, "firstName": "Luca", "lastName": "Capo"}
    return {"name": "Nuova", "vatNumber": vat, "tutor": host_tutor} | fields


class CreationTestCase(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_user("admin@ente.test", Role.ADMIN)

    def counts(self):
        return (
            User.objects.count(),
            TraineeProfile.objects.count(),
            HostOrganization.objects.count(),
        )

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
    def test_a_promoter_tutor_and_an_administrator(self):
        for role in ("PROMOTER_TUTOR", "ADMIN"):
            with self.subTest(role=role):
                made = self.create(person(f" New.{role}@Ente.Test ", role))
                user = made["user"]
                self.assertEqual(
                    (user["email"], user["role"], user["status"], user["mustChangePassword"]),
                    (f"new.{role.lower()}@ente.test", role, "ACTIVE", True),
                )
                self.assertEqual(len(made["temporaryPassword"]), 16)
                self.assertEqual(user["temporaryPasswordExpiresAt"], made["expiresAt"])
                self.assertIsNone(user["traineeCode"])
                self.assertEqual(self.first_access(made)["role"], role)

    def test_a_trainee_comes_with_the_profile(self):
        promoter_tutor = make_user("prof@ente.test", Role.PROMOTER_TUTOR)
        for index, promoter_tutor_id in enumerate((None, str(promoter_tutor.id))):
            with self.subTest(promoter_tutor=promoter_tutor_id):
                made = self.create(
                    trainee(
                        f"N{index}@Studenti.Ente.Test",
                        traineeCode=f" 05{index} ",
                        promoterTutorId=promoter_tutor_id,
                    )
                )
                self.assertEqual(made["user"]["traineeCode"], f"05{index}")
                profile = TraineeProfile.objects.get(user_id=made["user"]["id"])
                self.assertEqual(
                    (profile.hard_skills, str(profile.promoter_tutor_id)),
                    (["Java"], str(promoter_tutor_id)),
                )
                self.assertEqual(self.first_access(made)["role"], "TRAINEE")

    def test_passwords_are_different_and_the_list_shows_the_state(self):
        first, second = self.create(person("a@ente.test")), self.create(person("b@ente.test"))
        self.assertNotEqual(first["temporaryPassword"], second["temporaryPassword"])
        listed = self.ok(self.admin, "GET", "/api/users?q=a@ente.test")["items"][0]
        self.assertEqual(
            (listed["mustChangePassword"], listed["temporaryPasswordExpiresAt"]),
            (True, first["expiresAt"]),
        )

    def test_the_role_decides_the_fields(self):
        for body, field in (
            (person(role="HOST_TUTOR"), "role"),
            (person(role="ROOT"), "role"),
            ({"email": "new@ente.test", "firstName": "a", "lastName": "b"}, "role"),
            (person(traineeCode="1"), "traineeCode"),
            (person(password=NEW_PASSWORD), "password"),
            (person(status="DISABLED"), "status"),
            (person(firstName=" "), "firstName"),
            (person(lastName="x" * 101), "lastName"),
            (person("not an email"), "email"),
            (trainee(traineeCode="x" * 21), "traineeCode"),
            (trainee(degreeLevel="BACHELOR"), "degreeLevel"),
            (trainee(promoterTutorId="x"), "promoterTutorId"),
        ):
            with self.subTest(body=body):
                self.assert_nothing_created(body, 422, "VALIDATION_ERROR", field)

    def test_the_limits_of_the_skills(self):
        self.assert_nothing_created(trainee(hardSkills=["x" * 51]), 422, "SKILL_TOO_LONG")
        many = [str(i) for i in range(31)]
        self.assert_nothing_created(trainee(softSkills=many), 422, "TOO_MANY_SKILLS")

    def test_only_an_active_promoter_tutor_can_follow(self):
        off = make_user("off@ente.test", Role.PROMOTER_TUTOR, status="DISABLED")
        other = make_trainee("s@studenti.ente.test", "1")
        for promoter_tutor_id in (off.id, other.id, self.admin.id, uuid4()):
            with self.subTest(promoter_tutor=promoter_tutor_id):
                body = trainee(promoterTutorId=str(promoter_tutor_id))
                self.assert_nothing_created(body, 422, "VALIDATION_ERROR", "promoterTutorId")

    def test_email_and_trainee_code_already_used(self):
        self.create(trainee())
        for body, code, field in (
            (person("ADMIN@ente.test"), "EMAIL_ALREADY_USED", "email"),
            (trainee("NEW@studenti.ente.test", traineeCode="2"), "EMAIL_ALREADY_USED", "email"),
            (trainee("other@studenti.ente.test"), "TRAINEE_CODE_TAKEN", "traineeCode"),
        ):
            with self.subTest(code=code, body=body["email"]):
                self.assert_nothing_created(body, 409, code, field)

    def test_taken_meanwhile(self):
        self.create(trainee())
        with mock.patch.object(admin_services, "_number_taken", return_value=False):
            self.assert_nothing_created(
                trainee("other@studenti.ente.test"), 409, "TRAINEE_CODE_TAKEN", "traineeCode"
            )
        with mock.patch.object(User.objects, "create_user", side_effect=IntegrityError):
            self.assert_nothing_created(
                person("race@ente.test"), 409, "EMAIL_ALREADY_USED", "email"
            )

    def test_a_failure_at_the_last_step_leaves_no_half_user(self):
        before = self.counts()
        with (
            mock.patch(
                "tirocinio_smart.services.common.temporary_passwords.issue",
                side_effect=RuntimeError,
            ),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.create(trainee(), 500)
            self.create(host_organization_body(), 500, "/api/host-organizations")
        self.assertEqual(self.counts(), before)

    def test_only_the_administrator(self):
        promoter_tutor = make_user("prof@ente.test", Role.PROMOTER_TUTOR)
        self.refused(promoter_tutor, "POST", "/api/users", 403, "FORBIDDEN", person())
        self.assert_problem(self.call(None, "POST", "/api/users", person()), 401, "UNAUTHENTICATED")


class NewHostOrganizationTests(CreationTestCase):
    def test_host_organization_and_host_tutor(self):
        made = self.create(
            host_organization_body(city="  ", website=None), path="/api/host-organizations"
        )
        host_organization = made["hostOrganization"]
        self.assertEqual(
            (
                host_organization["vatNumber"],
                host_organization["agreementStatus"],
                host_organization["city"],
                host_organization["website"],
            ),
            ("IT123", "ACTIVE", None, None),
        )
        tutors = f"/api/host-organizations/{host_organization['id']}/tutors"
        (host_tutor,) = self.ok(self.admin, "GET", tutors)
        self.assertEqual(
            (host_tutor["role"], host_tutor["status"], host_tutor["mustChangePassword"]),
            ("HOST_TUTOR", "ACTIVE", True),
        )
        self.assertEqual(host_tutor["hostOrganizationId"], host_organization["id"])
        signed_in = self.first_access(made | {"user": host_tutor})
        self.assertEqual(signed_in["hostOrganizationId"], host_organization["id"])

    def test_duplicates_create_nothing(self):
        self.create(host_organization_body(), path="/api/host-organizations")
        for body, code, field in (
            (
                host_organization_body("x@acme.test", " IT1 23 "),
                "VAT_NUMBER_ALREADY_USED",
                "vatNumber",
            ),
            (host_organization_body("BOSS@acme.test", "IT999"), "EMAIL_ALREADY_USED", "email"),
            (host_organization_body("Admin@ente.test", "IT998"), "EMAIL_ALREADY_USED", "email"),
        ):
            with self.subTest(code=code):
                self.assert_nothing_created(body, 409, code, field, path="/api/host-organizations")

    def test_website_and_extra_fields(self):
        for body, field in (
            (host_organization_body(website="javascript:alert(1)"), "website"),
            (host_organization_body(website="ftp://a.test"), "website"),
            (host_organization_body(agreementStatus="INACTIVE"), "agreementStatus"),
        ):
            with self.subTest(body=body):
                self.assert_nothing_created(
                    body, 422, "VALIDATION_ERROR", field, path="/api/host-organizations"
                )


class DeactivationTests(WorldTestCase):
    def deactivate(self, user, replacement=None, status=200):
        body = {"replacementPromoterTutorId": str(replacement.id)} if replacement else {}
        return self.ok(self.admin, "POST", f"/api/users/{user.id}/deactivate", body, status)

    def reactivate(self, user, status=200):
        return self.ok(self.admin, "POST", f"/api/users/{user.id}/reactivate", status=status)

    def test_only_who_may_be_deactivated(self):
        for user, code in (
            (self.admin, "CANNOT_DEACTIVATE_SELF"),
            (self.trainee, "TRAINEE_MUST_BE_ERASED"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.deactivate(user, status=409)["code"], code)
        self.assertEqual(User.objects.filter(status="DISABLED").count(), 0)

    def test_a_replacement_is_needed_and_must_be_another_active_promoter_tutor(self):
        self.assertEqual(
            self.deactivate(self.promoter_tutor, status=409)["code"],
            "REPLACEMENT_PROMOTER_TUTOR_REQUIRED",
        )
        off = make_user("off@ente.test", Role.PROMOTER_TUTOR, status="DISABLED")
        for bad in (self.promoter_tutor, self.admin, off, self.trainee):
            with self.subTest(replacement=bad.email):
                body = self.deactivate(self.promoter_tutor, bad, 422)
                self.assertEqual(body["errors"][0]["field"], "replacementPromoterTutorId")
        self.promoter_tutor.refresh_from_db()
        self.assertEqual(self.promoter_tutor.status, "ACTIVE")

    def test_trainees_and_open_internships_pass_to_the_replacement(self):
        third = make_trainee("s3@studenti.ente.test", "0512100003", self.promoter_tutor)
        fourth = make_trainee("s4@studenti.ente.test", "0512100004", self.promoter_tutor)
        waiting = self.internship("PENDING_HOST")
        running = self.internship("ACTIVE", third)
        done = self.internship("COMPLETED", fourth)
        entry = make_entry(running)
        Feedback.objects.create(internship=running, author=self.host_tutor, text="ok")
        Proposal.objects.create(
            trainee=self.trainee, promoter_tutor=self.promoter_tutor, offer=self.offer
        )
        former = self.bearer(self.promoter_tutor)

        made = self.deactivate(self.promoter_tutor, self.other_promoter_tutor)
        self.assertEqual(made["status"], "DISABLED")

        self.assertEqual(Browser().get("/api/me", former).status_code, 401)
        self.assertEqual(Browser().sign_in(self.promoter_tutor.email, PASSWORD).status_code, 401)
        followed = TraineeProfile.objects.filter(promoter_tutor=self.other_promoter_tutor).count()
        self.assertEqual(followed, 4)
        for internship, promoter_tutor in (
            (waiting, self.other_promoter_tutor),
            (running, self.other_promoter_tutor),
            (done, self.promoter_tutor),  # History stays.
        ):
            internship.refresh_from_db()
            self.assertEqual(internship.promoter_tutor_id, promoter_tutor.pk, internship.status)
        for internship in (waiting, running, done):
            self.ok(self.other_promoter_tutor, "GET", f"/api/internships/{internship.id}")
        register = f"/api/internships/{running.id}/register"
        self.assertEqual(
            self.ok(self.other_promoter_tutor, "GET", register)["entries"][0]["id"], str(entry.id)
        )
        feedback = f"/api/internships/{running.id}/feedback"
        self.assertEqual(len(self.ok(self.other_promoter_tutor, "GET", feedback)), 1)
        approve = f"/api/internships/{waiting.id}/approve"
        self.ok(self.host_tutor, "POST", approve)
        self.ok(self.other_promoter_tutor, "POST", approve)

        # Again changes nothing, and reactivating does not give the trainees back.
        self.deactivate(self.promoter_tutor)
        temporary = self.reactivate(self.promoter_tutor)["temporaryPassword"]
        body = {"email": self.promoter_tutor.email, "temporaryPassword": temporary}
        body["newPassword"] = NEW_PASSWORD
        browser = Browser()
        response = browser.post("/api/auth/first-password", json.dumps(body))
        self.assertEqual(response.status_code, 200, response.content)
        tokens = self.exchange(*self.code_from_session(browser)).json()
        self._bearers[self.promoter_tutor.pk] = {
            "authorization": f"Bearer {tokens['access_token']}"
        }
        self.assertEqual(self.ok(self.promoter_tutor, "GET", "/api/trainees")["total"], 0)
        for internship in (waiting, running, done):
            path = f"/api/internships/{internship.id}"
            self.refused(self.promoter_tutor, "GET", path, 404, "NOT_FOUND")
        # What the promoter_tutor had sent stays visible to the promoter_tutor.
        self.assertEqual(len(self.ok(self.promoter_tutor, "GET", "/api/proposals")), 1)

    def test_all_or_nothing(self):
        waiting = self.internship("PENDING_HOST")
        with (
            mock.patch(
                "tirocinio_smart.services.common.accounts.sign_out_everywhere",
                side_effect=RuntimeError,
            ),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.deactivate(self.promoter_tutor, self.other_promoter_tutor, 500)
        waiting.refresh_from_db()
        self.promoter_tutor.refresh_from_db()
        self.assertEqual(
            (waiting.promoter_tutor_id, self.promoter_tutor.status),
            (self.promoter_tutor.pk, "ACTIVE"),
        )
        self.assertEqual(
            TraineeProfile.objects.filter(promoter_tutor=self.promoter_tutor).count(), 1
        )

    def test_without_trainees_no_replacement_and_administrators(self):
        lonely = make_user("lonely@ente.test", Role.PROMOTER_TUTOR)
        self.assertEqual(self.deactivate(lonely)["status"], "DISABLED")
        second = make_user("admin2@ente.test", Role.ADMIN)
        self.bearer(second)
        self.assertEqual(self.deactivate(second)["status"], "DISABLED")
        self.assertEqual(self.call(second, "GET", "/api/users").status_code, 401)

    def test_reactivation_of_the_active_is_refused(self):
        self.assertEqual(self.reactivate(self.promoter_tutor, 409)["code"], "USER_NOT_DEACTIVATED")


class ErasureTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.past = self.internship("COMPLETED")
        make_entry(self.past)
        Feedback.objects.create(internship=self.past, author=self.host_tutor, text="ok")
        Notification.objects.create(user=self.trainee, type="HOURS_REACHED", internship=self.past)
        self.internship("PENDING_HOST")
        Proposal.objects.create(
            trainee=self.trainee, promoter_tutor=self.promoter_tutor, offer=self.offer
        )
        self.theirs = self.internship("COMPLETED", self.other_trainee, self.other_promoter_tutor)
        make_entry(self.theirs)
        self.browser = Browser()
        self.tokens = self.tokens_for(self.trainee, self.browser)
        self.path = f"/api/users/{self.trainee.id}/erase"

    def erase(self, email=None, status=204):
        body = {"confirmEmail": email or self.trainee.email}
        return self.ok(self.admin, "POST", self.path, body, status)

    def counts(self):
        return tuple(
            model.objects.count()
            for model in (
                User,
                TraineeProfile,
                Internship,
                RegisterEntry,
                Feedback,
                Notification,
                Proposal,
            )
        )

    def test_nothing_about_the_trainee_is_left(self):
        users = User.objects.count()
        with self.assertLogs("tirocinio_smart.services.admin", "WARNING") as logs:
            self.erase(" S1@Studenti.Ente.Test ")
        self.assertNotIn("s1@", "".join(logs.output).lower())
        self.assertEqual(self.counts(), (users - 1, 1, 1, 1, 0, 0, 0))
        self.assertTrue(Internship.objects.filter(pk=self.theirs.pk).exists())
        self.assertFalse(LoginSession.objects.filter(user_id=self.trainee.id).exists())
        self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 401)
        self.assertEqual(self.refresh(self.tokens["refresh_token"]).status_code, 400)
        self.assertEqual(Browser().sign_in(self.trainee.email, PASSWORD).status_code, 401)
        self.assertEqual(self.ok(self.promoter_tutor, "GET", "/api/trainees")["total"], 0)
        self.refused(
            self.admin,
            "POST",
            self.path,
            404,
            "NOT_FOUND",
            {"confirmEmail": self.trainee.email},
        )
        make_trainee(self.trainee.email, "0512100001")  # Email and number are free again.

    def test_no_trace_in_the_database_nor_in_the_logs(self):
        trainee = make_trainee(
            "zelinda.q@studenti.ente.test",
            "0777123456",
            self.promoter_tutor,
            first_name="Zelinda",
            last_name="Quarantotto",
        )
        base = f"/api/users/{trainee.id}"
        self.ok(self.admin, "PUT", base + "/trainee-code", {"traineeCode": "0777999999"})
        running = self.internship("ACTIVE", trainee)
        make_entry(running)
        self.ok(self.admin, "POST", f"/api/internships/{running.id}/interrupt", {"reason": "x"})
        self.tokens_for(trainee, Browser())
        self.ok(self.admin, "POST", base + "/temporary-password")  # Leaves a notification.
        Browser().sign_in(trainee.email, "wrong")
        traces = (
            "zelinda",
            "quarantotto",
            trainee.email,
            "0777999999",
            str(trainee.id),
            trainee.id.hex,
            str(running.id),
            running.id.hex,
        )
        before = str(database_rows()).lower()
        for trace in ("zelinda", trainee.email, "0777999999", trainee.id.hex, running.id.hex):
            self.assertIn(trace, before)  # The control: the search does find them.

        with self.assertLogs(level="DEBUG") as logs:
            self.ok(self.admin, "POST", base + "/erase", {"confirmEmail": trainee.email}, 204)

        rows = [(table, row.lower()) for table, row in database_rows()]
        for trace in (*traces, "0777123456"):
            with self.subTest(trace=trace):
                self.assertEqual([table for table, row in rows if trace in row], [])
                self.assertNotIn(trace, "\n".join(logs.output).lower())

    def test_all_or_nothing(self):
        before = self.counts()
        with (
            mock.patch("tirocinio_smart.models.User.delete", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.erase(status=500)
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.get_me(self.tokens["access_token"]).status_code, 200)

    def test_refused(self):
        before = self.counts()
        self.assertEqual(self.erase("s2@studenti.ente.test", 422)["code"], "CONFIRMATION_MISMATCH")
        self.refused(
            self.admin,
            "POST",
            f"/api/users/{self.promoter_tutor.id}/erase",
            409,
            "NOT_A_TRAINEE",
            {"confirmEmail": self.promoter_tutor.email},
        )
        Internship.objects.filter(pk=self.past.pk).update(status="ACTIVE")
        self.assertEqual(self.erase(status=409)["code"], "TRAINEE_HAS_ACTIVE_INTERNSHIP")
        self.assertEqual(self.counts(), before)


class UndoneActionTests(WorldTestCase):
    """A step that fails after the password has changed leaves everything as it was."""

    def state(self):
        models = (User, HostOrganization, TraineeProfile, Internship, Notification)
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
        self.assert_undone("POST", "/api/users", trainee())
        with (
            mock.patch.object(HostOrganization.objects, "create", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            before = self.state()
            self.ok(self.admin, "POST", "/api/host-organizations", host_organization_body(), 500)
        self.assertEqual(self.state(), before)

    def test_a_new_temporary_password_and_a_reactivation(self):
        tokens = self.tokens_for(self.promoter_tutor, Browser())
        self.assert_undone("POST", f"/api/users/{self.promoter_tutor.id}/temporary-password")
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
        self.assertEqual(Browser().sign_in(self.promoter_tutor.email, PASSWORD).status_code, 200)
        off = make_user("off@ente.test", Role.PROMOTER_TUTOR, status="DISABLED")
        self.assert_undone("POST", f"/api/users/{off.id}/reactivate")

    def test_a_deactivation_and_a_new_host_tutor(self):
        self.internship("ACTIVE")
        body = {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)}
        self.assert_undone("POST", f"/api/users/{self.promoter_tutor.id}/deactivate", body)
        path = f"/api/host-organizations/{self.host_organization.id}/tutors"
        self.assert_undone("POST", path, host_organization_body()["tutor"])
        colleague = make_user(
            "collega@acme.test", Role.HOST_TUTOR, host_organization=self.host_organization
        )
        body = {"replacementHostTutorId": str(colleague.id)}
        self.assert_undone("POST", f"/api/users/{self.host_tutor.id}/deactivate", body)


class TraineeNumberAndListTests(WorldTestCase):
    def test_correction(self):
        path = f"/api/users/{self.trainee.id}/trainee-code"
        made = self.ok(self.admin, "PUT", path, {"traineeCode": " 0599 "})
        self.assertEqual(made["traineeCode"], "0599")
        self.ok(self.admin, "PUT", path, {"traineeCode": "0599"})
        self.refused(
            self.admin,
            "PUT",
            path,
            409,
            "TRAINEE_CODE_TAKEN",
            {"traineeCode": "0512100002"},
            field="traineeCode",
        )
        for value in ("x" * 21, 5):
            self.refused(self.admin, "PUT", path, 422, "VALIDATION_ERROR", {"traineeCode": value})
        other = f"/api/users/{self.promoter_tutor.id}/trainee-code"
        self.refused(self.admin, "PUT", other, 404, "NOT_FOUND", {"traineeCode": "1"})

    def test_the_list_of_users(self):
        found = self.ok(self.admin, "GET", "/api/users?role=TRAINEE")
        self.assertEqual(found["total"], 2)
        self.assertEqual({u["traineeCode"] for u in found["items"]}, {"0512100001", "0512100002"})
        self.assertNotIn("password", found["items"][0])
        by_email = self.ok(self.admin, "GET", "/api/users?q=PROF2")
        self.assertEqual([u["email"] for u in by_email["items"]], ["prof2@ente.test"])
        ordered = self.ok(self.admin, "GET", "/api/users?sort=email,desc&size=2&page=0")
        self.assertEqual(
            [u["email"] for u in ordered["items"]],
            ["s2@studenti.ente.test", "s1@studenti.ente.test"],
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
