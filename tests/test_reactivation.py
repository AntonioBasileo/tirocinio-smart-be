"""A reactivated user gets in again only with a new temporary password (decision of the user)."""

import json
import secrets

from tests.browser import Browser
from tests.orm import rows
from tests.support import PASSWORD, later, make_user
from tests.world import WorldTestCase
from tirocinio_smart.models import Role, User

NEW_PASSWORD = secrets.token_urlsafe(16)


class ReactivationTests(WorldTestCase):
    def post(self, user, action, body=None, status=200):
        return self.ok(self.admin, "POST", f"/api/users/{user.id}/{action}", body, status)

    def deactivate(self, user):
        body = {}
        if user == self.promoter_tutor:
            body = {"replacementPromoterTutorId": str(self.other_promoter_tutor.id)}
        return self.post(user, "deactivate", body)

    def first_password(self, user, temporary):
        body = {"email": user.email, "temporaryPassword": temporary, "newPassword": NEW_PASSWORD}
        return Browser().post("/api/auth/first-password", json.dumps(body))

    def test_nothing_of_before_works_until_a_new_password_is_chosen(self):
        for user in (self.promoter_tutor, make_user("admin2@ente.test", Role.ADMIN)):
            with self.subTest(role=user.role):
                self.check(user)

    def check(self, user):
        browser = Browser()
        tokens = self.tokens_for(user, browser)
        code = self.code_from_session(browser)
        self.deactivate(user)

        made = self.post(user, "reactivate")

        self.assertEqual(
            (made["user"]["status"], made["user"]["mustChangePassword"]), ("ACTIVE", True)
        )
        temporary = made["temporaryPassword"]
        self.assertEqual(Browser().sign_in(user.email, PASSWORD).status_code, 401)
        response = Browser().sign_in(user.email, temporary)
        self.assert_problem(response, 403, "PASSWORD_CHANGE_REQUIRED")
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        self.assertEqual(self.exchange(*code).status_code, 400)
        response = self.authorize("a" * 43, browser=browser)
        self.assertTrue(response["Location"].startswith("/accedi"), response["Location"])

        self.assertEqual(self.first_password(user, temporary).status_code, 200)
        self.assertEqual(Browser().sign_in(user.email, NEW_PASSWORD).status_code, 200)
        self.assertEqual(Browser().sign_in(user.email, PASSWORD).status_code, 401)
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)

    def test_the_temporary_password_expires_and_another_one_can_be_given(self):
        self.deactivate(self.promoter_tutor)
        first = self.post(self.promoter_tutor, "reactivate")["temporaryPassword"]
        with later(days=7, seconds=5):
            response = self.first_password(self.promoter_tutor, first)
            self.assert_problem(response, 403, "TEMPORARY_PASSWORD_EXPIRED")
        second = self.post(self.promoter_tutor, "temporary-password")["temporaryPassword"]
        self.assert_problem(
            self.first_password(self.promoter_tutor, first), 401, "INVALID_CREDENTIALS"
        )
        self.assertEqual(self.first_password(self.promoter_tutor, second).status_code, 200)

    def test_deactivating_again_kills_the_temporary_password(self):
        self.deactivate(self.promoter_tutor)
        temporary = self.post(self.promoter_tutor, "reactivate")["temporaryPassword"]
        self.post(self.promoter_tutor, "deactivate", {})
        self.assert_problem(
            self.first_password(self.promoter_tutor, temporary), 401, "INVALID_CREDENTIALS"
        )
        self.assertEqual(Browser().sign_in(self.promoter_tutor.email, temporary).status_code, 401)
        self.refused(
            self.admin,
            "POST",
            f"/api/users/{self.promoter_tutor.id}/temporary-password",
            409,
            "USER_DEACTIVATED",
        )

    def test_a_never_used_account_can_come_back(self):
        user = make_user("new@ente.test", Role.PROMOTER_TUTOR)
        rows(User).filter(pk=user.pk).update(password="!unusable")  # noqa: S106
        self.deactivate(user)
        temporary = self.post(user, "reactivate")["temporaryPassword"]
        self.assertEqual(self.first_password(user, temporary).status_code, 200)
