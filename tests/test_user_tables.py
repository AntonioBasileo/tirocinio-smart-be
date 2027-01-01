"""No Django groups nor permissions for the users: the tables of the database, and every access
still working without the two that linked them (decision of the user)."""

from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import connection

from tests.browser import Browser
from tests.support import PASSWORD, OAuthTestCase
from tirocinio_smart.models import Role, User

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
    "tirocinio_smart_accessepoch",
    "tirocinio_smart_codelogin",
    "tirocinio_smart_appsettings",
    "tirocinio_smart_hostorganization",
    "tirocinio_smart_feedback",
    "tirocinio_smart_internship",
    "tirocinio_smart_internshiphourssettings",
    "tirocinio_smart_loginsession",
    "tirocinio_smart_loginthrottle",
    "tirocinio_smart_notification",
    "tirocinio_smart_offer",
    "tirocinio_smart_proposal",
    "tirocinio_smart_refreshfamily",
    "tirocinio_smart_registerentry",
    "tirocinio_smart_traineeprofile",
    "tirocinio_smart_user",
}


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
                email="root@ente.test",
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
