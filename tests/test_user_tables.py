"""No Django groups nor permissions for the users: the tables of the database, and every access
still working without the two that linked them (decision of the user)."""

from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from api.auth import COOKIE
from tests.browser import Browser
from tests.support import PASSWORD, OAuthTestCase, make_user
from tirocinio.models import Role, User

# A table more, of the application or of a library, must be a choice: add it here only then.
TABLES = {
    # Django creates these by itself and the application does not use them (README).
    "auth_group",
    "auth_group_permissions",
    "auth_permission",
    "django_content_type",
    "django_migrations",
    "oauth2_provider_accesstoken",
    "oauth2_provider_application",
    "oauth2_provider_devicegrant",
    "oauth2_provider_grant",
    "oauth2_provider_idtoken",
    "oauth2_provider_refreshtoken",
    "tirocinio_accessepoch",
    "tirocinio_codelogin",
    "tirocinio_company",
    "tirocinio_feedback",
    "tirocinio_internship",
    "tirocinio_internshiphourssettings",
    "tirocinio_loginsession",
    "tirocinio_loginthrottle",
    "tirocinio_notification",
    "tirocinio_offer",
    "tirocinio_proposal",
    "tirocinio_refreshfamily",
    "tirocinio_registerentry",
    "tirocinio_studentprofile",
    "tirocinio_user",
}
LINKS = {"tirocinio_user_groups", "tirocinio_user_user_permissions"}


class TableTests(OAuthTestCase):
    def test_the_tables_of_a_new_database(self):
        self.assertEqual(set(connection.introspection.table_names()), TABLES)


class AccessTests(OAuthTestCase):
    def assert_whole_flow(self, email, password):
        browser = Browser()
        self.assertEqual(browser.sign_in(email, password).status_code, 200)
        tokens = self.exchange(*self.code_from_session(browser)).json()
        renewed = self.refresh(tokens["refresh_token"]).json()
        me = self.get_me(renewed["access_token"])
        self.assertEqual((me.status_code, me.json()["email"]), (200, email))
        self.assertEqual(browser.sign_out().status_code, 204)

    def test_superuser_then_a_password_changed_on_the_server(self):
        with mock.patch.dict("os.environ", {"DJANGO_SUPERUSER_PASSWORD": PASSWORD}):
            call_command(
                "createsuperuser",
                interactive=False,
                email="root@unisa.it",
                first_name="A",
                last_name="B",
                stdout=StringIO(),
            )
        user = User.objects.get()
        self.assertEqual((user.role, user.is_superuser), (Role.ADMIN, True))
        self.assert_whole_flow(user.email, PASSWORD)
        new = PASSWORD + " changed"
        with mock.patch(
            "django.contrib.auth.management.commands.changepassword.getpass.getpass",
            return_value=new,
        ):
            call_command("changepassword", user.email, stdout=StringIO())
        self.assert_whole_flow(user.email, new)
        self.assertTrue(User.objects.get().is_superuser)

    def test_who_was_signed_in_before_the_migration_still_is(self):
        latest = MigrationExecutor(connection).loader.graph.leaf_nodes("tirocinio")
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        before = [("tirocinio", "0007_notifications_among_administrators")]
        user = make_user("admin@unisa.it", Role.ADMIN, is_superuser=True)
        browser = Browser()
        tokens = self.tokens_for(user, browser)
        MigrationExecutor(connection).migrate(before)
        self.assertLessEqual(LINKS, set(connection.introspection.table_names()))

        MigrationExecutor(connection).migrate(latest)

        self.assertEqual(LINKS & set(connection.introspection.table_names()), set())
        self.assertIn(COOKIE, browser.cookies)
        self.code_from_session(browser)
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 200)
        self.assertTrue(User.objects.get().is_superuser)
        self.assert_whole_flow(user.email, PASSWORD)
