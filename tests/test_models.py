"""Persistence rules: users and the database constraints (on SQLite, not MySQL)."""

from datetime import date, time

from django.contrib.auth import authenticate
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from pydantic import TypeAdapter

from api.schemas.common import OptionalText
from tests.support import PASSWORD, make_host_organization, make_user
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


class UserTests(TestCase):
    def test_email_is_normalised_and_the_password_hashed(self):
        user = make_user("  Mario.Rossi@Studenti.Ente.Test ")
        self.assertEqual(user.email, "mario.rossi@studenti.ente.test")
        self.assertNotEqual(user.password, PASSWORD)
        self.assertTrue(user.check_password(PASSWORD))
        signed_in = authenticate(username="MARIO.ROSSI@studenti.ente.test", password=PASSWORD)
        self.assertEqual(signed_in, user)

    def test_email_is_required(self):
        with self.assertRaises(ValueError):
            make_user("")

    def test_new_users_are_active_with_a_password_of_their_own(self):
        user = User.objects.create_user("a@example.test", PASSWORD, role=Role.PROMOTER_TUTOR)
        self.assertEqual((user.status, user.must_change_password), (User.Status.ACTIVE, False))
        self.assertEqual(authenticate(username=user.email, password=PASSWORD), user)

    def test_user_without_password_has_an_unusable_one(self):
        user = User.objects.create_user("b@example.test", role=Role.PROMOTER_TUTOR)
        self.assertFalse(user.has_usable_password())

    def test_email_is_stored_in_lowercase_by_any_save(self):
        user = User(email="  New.User@Example.TEST ", role=Role.ADMIN)
        user.save()
        user.refresh_from_db()
        self.assertEqual(user.email, "new.user@example.test")

    def test_superuser_is_an_active_administrator(self):
        admin = User.objects.create_superuser(
            "admin@example.test", PASSWORD, first_name="A", last_name="B"
        )
        self.assertEqual((admin.role, admin.status), (Role.ADMIN, User.Status.ACTIVE))
        self.assertTrue(admin.is_superuser)


class ConstraintTests(TestCase):
    def setUp(self):
        self.trainee = make_user()
        self.promoter_tutor = make_user("prof@ente.test", Role.PROMOTER_TUTOR)
        host_organization = make_host_organization()
        self.offer = Offer.objects.create(
            host_organization=host_organization,
            host_tutor=host_organization.host_tutor,
            title="Stage",
            description="d",
            required_hours=300,
        )

    def internship(self, **fields):
        return Internship.objects.create(
            trainee=self.trainee,
            promoter_tutor=self.promoter_tutor,
            offer=self.offer,
            required_hours=300,
            **fields,
        )

    def test_only_one_open_internship_per_trainee(self):
        first = self.internship()
        for status in Internship.OPEN_STATUSES:
            with (
                self.subTest(status=status),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                self.internship(status=status)
        self.assertEqual(list(Internship.objects.all()), [first])

    def test_states_of_the_contract(self):
        self.assertEqual(
            set(Internship.Status.values),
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
            first.save(update_fields=["status"])
            with (
                self.subTest(status=status),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                self.internship()

    def test_rejection_records_who_and_frees_the_trainee(self):
        for rejected_by in ("PROMOTER", "HOST"):
            internship = self.internship()
            internship.status = "REJECTED"
            internship.rejected_by = rejected_by
            internship.full_clean(exclude=["rejection_reason", "started_at", "completed_at"])
            internship.save()
            internship.refresh_from_db()
            self.assertEqual(internship.rejected_by, rejected_by)
        self.internship()

    def test_closed_internships_do_not_block_a_new_one(self):
        for status in ("REJECTED", "CANCELLED", "COMPLETED", "INTERRUPTED", "REJECTED"):
            self.internship(status=status)
        self.internship()
        self.assertEqual(Internship.objects.count(), 6)

    def test_closing_with_update_fields_frees_the_trainee(self):
        first = self.internship(status="ACTIVE")
        first.status = Internship.Status.COMPLETED
        first.save(update_fields=["status"])
        first.refresh_from_db()
        self.assertIsNone(first.open_trainee_id)
        self.internship()

    def test_reopening_with_update_fields_is_refused_while_another_is_open(self):
        old = self.internship(status="CANCELLED")
        self.internship()
        old.status = Internship.Status.ACTIVE
        with self.assertRaises(IntegrityError), transaction.atomic():
            old.save(update_fields=["status"])

    def test_one_notification_per_internship_and_type(self):
        fields = {
            "user": self.trainee,
            "internship": self.internship(),
            "type": "HOURS_REACHED",
        }
        Notification.objects.create(**fields)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notification.objects.create(**fields)

    def test_register_entry_must_end_after_it_starts(self):
        internship = self.internship()
        for end in (time(8), time(9)):
            with (
                self.subTest(end=end),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                RegisterEntry.objects.create(
                    internship=internship,
                    date=date(2026, 12, 1),
                    start_time=time(9),
                    end_time=end,
                    minutes=60,
                    activity="a",
                    created_by=self.trainee,
                )

    def test_hours_settings_are_a_single_row(self):
        row = InternshipHoursSettings.objects.create()
        self.assertEqual(row.hours, 300)
        with self.assertRaises(IntegrityError), transaction.atomic():
            InternshipHoursSettings.objects.create(id=2)


class OptionalTextTests(SimpleTestCase):
    def test_empty_text_is_null(self):
        adapter = TypeAdapter(OptionalText)
        for value, expected in (("", None), (None, None), ("x", "x")):
            with self.subTest(value=value):
                self.assertEqual(adapter.validate_python(value), expected)


class ThrottleStoreTests(TestCase):
    def test_limit_refund_and_reset(self):
        self.assertTrue(register_attempt("k", 2, 60))
        self.assertTrue(register_attempt("k", 2, 60))
        self.assertFalse(register_attempt("k", 2, 60))
        refund_attempt("k")
        self.assertTrue(register_attempt("k", 2, 60))
        reset_attempts("k")
        self.assertEqual(LoginThrottle.objects.count(), 0)
        refund_attempt("k")  # Nothing to take back.
        self.assertEqual(LoginThrottle.objects.count(), 0)


class DocumentedLengthTests(SimpleTestCase):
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
                self.assertEqual(model._meta.get_field(field).max_length, length)

    def test_host_organization_website_is_http_or_https_only(self):
        field = HostOrganization._meta.get_field("website")
        field.clean("https://example.test", None)
        for url in ("ftp://example.test", "javascript:alert(1)"):
            with self.subTest(url=url), self.assertRaises(ValidationError):
                field.clean(url, None)


class RegisterAndHoursModelTests(TestCase):
    def test_a_register_entry_starts_at_version_1(self):
        field = RegisterEntry._meta.get_field("version")
        self.assertEqual(field.default, 1)
        self.assertFalse(field.editable)

    def test_hours_must_be_positive(self):
        host_organization = make_host_organization()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Offer.objects.create(
                host_organization=host_organization,
                host_tutor=host_organization.host_tutor,
                title="t",
                description="d",
                required_hours=0,
            )
        for field in ("hours",):
            with (
                self.subTest(field=field),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                InternshipHoursSettings.objects.create(**{field: 0})


class ChoiceLengthTests(SimpleTestCase):
    def test_every_value_fits_its_column(self):
        """SQLite ignores the length of a column, MySQL in strict mode does not."""
        models = (
            User,
            HostOrganization,
            TraineeProfile,
            Offer,
            Internship,
            RegisterEntry,
            Notification,
        )
        for model in models:
            for field in model._meta.concrete_fields:
                for value, _label in field.choices or ():
                    with self.subTest(model=model.__name__, field=field.name, value=value):
                        self.assertLessEqual(len(value), field.max_length)


class OrganizationOfHostTutorsTests(TestCase):
    """A user has a host organization if, and only if, they are a host tutor."""

    def setUp(self):
        self.organization = HostOrganization.objects.create(name="Acme", vat_number="IT1")

    def test_a_host_tutor_without_an_organization_is_refused(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_user("t@acme.test", Role.HOST_TUTOR)
        tutor = make_user("t@acme.test", Role.HOST_TUTOR, host_organization=self.organization)
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.filter(pk=tutor.pk).update(host_organization=None)

    def test_the_other_roles_with_an_organization_are_refused(self):
        for role in (Role.ADMIN, Role.TRAINEE, Role.PROMOTER_TUTOR):
            with self.subTest(role=role):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    make_user("u@example.test", role, host_organization=self.organization)
                user = make_user(f"{role.lower()}@example.test", role)
                with self.assertRaises(IntegrityError), transaction.atomic():
                    User.objects.filter(pk=user.pk).update(host_organization=self.organization)

    def test_a_superuser_has_none(self):
        admin = User.objects.create_superuser(
            "root@example.test", PASSWORD, first_name="A", last_name="B"
        )
        self.assertEqual((admin.role, admin.host_organization), (Role.ADMIN, None))


class AppSettingsModelTests(TestCase):
    def assert_refused(self, **fields):
        with self.assertRaises(IntegrityError), transaction.atomic():
            AppSettings.objects.create(**{"pk": 1} | fields)

    def test_a_single_row_within_the_limits(self):
        self.assert_refused(pk=2)
        for fields in (
            {"register_max_hours_per_day": 0},
            {"register_max_hours_per_day": 25},
            {"register_entry_deadline_days": 366},
        ):
            with self.subTest(fields=fields):
                self.assert_refused(**fields)
        AppSettings.objects.create(
            pk=1, register_max_hours_per_day=24, register_entry_deadline_days=365
        )


class TraineeCodeModelTests(TestCase):
    def test_unique_but_any_number_without(self):
        for number in range(2):
            TraineeProfile.objects.create(user=make_user(f"n{number}@example.test"))
        TraineeProfile.objects.create(user=make_user("a@example.test"), trainee_code="A1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            TraineeProfile.objects.create(user=make_user("b@example.test"), trainee_code="A1")


class MigrationTests(TransactionTestCase):
    """One initial migration: there is no data of the published version to convert (N9)."""

    def test_one_initial_migration_in_step_with_the_models(self):
        graph = MigrationLoader(connection).graph
        self.assertEqual(graph.leaf_nodes("tirocinio_smart"), [("tirocinio_smart", "0001_initial")])
        self.assertEqual(
            [k for k in graph.nodes if k[0] == "tirocinio_smart"],
            graph.leaf_nodes("tirocinio_smart"),
        )
        # Raises SystemExit if a change of the models has no migration.
        call_command("makemigrations", "tirocinio_smart", check=True, dry_run=True, verbosity=0)

    def test_a_database_of_the_published_version_is_refused(self):
        """There the libraries are migrated against the users of the old application, and the new
        initial migration is not applied: `migrate` stops before touching anything."""
        recorder = MigrationRecorder(connection)
        recorder.record_unapplied("tirocinio_smart", "0001_initial")
        self.addCleanup(recorder.record_applied, "tirocinio_smart", "0001_initial")
        recorder.record_applied("tirocinio", "0001_initial")
        self.addCleanup(recorder.record_unapplied, "tirocinio", "0001_initial")
        before = set(connection.introspection.table_names())

        with self.assertRaisesRegex(
            InconsistentMigrationHistory, "before its dependency tirocinio_smart.0001_initial"
        ):
            call_command("migrate", verbosity=0)

        self.assertEqual(set(connection.introspection.table_names()), before)
