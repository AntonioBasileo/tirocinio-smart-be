"""The tables of the database, without any of groups and permissions (decision of the user), and
every access of a user made by the commands of the server."""

from unittest import TestCase

from alembic import command as alembic
from sqlalchemy import inspect

from tests.browser import Browser
from tests.orm import rows
from tests.support import PASSWORD, OAuthTestCase, run_command
from tirocinio_smart import db
from tirocinio_smart.commands import alembic_config
from tirocinio_smart.models import Role, User

# A table more, of the application or of a library, must be a choice: add it here only then.
TABLES = {
    f"tirocinio_smart_{name}"
    for name in (
        "accesstoken",
        "appsettings",
        "authorizationcode",
        "feedback",
        "hostorganization",
        "internship",
        "internshiphourssettings",
        "loginsession",
        "loginthrottle",
        "notification",
        "oauthclient",
        "offer",
        "proposal",
        "refreshtoken",
        "registerentry",
        "traineeprofile",
        "user",
    )
}


class TableTests(TestCase):
    def test_the_tables_of_a_new_database(self):
        db.Base.metadata.drop_all(db.engine())
        self.addCleanup(db.Base.metadata.drop_all, db.engine())
        self.addCleanup(alembic.downgrade, alembic_config(), "base")
        alembic.upgrade(alembic_config(), "head")
        tables = set(inspect(db.engine()).get_table_names())
        self.assertEqual(tables, TABLES | {"alembic_version"})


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
        answers = ["root@ente.test", "A", "B"]
        run_command("createsuperuser", answers=answers, passwords=[PASSWORD, PASSWORD])
        user = rows(User).get()
        self.assertEqual((user.role, user.is_superuser), (Role.ADMIN, True))
        self.assert_whole_flow(user.email, PASSWORD)
        new = PASSWORD + " changed"
        run_command("changepassword", user.email, passwords=[new, new])
        self.assert_whole_flow(user.email, new)
        self.assertTrue(rows(User).get().is_superuser)
