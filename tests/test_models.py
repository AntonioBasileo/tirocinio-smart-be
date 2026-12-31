"""Persistence rules: users and the database constraints (on SQLite, not MySQL)."""

from datetime import date, time, timedelta

from django.contrib.auth import authenticate
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone
from pydantic import TypeAdapter

from api.schemas.common import OptionalText
from tests.support import PASSWORD, make_company, make_user
from tirocinio.models import (
    Company,
    Internship,
    InternshipHoursSettings,
    LoginThrottle,
    Notification,
    Offer,
    RegisterEntry,
    Role,
    StudentProfile,
    User,
)
from tirocinio.throttle import refund_attempt, register_attempt, reset_attempts


class UserTests(TestCase):
    def test_email_is_normalised_and_the_password_hashed(self):
        user = make_user("  Mario.Rossi@Studenti.Unisa.IT ")
        self.assertEqual(user.email, "mario.rossi@studenti.unisa.it")
        self.assertNotEqual(user.password, PASSWORD)
        self.assertTrue(user.check_password(PASSWORD))
        signed_in = authenticate(username="MARIO.ROSSI@studenti.unisa.it", password=PASSWORD)
        self.assertEqual(signed_in, user)

    def test_email_is_required(self):
        with self.assertRaises(ValueError):
            make_user("")

    def test_new_users_are_active_with_a_password_of_their_own(self):
        user = User.objects.create_user("a@example.test", PASSWORD, role=Role.PROFESSOR)
        self.assertEqual((user.status, user.must_change_password), (User.Status.ACTIVE, False))
        self.assertEqual(authenticate(username=user.email, password=PASSWORD), user)

    def test_user_without_password_has_an_unusable_one(self):
        user = User.objects.create_user("b@example.test", role=Role.PROFESSOR)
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
        self.student = make_user()
        self.professor = make_user("prof@unisa.it", Role.PROFESSOR)
        company = make_company(make_user("hr@acme.test", Role.COMPANY))
        self.offer = Offer.objects.create(
            company=company,
            title="Stage",
            description="d",
            degree_level="BACHELOR",
            required_hours=300,
        )

    def internship(self, **fields):
        return Internship.objects.create(
            student=self.student,
            professor=self.professor,
            offer=self.offer,
            required_hours=300,
            **fields,
        )

    def test_only_one_open_internship_per_student(self):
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
                "PENDING_PROFESSOR",
                "PENDING_COMPANY",
                "ACTIVE",
                "REJECTED",
                "CANCELLED",
                "COMPLETED",
                "INTERRUPTED",
            },
        )
        self.assertEqual(
            set(Internship.OPEN_STATUSES), {"PENDING_PROFESSOR", "PENDING_COMPANY", "ACTIVE"}
        )
        first = self.internship()
        self.assertEqual(first.status, "PENDING_PROFESSOR")
        self.assertIsNone(first.rejected_by)

    def test_moving_between_open_states_keeps_the_student_busy(self):
        first = self.internship()
        for status in ("PENDING_COMPANY", "ACTIVE"):
            first.status = status
            first.save(update_fields=["status"])
            with (
                self.subTest(status=status),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                self.internship()

    def test_rejection_records_who_and_frees_the_student(self):
        for rejected_by in ("PROFESSOR", "COMPANY"):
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

    def test_closing_with_update_fields_frees_the_student(self):
        first = self.internship(status="ACTIVE")
        first.status = Internship.Status.COMPLETED
        first.save(update_fields=["status"])
        first.refresh_from_db()
        self.assertIsNone(first.open_student_id)
        self.internship()

    def test_reopening_with_update_fields_is_refused_while_another_is_open(self):
        old = self.internship(status="CANCELLED")
        self.internship()
        old.status = Internship.Status.ACTIVE
        with self.assertRaises(IntegrityError), transaction.atomic():
            old.save(update_fields=["status"])

    def test_one_notification_per_internship_and_type(self):
        fields = {
            "user": self.student,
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
                    created_by=self.student,
                )

    def test_hours_settings_are_a_single_row(self):
        row = InternshipHoursSettings.objects.create()
        self.assertEqual((row.bachelor, row.master), (300, 450))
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
            (StudentProfile, "student_number", 20),
            (Company, "vat_number", 20),
            (Company, "name", 200),
            (Company, "city", 100),
            (Company, "website", 200),
            (Offer, "title", 200),
            (Offer, "location", 200),
            (RegisterEntry, "activity", 1000),
        ):
            with self.subTest(model=model.__name__, field=field):
                self.assertEqual(model._meta.get_field(field).max_length, length)

    def test_company_website_is_http_or_https_only(self):
        field = Company._meta.get_field("website")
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
        company = make_company(make_user("hr@acme.test", Role.COMPANY))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Offer.objects.create(
                company=company,
                title="t",
                description="d",
                degree_level="BACHELOR",
                required_hours=0,
            )
        for field in ("bachelor", "master"):
            with (
                self.subTest(field=field),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                InternshipHoursSettings.objects.create(**{field: 0})


class ChoiceLengthTests(SimpleTestCase):
    def test_every_value_fits_its_column(self):
        """SQLite ignores the length of a column, MySQL in strict mode does not."""
        models = (User, Company, StudentProfile, Offer, Internship, RegisterEntry, Notification)
        for model in models:
            for field in model._meta.concrete_fields:
                for value, _label in field.choices or ():
                    with self.subTest(model=model.__name__, field=field.name, value=value):
                        self.assertLessEqual(len(value), field.max_length)


class MigrationTests(TransactionTestCase):
    AUDIT = "tirocinio_auditlogentry"
    REMOVED = {"tirocinio_onetimetoken", "tirocinio_pendingregistration"}
    # The one these tests were written for: see test_the_latest_migration.
    REVIEWED = ("tirocinio", "0008_remove_user_groups_and_permissions")

    def setUp(self):
        # Read from the files: the database is always brought back to the current schema, so that
        # a new migration cannot make the tests that follow fail.
        self.latest = MigrationExecutor(connection).loader.graph.leaf_nodes("tirocinio")
        self.addCleanup(self.migrate, self.latest)

    def tables(self):
        return set(connection.introspection.table_names())

    def migrate(self, target):
        MigrationExecutor(connection).migrate(target)

    def back_to(self, name):
        """The historical models of that moment: the current ones have newer columns."""
        target = [("tirocinio", name)]
        self.migrate(target)
        return MigrationExecutor(connection).loader.project_state(target).apps

    def make(self, apps, email, role="PROFESSOR", status="ACTIVE", password=PASSWORD):
        return apps.get_model("tirocinio", "User").objects.create(
            email=email,
            first_name="A",
            last_name="B",
            role=role,
            status=status,
            password=make_password(password),
        )

    def test_the_latest_migration(self):
        self.assertEqual(
            self.latest,
            [self.REVIEWED],
            "A migration was added: cover what it does to existing data, then update REVIEWED.",
        )

    def test_the_audit_log_is_dropped_and_the_other_data_stays(self):
        apps = self.back_to("0002_auditlogentry")
        self.assertIn(self.AUDIT, self.tables())
        user = self.make(apps, "a@unisa.it")
        entry = apps.get_model("tirocinio", "AuditLogEntry")
        entry.objects.create(
            action="USER_INVITED",
            actor_id=user.pk,
            actor_email=user.email,
            target_email="someone@unisa.it",
        )

        self.migrate(self.latest)

        self.assertNotIn(self.AUDIT, self.tables())
        self.assertEqual(User.objects.get(pk=user.pk).email, user.email)

    def test_from_invitations_to_temporary_passwords(self):
        apps = self.back_to("0003_delete_auditlogentry")
        self.assertLessEqual(self.REMOVED, self.tables())
        admin = self.make(apps, "admin@unisa.it", "ADMIN")
        active = self.make(apps, "active@unisa.it")
        disabled = self.make(apps, "off@unisa.it", status="DISABLED")
        invited = self.make(apps, "inv@unisa.it", status="INVITED", password=None)
        delegate = self.make(apps, "hr@acme.test", "COMPANY", "INVITED", None)
        company = apps.get_model("tirocinio", "Company").objects.create(
            name="Acme", vat_number="IT1", delegate=delegate
        )
        tomorrow = timezone.now() + timedelta(days=1)
        apps.get_model("tirocinio", "LoginThrottle").objects.create(
            key="counter", attempts=3, expires_at=tomorrow
        )
        apps.get_model("tirocinio", "OneTimeToken").objects.create(
            user=invited,
            purpose="INVITATION",
            token_hash="a",  # noqa: S106  (not a secret)
            expires_at=tomorrow,
        )
        apps.get_model("tirocinio", "PendingRegistration").objects.create(
            email="new@studenti.unisa.it",
            token_hash="b",  # noqa: S106  (not a secret)
            expires_at=tomorrow,
        )

        self.migrate(self.latest)

        self.assertEqual(self.REMOVED & self.tables(), set())
        counter = LoginThrottle.objects.get(pk="counter")
        self.assertEqual((counter.attempts, counter.account), (3, ""))
        users = {user.pk: user for user in User.objects.all()}
        self.assertEqual(len(users), 5)
        for user in (invited, delegate):
            found = users[user.pk]
            self.assertEqual((found.status, found.must_change_password), ("ACTIVE", True))
            self.assertLessEqual(found.temporary_password_expires_at, timezone.now())
            self.assertFalse(found.has_usable_password())
        for user, status in ((admin, "ACTIVE"), (active, "ACTIVE"), (disabled, "DISABLED")):
            found = users[user.pk]
            self.assertEqual((found.status, found.must_change_password), (status, False))
            self.assertTrue(found.check_password(PASSWORD))
        self.assertEqual(Company.objects.get(pk=company.pk).delegate_id, delegate.pk)
        self.assertEqual(authenticate(username=admin.email, password=PASSWORD), users[admin.pk])

    def test_notifications_are_kept_when_those_among_administrators_arrive(self):
        apps = self.back_to("0006_remove_invitations_and_registrations")
        admin = self.make(apps, "admin@unisa.it", "ADMIN")
        professor = self.make(apps, "prof@unisa.it")
        old = apps.get_model("tirocinio", "Notification").objects
        read_at = timezone.now()
        first = old.create(user=admin, type="PROFESSOR_DEACTIVATED", professor=professor)
        second = old.create(user=professor, type="ACCOUNT_DEACTIVATED", read_at=read_at)

        self.migrate(self.latest)

        found = {row.pk: row for row in Notification.objects.all()}
        self.assertEqual(set(found), {first.pk, second.pk})
        for row in found.values():
            self.assertEqual((row.administrator_id, row.actor_id), (None, None))
        self.assertEqual(found[first.pk].professor_id, professor.pk)
        self.assertEqual(
            (found[second.pk].type, found[second.pk].read_at), ("ACCOUNT_DEACTIVATED", read_at)
        )

    def test_users_keep_everything_without_the_links_to_groups_and_permissions(self):
        links = {"tirocinio_user_groups", "tirocinio_user_user_permissions"}
        for index, name in enumerate(
            (
                "0002_auditlogentry",
                "0003_delete_auditlogentry",
                "0007_notifications_among_administrators",
            )
        ):
            with self.subTest(since=name):
                apps = self.back_to(name)
                self.assertLessEqual(links, self.tables())
                admin = self.make(apps, f"admin{index}@unisa.it", "ADMIN")
                apps.get_model("tirocinio", "User").objects.filter(pk=admin.pk).update(
                    is_superuser=True
                )
                professor = self.make(apps, f"prof{index}@unisa.it")
                disabled = self.make(apps, f"off{index}@unisa.it", status="DISABLED")
                made = (admin, professor, disabled)
                before = [(u.pk, u.role, u.status, u.password) for u in made]

                self.migrate(self.latest)

                self.assertEqual(links & self.tables(), set())
                found = [User.objects.get(pk=u.pk) for u in made]
                self.assertEqual([(u.pk, u.role, u.status, u.password) for u in found], before)
                self.assertEqual([u.is_superuser for u in found], [True, False, False])
                for user in found[:2]:
                    signed_in = authenticate(username=user.email, password=PASSWORD)
                    self.assertEqual(signed_in, user)
