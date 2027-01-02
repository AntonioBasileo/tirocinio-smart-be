"""Persistence rules: users, the database constraints (on SQLite, not MySQL) and the migration."""

import re
from datetime import date, time
from io import StringIO
from unittest import TestCase, mock

from alembic import command as alembic
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import CheckConstraint, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable

from api.schemas.admin import Website
from api.schemas.common import OptionalText
from tests.browser import Browser
from tests.orm import reload, rows
from tests.support import (
    PASSWORD,
    db,
    discard,
    make_host_organization,
    make_user,
    reset_database,
    run_command,
    save,
)
from tirocinio_smart import db as database
from tirocinio_smart import passwords
from tirocinio_smart.commands import alembic_config
from tirocinio_smart.models import (
    AppSettings,
    HostOrganization,
    Internship,
    InternshipHoursSettings,
    LoginThrottle,
    Notification,
    Offer,
    RegisterEntry,
    Role,
    TraineeProfile,
    User,
)
from tirocinio_smart.throttle import refund_attempt, register_attempt, reset_attempts


class DatabaseTestCase(TestCase):
    def setUp(self):
        reset_database()

    def assert_refused_by_the_database(self, write):
        with self.assertRaises(IntegrityError):
            write()
        discard()

    def superuser(self, email, answers=()):
        typed = [*answers, email, "A", "B"]
        run_command("createsuperuser", answers=typed, passwords=[PASSWORD, PASSWORD])
        return rows(User).get(email=email)


class UserTests(DatabaseTestCase):
    def sign_in(self, email):
        return Browser().sign_in(email, PASSWORD)

    def test_email_is_normalised_and_the_password_hashed(self):
        user = make_user("  Mario.Rossi@Studenti.Ente.Test ")
        self.assertEqual(user.email, "mario.rossi@studenti.ente.test")
        self.assertNotEqual(user.password, PASSWORD)
        self.assertTrue(user.check_password(PASSWORD))
        signed_in = self.sign_in("MARIO.ROSSI@studenti.ente.test")
        self.assertEqual(signed_in.json()["id"], str(user.id))

    def test_email_is_required(self):
        # Asked again by the command; the API refuses it (tests.test_users).
        user = self.superuser("root@example.test", answers=["", "   ", "not an email"])
        self.assertEqual(rows(User).count(), 1)
        self.assertEqual(user.email, "root@example.test")

    def test_new_users_are_active_with_a_password_of_their_own(self):
        user = User(email="a@example.test", first_name="A", last_name="B")
        user.role = Role.PROMOTER_TUTOR
        user.set_password(PASSWORD)
        save(user)
        self.assertEqual((user.status, user.must_change_password), (User.Status.ACTIVE, False))
        self.assertEqual(self.sign_in(user.email).status_code, 200)

    def test_user_without_password_has_an_unusable_one(self):
        user = User(email="b@example.test", first_name="A", last_name="B", role=Role.ADMIN)
        save(user)
        self.assertEqual(user.password, passwords.UNUSABLE)
        for typed in ("", passwords.UNUSABLE, PASSWORD):
            self.assertFalse(user.check_password(typed))

    def test_email_is_stored_in_lowercase_by_any_save(self):
        user = User(email="  New.User@Example.TEST ", role=Role.ADMIN)
        user.first_name = user.last_name = "A"
        save(user)
        reload(user)
        self.assertEqual(user.email, "new.user@example.test")
        user.email = " Other@Example.TEST"
        save(user)
        reload(user)
        self.assertEqual(user.email, "other@example.test")

    def test_superuser_is_an_active_administrator(self):
        admin = self.superuser("admin@example.test")
        self.assertEqual((admin.role, admin.status), (Role.ADMIN, User.Status.ACTIVE))
        self.assertTrue(admin.is_superuser)


class ConstraintTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.trainee = make_user()
        self.promoter_tutor = make_user("prof@ente.test", Role.PROMOTER_TUTOR)
        host_organization = make_host_organization()
        self.offer = rows(Offer).create(
            host_organization=host_organization,
            host_tutor=host_organization.host_tutor,
            title="Stage",
            description="d",
            required_hours=300,
        )

    def internship(self, **fields):
        return rows(Internship).create(
            trainee=self.trainee,
            promoter_tutor=self.promoter_tutor,
            offer=self.offer,
            required_hours=300,
            **fields,
        )

    def test_only_one_open_internship_per_trainee(self):
        first = self.internship().id
        for status in Internship.OPEN_STATUSES:
            with self.subTest(status=status):
                self.assert_refused_by_the_database(
                    lambda status=status: self.internship(status=status)
                )
        self.assertEqual([found.id for found in rows(Internship)], [first])

    def test_states_of_the_contract(self):
        self.assertEqual(
            {status.value for status in Internship.Status},
            {
                "PENDING_HOST",
                "PENDING_PROMOTER",
                "ACTIVE",
                "REJECTED",
                "CANCELLED",
                "COMPLETED",
                "INTERRUPTED",
            },
        )
        self.assertEqual(
            set(Internship.OPEN_STATUSES), {"PENDING_HOST", "PENDING_PROMOTER", "ACTIVE"}
        )
        first = self.internship()
        self.assertEqual(first.status, "PENDING_HOST")
        self.assertIsNone(first.rejected_by)

    def test_moving_between_open_states_keeps_the_trainee_busy(self):
        first = self.internship()
        for status in ("PENDING_PROMOTER", "ACTIVE"):
            first.status = status
            save(first)
            with self.subTest(status=status):
                self.assert_refused_by_the_database(self.internship)

    def test_rejection_records_who_and_frees_the_trainee(self):
        for rejected_by in ("PROMOTER", "HOST"):
            internship = self.internship()
            internship.status = "REJECTED"
            internship.rejected_by = rejected_by
            save(internship)
            reload(internship)
            self.assertEqual(internship.rejected_by, rejected_by)
        self.internship()

    def test_closed_internships_do_not_block_a_new_one(self):
        for status in ("REJECTED", "CANCELLED", "COMPLETED", "INTERRUPTED", "REJECTED"):
            self.internship(status=status)
        self.internship()
        self.assertEqual(rows(Internship).count(), 6)

    def test_closing_with_update_fields_frees_the_trainee(self):
        first = self.internship(status="ACTIVE")
        first.status = Internship.Status.COMPLETED
        save(first)
        reload(first)
        self.assertIsNone(first.open_trainee_id)
        self.internship()

    def test_reopening_with_update_fields_is_refused_while_another_is_open(self):
        old = self.internship(status="CANCELLED")
        self.internship()
        old.status = Internship.Status.ACTIVE
        self.assert_refused_by_the_database(lambda: save(old))

    def test_one_notification_per_internship_and_type(self):
        internship = self.internship()
        fields = {"user_id": self.trainee.id, "internship_id": internship.id}
        rows(Notification).create(type="HOURS_REACHED", **fields)
        self.assert_refused_by_the_database(
            lambda: rows(Notification).create(type="HOURS_REACHED", **fields)
        )

    def test_register_entry_must_end_after_it_starts(self):
        internship, trainee = self.internship().id, self.trainee.id
        for end in (time(8), time(9)):
            with self.subTest(end=end):
                self.assert_refused_by_the_database(
                    lambda end=end: rows(RegisterEntry).create(
                        internship_id=internship,
                        date=date(2026, 12, 1),
                        start_time=time(9),
                        end_time=end,
                        minutes=60,
                        activity="a",
                        created_by_id=trainee,
                    )
                )

    def test_hours_settings_are_a_single_row(self):
        row = rows(InternshipHoursSettings).create()
        self.assertEqual(row.hours, 300)
        self.assert_refused_by_the_database(lambda: rows(InternshipHoursSettings).create(id=2))


class OptionalTextTests(TestCase):
    def test_empty_text_is_null(self):
        adapter = TypeAdapter(OptionalText)
        for value, expected in (("", None), (None, None), ("x", "x")):
            with self.subTest(value=value):
                self.assertEqual(adapter.validate_python(value), expected)


class ThrottleStoreTests(DatabaseTestCase):
    def test_limit_refund_and_reset(self):
        def register():
            return register_attempt(db(), "k", 2, 60)

        self.assertTrue(register())
        self.assertTrue(register())
        self.assertFalse(register())
        refund_attempt(db(), "k")
        self.assertTrue(register())
        reset_attempts(db(), "k")
        self.assertEqual(rows(LoginThrottle).count(), 0)
        refund_attempt(db(), "k")  # Nothing to take back.
        self.assertEqual(rows(LoginThrottle).count(), 0)


class DocumentedLengthTests(TestCase):
    def test_model_limits_match_the_integration_document(self):
        for model, field, length in (
            (User, "email", 254),
            (User, "first_name", 100),
            (User, "last_name", 100),
            (TraineeProfile, "trainee_code", 20),
            (HostOrganization, "vat_number", 20),
            (HostOrganization, "name", 200),
            (HostOrganization, "city", 100),
            (HostOrganization, "website", 200),
            (Offer, "title", 200),
            (Offer, "location", 200),
            (RegisterEntry, "activity", 1000),
        ):
            with self.subTest(model=model.__name__, field=field):
                self.assertEqual(model.__table__.c[field].type.length, length)

    def test_host_organization_website_is_http_or_https_only(self):
        website = TypeAdapter(Website)
        website.validate_python("https://example.test")
        for url in ("ftp://example.test", "javascript:alert(1)"):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                website.validate_python(url)


class RegisterAndHoursModelTests(DatabaseTestCase):
    def test_a_register_entry_starts_at_version_1(self):
        self.assertEqual(RegisterEntry.__table__.c.version.default.arg, 1)

    def test_hours_must_be_positive(self):
        host_organization = make_host_organization()
        fields = {
            "host_organization_id": host_organization.id,
            "host_tutor_id": host_organization.host_tutor.id,
        }
        self.assert_refused_by_the_database(
            lambda: rows(Offer).create(title="t", description="d", required_hours=0, **fields)
        )
        self.assert_refused_by_the_database(lambda: rows(InternshipHoursSettings).create(hours=0))


class ChoiceLengthTests(TestCase):
    def test_every_value_fits_its_column(self):
        """SQLite ignores the length of a column, MySQL in strict mode does not."""
        for model, field, choices in (
            (User, "role", Role),
            (User, "status", User.Status),
            (HostOrganization, "agreement_status", HostOrganization.AgreementStatus),
            (Offer, "status", Offer.Status),
            (Internship, "status", Internship.Status),
            (Internship, "rejected_by", Internship.RejectedBy),
            (RegisterEntry, "status", RegisterEntry.Status),
            (Notification, "type", Notification.Type),
        ):
            for value in choices:
                with self.subTest(model=model.__name__, field=field, value=value.value):
                    self.assertLessEqual(len(value), model.__table__.c[field].type.length)


class OrganizationOfHostTutorsTests(DatabaseTestCase):
    """A user has a host organization if, and only if, they are a host tutor."""

    def setUp(self):
        super().setUp()
        self.organization = rows(HostOrganization).create(name="Acme", vat_number="IT1").id

    def set_organization(self, user_id, value):
        rows(User).filter(pk=user_id).update(host_organization_id=value)

    def test_a_host_tutor_without_an_organization_is_refused(self):
        self.assert_refused_by_the_database(lambda: make_user("t@acme.test", Role.HOST_TUTOR))
        tutor = make_user("t@acme.test", Role.HOST_TUTOR, host_organization_id=self.organization).id
        self.assert_refused_by_the_database(lambda: self.set_organization(tutor, None))

    def test_the_other_roles_with_an_organization_are_refused(self):
        for role in (Role.ADMIN, Role.TRAINEE, Role.PROMOTER_TUTOR):
            with self.subTest(role=role):
                self.assert_refused_by_the_database(
                    lambda role=role: make_user(
                        "u@example.test", role, host_organization_id=self.organization
                    )
                )
                user = make_user(f"{role.lower()}@example.test", role).id
                self.assert_refused_by_the_database(
                    lambda user=user: self.set_organization(user, self.organization)
                )

    def test_a_superuser_has_none(self):
        admin = self.superuser("root@example.test")
        self.assertEqual((admin.role, admin.host_organization), (Role.ADMIN, None))


class AppSettingsModelTests(DatabaseTestCase):
    def assert_refused(self, **fields):
        self.assert_refused_by_the_database(lambda: rows(AppSettings).create(**{"id": 1} | fields))

    def test_a_single_row_within_the_limits(self):
        self.assert_refused(id=2)
        for fields in (
            {"register_max_hours_per_day": 0},
            {"register_max_hours_per_day": 25},
            {"register_entry_deadline_days": 366},
        ):
            with self.subTest(fields=fields):
                self.assert_refused(**fields)
        rows(AppSettings).create(
            id=1, register_max_hours_per_day=24, register_entry_deadline_days=365
        )


class TraineeCodeModelTests(DatabaseTestCase):
    def test_unique_but_any_number_without(self):
        def profile(email, **fields):
            return rows(TraineeProfile).create(user_id=make_user(email).id, **fields)

        for number in range(2):
            profile(f"n{number}@example.test")
        profile("a@example.test", trainee_code="A1")
        self.assert_refused_by_the_database(lambda: profile("b@example.test", trainee_code="A1"))


def compact(sql):
    return re.sub(r"\s+", " ", sql).strip().rstrip(",;").strip()


def definitions(create_table):
    """The columns and constraints of a CREATE TABLE, one per line as SQLAlchemy writes them."""
    lines = create_table.strip().rstrip(";").splitlines()[1:]
    return {compact(line) for line in lines if compact(line) not in ("", ")")}


class MigrationTests(TestCase):
    """One initial migration: there is no data of the published version to convert (N9)."""

    def empty_database(self):
        """The database of the tests without any table, given back empty."""
        database.Base.metadata.drop_all(database.engine())
        self.addCleanup(reset_database)
        self.addCleanup(alembic.downgrade, alembic_config(), "base")

    def test_one_initial_migration_in_step_with_the_models(self):
        script = ScriptDirectory.from_config(alembic_config())
        self.assertEqual(script.get_heads(), ["0001"])
        self.assertEqual([r.revision for r in script.walk_revisions()], ["0001"])

        self.empty_database()
        run_command("migrate")
        run_command("migrate")  # Again: nothing to do.
        with database.engine().connect() as connection:
            context = MigrationContext.configure(connection)
            self.assertEqual(compare_metadata(context, database.Base.metadata), [])

    def test_the_migration_has_the_checks_of_the_models(self):
        """Which the comparison of Alembic does not look at."""
        self.empty_database()
        alembic.upgrade(alembic_config(), "head")
        inspector = inspect(database.engine())
        checked = 0
        for table in database.Base.metadata.sorted_tables:
            with self.subTest(table=table.name):
                expected = {
                    c.name: compact(str(c.sqltext))
                    for c in table.constraints
                    if isinstance(c, CheckConstraint) and isinstance(c.name, str)
                }
                found = {
                    c["name"]: compact(c["sqltext"])
                    for c in inspector.get_check_constraints(table.name)
                    if c["name"] and not c["name"].startswith("ck_")
                }
                self.assertEqual(found, expected)
                checked += len(expected)
        self.assertEqual(checked, 8)

    def offline_sql(self):
        """The SQL of the migration for MySQL, written without any connection."""
        written = StringIO()
        config = alembic_config()
        config.output_buffer = written
        with mock.patch.object(database, "engine", side_effect=AssertionError("connected")):
            alembic.upgrade(config, "head", sql=True)
        script = re.sub(r"(?m)^--.*$", "", written.getvalue())
        return [statement.strip() for statement in script.split(";")]

    def test_the_mysql_script_creates_what_the_models_describe(self):
        statements = self.offline_sql()
        dialect = mysql.dialect()
        tables = {
            s.split()[2]: s for s in statements if s.startswith("CREATE TABLE tirocinio_smart_")
        }
        indexes = {compact(s) for s in statements if s.startswith("CREATE INDEX")}
        indexes |= {compact(s) for s in statements if s.startswith("CREATE UNIQUE INDEX")}
        expected_indexes = set()
        self.assertEqual(set(tables), set(database.Base.metadata.tables))
        for table in database.Base.metadata.sorted_tables:
            with self.subTest(table=table.name):
                expected = str(CreateTable(table).compile(dialect=dialect))
                self.assertEqual(definitions(tables[table.name]), definitions(expected))
            expected_indexes |= {
                compact(str(CreateIndex(index).compile(dialect=dialect))) for index in table.indexes
            }
        self.assertEqual(indexes, expected_indexes)

    def test_the_mysql_script_has_no_check_mysql_would_refuse(self):
        """MySQL refuses a CHECK on an AUTO_INCREMENT column (error 3818), and one on a column of a
        foreign key with ON DELETE or ON UPDATE (error 3823)."""
        seen = 0
        for statement in self.offline_sql():
            if not statement.startswith("CREATE TABLE"):
                continue
            acted = set()
            for columns, rest in re.findall(
                r"FOREIGN KEY\s*\(([^)]*)\) REFERENCES \w+ \(\w+\)([^,\n]*)", statement
            ):
                if "ON DELETE" in rest or "ON UPDATE" in rest:
                    acted |= {column.strip(" `") for column in columns.split(",")}
            acted |= set(re.findall(r"(?m)^\s*`?(\w+)`? [^\n]*AUTO_INCREMENT", statement))
            for check in re.findall(r"CHECK \((.*)\)", statement):
                seen += 1
                with self.subTest(check=check):
                    self.assertFalse(acted & set(re.findall(r"[a-z_]+", check)))
        self.assertEqual(seen, 8)
