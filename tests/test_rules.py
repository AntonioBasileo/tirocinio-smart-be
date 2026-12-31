"""Unit tests of the domain rules (no database)."""

from datetime import date, time

from django.test import SimpleTestCase

from tirocinio.rules import (
    RuleViolation,
    clean_skills,
    entry_minutes,
    is_register_approvable,
    is_student_email,
    overlaps,
)

TODAY = date(2026, 12, 30)


class StudentEmailTests(SimpleTestCase):
    def test_exact_domain_in_any_case(self):
        for email in ("a.b@studenti.unisa.it", "A@STUDENTI.UNISA.IT"):
            with self.subTest(email=email):
                self.assertTrue(is_student_email(email))

    def test_anything_else_is_rejected(self):
        for email in (
            "x@studenti.unisa.it.example.com",
            "x@evil-studenti.unisa.it",
            "x@sub.studenti.unisa.it",
            "x@unisa.it",
            "x@evil.com@studenti.unisa.it",
            "@studenti.unisa.it",
            "studenti.unisa.it",
            "x@studenti.unisa.it ",
            "",
        ):
            with self.subTest(email=email):
                self.assertFalse(is_student_email(email))


class SkillTests(SimpleTestCase):
    def assert_violation(self, code, skills):
        with self.assertRaises(RuleViolation) as caught:
            clean_skills(skills)
        self.assertEqual(caught.exception.code, code)

    def test_trims_drops_blanks_and_case_insensitive_duplicates_keeping_order(self):
        self.assertEqual(
            clean_skills(["  Java ", "", "   ", "python", "JAVA", "Python"]), ["Java", "python"]
        )

    def test_at_most_30(self):
        skills = [f"s{n}" for n in range(30)]
        self.assertEqual(clean_skills(skills), skills)
        self.assert_violation("TOO_MANY_SKILLS", [*skills, "one more"])

    def test_duplicates_do_not_count_towards_the_limit(self):
        skills = [f"s{n}" for n in range(30)]
        self.assertEqual(len(clean_skills(skills + [s.upper() for s in skills])), 30)

    def test_at_most_50_characters_after_trimming(self):
        self.assertEqual(clean_skills([f"  {'a' * 50}  "]), ["a" * 50])
        self.assert_violation("SKILL_TOO_LONG", ["a" * 51])


class RegisterRuleTests(SimpleTestCase):
    def assert_violation(self, code, day, start, end):
        with self.assertRaises(RuleViolation) as caught:
            entry_minutes(day, start, end, TODAY)
        self.assertEqual(caught.exception.code, code)

    def test_minutes_of_a_valid_entry(self):
        self.assertEqual(entry_minutes(TODAY, time(9, 15), time(13, 0), TODAY), 225)

    def test_from_the_first_day_of_the_internship(self):
        first = date(2026, 12, 10)
        for day in (first, TODAY):
            self.assertEqual(entry_minutes(day, time(9), time(10), TODAY, first), 60)
        with self.assertRaises(RuleViolation) as caught:
            entry_minutes(date(2026, 12, 9), time(9), time(10), TODAY, first)
        self.assertEqual(caught.exception.code, "ENTRY_BEFORE_START")

    def test_without_a_first_day_any_past_day(self):
        for extra in ((), (None,)):
            self.assertEqual(entry_minutes(date(2000, 1, 1), time(9), time(10), TODAY, *extra), 60)

    def test_the_future_is_refused_first(self):
        with self.assertRaises(RuleViolation) as caught:
            entry_minutes(date(2026, 12, 31), time(9), time(10), TODAY, date(2027, 1, 2))
        self.assertEqual(caught.exception.code, "ENTRY_IN_FUTURE")

    def test_future_date(self):
        self.assert_violation("ENTRY_IN_FUTURE", date(2026, 12, 31), time(9), time(10))

    def test_end_before_or_equal_to_start(self):
        self.assert_violation("INVALID_TIME_RANGE", TODAY, time(10), time(9))
        self.assert_violation("INVALID_TIME_RANGE", TODAY, time(10), time(10))

    def test_overlaps_but_touching_ranges_are_allowed(self):
        nine_to_eleven = (time(9), time(11))
        for other, expected in (
            ((time(11), time(12)), False),
            ((time(8), time(9)), False),
            ((time(10), time(12)), True),
            ((time(8), time(9, 1)), True),
            ((time(9, 30), time(10)), True),
            ((time(8), time(12)), True),
            (nine_to_eleven, True),
        ):
            with self.subTest(other=other):
                self.assertIs(overlaps(*nine_to_eleven, *other), expected)
                self.assertIs(overlaps(*other, *nine_to_eleven), expected)

    def test_register_approval(self):
        self.assertTrue(is_register_approvable(["APPROVED"], 600, 600))
        self.assertFalse(is_register_approvable(["APPROVED"], 599, 600))
        self.assertFalse(is_register_approvable(["APPROVED", "PENDING"], 700, 600))
        self.assertFalse(is_register_approvable(["APPROVED", "REJECTED"], 700, 600))
