"""The rules of the register set by the administrator, and the order of the checks (N11)."""

from datetime import UTC, date, datetime

from tests.orm import rows
from tests.support import frozen_at, save
from tests.world import WorldTestCase, entry_body, make_entry, set_rules
from tirocinio_smart.models import Internship, RegisterEntry

# The clock: Wednesday 11 March 2026. 7 and 14 are Saturdays, 8 and 15 Sundays.
NOW = datetime(2026, 3, 11, 12, tzinfo=UTC)
WEDNESDAY, TUESDAY, MONDAY = "2026-03-11", "2026-03-10", "2026-03-09"
SUNDAY, SATURDAY, FRIDAY = "2026-03-08", "2026-03-07", "2026-03-06"


class RulesTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.active = self.internship("ACTIVE")
        self.base = f"/api/internships/{self.active.id}/register"
        self.entries = self.base + "/entries"
        for user in (self.trainee, self.promoter_tutor, self.host_tutor):
            self.bearer(user)
        clock = frozen_at(NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def add(self, day, start="09:00", end="11:00", status=201, user=None):
        body = entry_body(start, end, day=day)
        return self.ok(user or self.trainee, "POST", self.entries, body, status)

    def change(self, entry, day, start="09:00", end="11:00", status=200, user=None):
        path = f"{self.entries}/{entry['id']}"
        body = entry_body(start, end, day=day)
        return self.ok(user or self.trainee, "PUT", path, body, status)

    def stored(self, day, start=9, end=11, status="PENDING"):
        made = make_entry(self.active, start, end, day=date.fromisoformat(day), status=status)
        return {"id": str(made.id), "version": 1}

    def rows(self):
        return list(rows(RegisterEntry).order_by("pk").values())

    def assert_rule(self, answer, code, field=None, limit=None):
        self.assertEqual(answer["code"], code, answer)
        self.assertEqual(answer.get("limit"), limit, answer)
        if field:
            self.assertEqual(answer["errors"], [{"field": field, "code": "VALUE_ERROR"}])


class WeekendTests(RulesTestCase):
    def setUp(self):
        super().setUp()
        self.weekend = self.stored(SATURDAY)
        self.rejected = self.stored(SUNDAY, status="REJECTED")
        self.weekday = self.stored(TUESDAY)
        set_rules(register_weekends_allowed=False)

    def test_no_new_day_on_saturday_nor_sunday_for_anyone(self):
        before = self.rows()
        for user in (self.trainee, self.promoter_tutor):
            for day in (SATURDAY, SUNDAY):
                with self.subTest(user=user.role, day=day):
                    answer = self.add(day, "14:00", "15:00", 422, user)
                    self.assert_rule(answer, "ENTRY_ON_WEEKEND", "date")
        self.assertEqual(self.rows(), before)
        for day in (FRIDAY, MONDAY):
            self.add(day)

    def test_an_entry_already_there_is_corrected_while_the_date_stays(self):
        for user in (self.trainee, self.promoter_tutor):
            with self.subTest(user=user.role):
                version = rows(RegisterEntry).get(pk=self.weekend["id"]).version
                fixed = self.change(self.weekend, SATURDAY, "10:00", "13:00", user=user)
                self.assertEqual((fixed["minutes"], fixed["version"]), (180, version + 1))
        fixed = self.change(self.rejected, SUNDAY, "09:00", "10:00")
        self.assertEqual((fixed["status"], fixed["date"]), ("PENDING", SUNDAY))

    def test_moving_to_a_weekend_day_is_refused(self):
        before = self.rows()
        for entry, day in (
            (self.weekday, SATURDAY),
            (self.weekend, SUNDAY),
            (self.rejected, SATURDAY),
        ):
            with self.subTest(day=day):
                answer = self.change(entry, day, "14:00", "15:00", 422)
                self.assert_rule(answer, "ENTRY_ON_WEEKEND", "date")
        self.assertEqual(self.rows(), before)

    def test_moving_away_and_not_back(self):
        self.change(self.weekend, FRIDAY)
        self.assert_rule(self.change(self.weekend, SATURDAY, status=422), "ENTRY_ON_WEEKEND")

    def test_what_is_there_counts_can_be_approved_and_deleted(self):
        seen = {"entries": [self.weekend]}
        self.ok(self.host_tutor, "POST", self.base + "/approvals", seen, 204)
        found = self.ok(self.trainee, "GET", self.base)
        self.assertEqual((found["loggedMinutes"], found["approvedMinutes"]), (240, 120))
        path = f"{self.entries}/{self.rejected['id']}"
        self.ok(self.trainee, "DELETE", path, status=204)
        self.assert_rule(self.add(SUNDAY, status=422), "ENTRY_ON_WEEKEND")

    def test_allowed_again(self):
        set_rules(register_weekends_allowed=True)
        self.add(SUNDAY)


class DeadlineTests(RulesTestCase):
    def test_zero_days_is_today_only(self):
        set_rules(register_entry_deadline_days=0)
        self.add(WEDNESDAY)
        answer = self.add(TUESDAY, status=422)
        self.assert_rule(answer, "ENTRY_DEADLINE_EXPIRED", "date", limit=0)
        self.assertIn("0", answer["detail"])

    def test_calendar_days_the_last_one_included(self):
        set_rules(register_entry_deadline_days=4)
        # Saturday is 4 days before Wednesday, the weekend counts.
        self.add(SATURDAY)
        for user in (self.trainee, self.promoter_tutor):
            answer = self.add(FRIDAY, status=422, user=user)
            self.assert_rule(answer, "ENTRY_DEADLINE_EXPIRED", "date", limit=4)
            self.assertIn("4", answer["detail"])

    def test_today_is_the_italian_day(self):
        set_rules(register_entry_deadline_days=0)
        # 23:30 UTC of the 11th is already the 12th in Italy.
        with frozen_at(datetime(2026, 3, 11, 23, 30, tzinfo=UTC)):
            self.add("2026-03-12")
            answer = self.add(WEDNESDAY, status=422)
            self.assert_rule(answer, "ENTRY_DEADLINE_EXPIRED", limit=0)

    def test_an_expired_day_is_corrected_only_keeping_its_date(self):
        old = self.stored(FRIDAY, status="REJECTED")
        other = self.stored(WEDNESDAY)
        set_rules(register_entry_deadline_days=1)
        fixed = self.change(old, FRIDAY, "10:00", "12:00")
        self.assertEqual((fixed["status"], fixed["date"]), ("PENDING", FRIDAY))
        for entry in (old, other):
            answer = self.change(entry, MONDAY, "14:00", "15:00", 422)
            self.assert_rule(answer, "ENTRY_DEADLINE_EXPIRED", "date", limit=1)
        self.change(old, TUESDAY, "14:00", "15:00")  # Within the term.
        self.ok(self.trainee, "DELETE", f"{self.entries}/{other['id']}", status=204)

    def test_never_before_the_start_whatever_the_term(self):
        rows(Internship).filter(pk=self.active.pk).update(
            started_at=datetime(2026, 3, 9, 8, tzinfo=UTC)
        )
        set_rules(register_entry_deadline_days=365)
        self.assert_rule(self.add(FRIDAY, status=422), "ENTRY_BEFORE_START")


class DailyLimitTests(RulesTestCase):
    def assert_over(self, answer, limit):
        self.assert_rule(answer, "ENTRY_DAILY_LIMIT_EXCEEDED", "endTime", limit=limit)

    def test_the_sum_of_the_day_up_to_the_limit_included(self):
        set_rules(register_max_hours_per_day=4)
        self.add(TUESDAY, "09:00", "11:00")
        self.add(TUESDAY, "14:00", "16:00")
        answer = self.add(TUESDAY, "17:00", "17:01", 422)
        self.assert_over(answer, 4)
        self.assertEqual(answer["detail"], "Puoi registrare al massimo 4 ore al giorno")
        self.assert_over(self.add(TUESDAY, "17:00", "18:00", 422, self.promoter_tutor), 4)
        self.add(MONDAY, "09:00", "13:00")  # Each day has its own.

    def test_one_hour_in_the_singular(self):
        set_rules(register_max_hours_per_day=1)
        answer = self.add(TUESDAY, "09:00", "10:01", 422)
        self.assertEqual(answer["detail"], "Puoi registrare al massimo 1 ora al giorno")

    def test_a_rejected_entry_counts_again_once_corrected(self):
        rejected = self.stored(TUESDAY, 9, 12, status="REJECTED")
        self.add(TUESDAY, "14:00", "17:00")
        set_rules(register_max_hours_per_day=4)
        self.assert_over(self.change(rejected, TUESDAY, "09:00", "11:00", 422), 4)
        self.change(rejected, TUESDAY, "09:00", "10:00")

    def test_a_day_already_over_can_be_corrected_without_growing(self):
        first = self.stored(TUESDAY, 9, 13)
        self.stored(TUESDAY, 14, 18, status="APPROVED")
        set_rules(register_max_hours_per_day=6)
        self.change(first, TUESDAY, "08:00", "12:00")  # The same minutes.
        self.change(first, TUESDAY, "08:00", "11:00")  # Fewer, still over.
        self.assert_over(self.change(first, TUESDAY, "08:00", "11:01", 422), 6)
        self.assert_over(self.add(TUESDAY, "19:00", "19:30", 422), 6)

    def test_moved_to_a_day_over_the_limit(self):
        entry = self.stored(MONDAY, 9, 10)
        self.stored(TUESDAY, 9, 13)
        set_rules(register_max_hours_per_day=4)
        self.assert_over(self.change(entry, TUESDAY, "14:00", "15:00", 422), 4)


class OrderTests(RulesTestCase):
    """Two rules broken at once: the one that comes first in the contract answers."""

    def test_the_order_of_the_checks(self):
        rows(Internship).filter(pk=self.active.pk).update(
            started_at=datetime(2026, 3, 9, 8, tzinfo=UTC)
        )
        self.stored(TUESDAY, 9, 13)
        set_rules(
            register_max_hours_per_day=4,
            register_weekends_allowed=False,
            register_entry_deadline_days=1,
        )
        for code, status, day, start, end in (
            # In the future and on a weekend.
            ("ENTRY_IN_FUTURE", 422, "2026-03-14", "11:00", "10:00"),
            # Before the start, on a weekend, expired.
            ("ENTRY_BEFORE_START", 422, SATURDAY, "11:00", "10:00"),
            ("ENTRY_DEADLINE_EXPIRED", 422, MONDAY, "11:00", "10:00"),
            ("INVALID_TIME_RANGE", 422, TUESDAY, "11:00", "10:00"),
            ("ENTRY_OVERLAP", 409, TUESDAY, "12:00", "14:00"),
            ("ENTRY_DAILY_LIMIT_EXCEEDED", 422, TUESDAY, "14:00", "15:00"),
        ):
            with self.subTest(code=code):
                self.assertEqual(self.add(day, start, end, status)["code"], code)

    def test_weekend_before_deadline(self):
        set_rules(register_weekends_allowed=False, register_entry_deadline_days=0)
        self.assertEqual(self.add(SUNDAY, status=422)["code"], "ENTRY_ON_WEEKEND")

    def test_the_state_of_the_internship_comes_before_every_rule(self):
        set_rules(register_weekends_allowed=False, register_entry_deadline_days=0)
        self.active.status = "INTERRUPTED"
        save(self.active)
        self.assertEqual(self.add(SUNDAY, status=409)["code"], "INTERNSHIP_NOT_ACTIVE")
