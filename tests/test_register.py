"""The attendance register, the hours notification and the feedback (contract §8-§10)."""

from datetime import UTC, date, datetime, timedelta

from tests.support import frozen_at
from tests.world import WorldTestCase, entry_body, make_entry
from tirocinio.models import Internship, Notification, RegisterEntry


class RegisterTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.active = self.internship("ACTIVE", professor_approved_at="2026-01-01T00:00:00Z")
        self.base = f"/api/internships/{self.active.id}/register"
        self.entries = self.base + "/entries"

    def add(self, start="09:00", end="11:00", user=None, **fields):
        body = entry_body(start, end, **fields)
        return self.ok(user or self.student, "POST", self.entries, body, 201)

    def read(self, user=None):
        return self.ok(user or self.student, "GET", self.base)

    def approve(self, *entries, status=204):
        seen = [{"id": e["id"], "version": e["version"]} for e in entries]
        return self.ok(self.delegate, "POST", self.base + "/approvals", {"entries": seen}, status)

    def reject(self, entry, reason="Errata"):
        path = f"{self.entries}/{entry['id']}/reject"
        body = {"version": entry["version"], "reason": reason}
        self.ok(self.delegate, "POST", path, body, 204)

    def final(self, minutes, code=None):
        path = self.base + "/final-approval"
        body = {"approvedMinutes": minutes}
        if code:
            self.refused(self.professor, "POST", path, 409, code, body)
        else:
            self.ok(self.professor, "POST", path, body, 204)

    def current(self, entry):
        return next(e for e in self.read()["entries"] if e["id"] == entry["id"])


class EntryTests(RegisterTestCase):
    def test_an_entry_of_the_student_or_of_the_professor(self):
        mine = self.add()
        self.assertEqual(
            (mine["minutes"], mine["version"], mine["status"], mine["startTime"]),
            (120, 1, "PENDING", "09:00"),
        )
        self.assertEqual(mine["createdBy"]["role"], "STUDENT")
        theirs = self.add("14:00", "15:30", self.professor)
        self.assertEqual(theirs["createdBy"]["id"], str(self.professor.id))
        for user in (self.student, self.professor, self.delegate):
            found = self.read(user)
            self.assertEqual(
                (found["requiredMinutes"], found["loggedMinutes"], found["approvedMinutes"]),
                (240, 210, 0),
            )
            self.assertIsNone(found["finalApproval"])
            self.assertEqual([e["id"] for e in found["entries"]], [mine["id"], theirs["id"]])

    def test_entries_are_ordered_by_date_and_start(self):
        third = self.add("08:00", "09:00", day=date(2026, 3, 11))
        second = self.add("14:00", "15:00")
        first = self.add("08:00", "09:00")
        self.assertEqual(
            [e["id"] for e in self.read()["entries"]], [first["id"], second["id"], third["id"]]
        )

    def test_overlaps(self):
        self.add("09:00", "11:00")
        for start, end in (
            ("09:00", "11:00"),
            ("08:00", "09:01"),
            ("10:59", "12:00"),
            ("09:30", "10:00"),
            ("08:00", "12:00"),
        ):
            with self.subTest(start=start, end=end):
                body = entry_body(start, end)
                self.refused(self.student, "POST", self.entries, 409, "ENTRY_OVERLAP", body)
        self.add("08:00", "09:00")  # Touching.
        self.add("11:00", "12:00")
        self.add("09:00", "11:00", day=date(2026, 3, 11))
        self.assertEqual(RegisterEntry.objects.count(), 4)

    def test_a_change_cannot_overlap_another_but_can_overlap_itself(self):
        first = self.add("09:00", "11:00")
        second = self.add("12:00", "13:00")
        path = f"{self.entries}/{second['id']}"
        self.refused(self.student, "PUT", path, 409, "ENTRY_OVERLAP", entry_body("10:00", "12:30"))
        self.assertEqual(self.current(second)["version"], 1)
        changed = self.ok(self.student, "PUT", path, entry_body("12:30", "13:30"))
        self.assertEqual((changed["version"], changed["minutes"]), (2, 60))
        self.assertEqual(self.current(first)["version"], 1)

    def test_time_and_date_rules(self):
        for body, code in (
            (entry_body("11:00", "11:00"), "INVALID_TIME_RANGE"),
            (entry_body("11:00", "09:00"), "INVALID_TIME_RANGE"),
            (entry_body(day=date(2099, 1, 1)), "ENTRY_IN_FUTURE"),
        ):
            with self.subTest(code=code, body=body):
                self.refused(self.student, "POST", self.entries, 422, code, body)
        self.assertFalse(RegisterEntry.objects.exists())

    def test_today_is_the_italian_day(self):
        self.bearer(self.student)
        with frozen_at(datetime(2026, 6, 30, 22, 30, tzinfo=UTC)):  # 00:30 of 1 July in Italy.
            self.add(day=date(2026, 7, 1))
            body = entry_body(day=date(2026, 7, 2))
            self.refused(self.student, "POST", self.entries, 422, "ENTRY_IN_FUTURE", body)

    def test_malformed_fields(self):
        good = entry_body()
        for field, value in (
            ("date", "10/03/2026"),
            ("date", "2026-02-30"),
            ("startTime", "9:00"),
            ("startTime", "24:00"),
            ("endTime", "11:60"),
            ("endTime", "11:00:00"),
            ("activity", "  "),
            ("activity", "x" * 1001),
            ("activity", "a\x00b"),
        ):
            with self.subTest(field=field, value=value[:20]):
                body = good | {field: value}
                self.refused(
                    self.student,
                    "POST",
                    self.entries,
                    422,
                    "VALIDATION_ERROR",
                    body,
                    field=field,
                )
        self.assertFalse(RegisterEntry.objects.exists())

    def test_delete(self):
        entry = self.add()
        path = f"{self.entries}/{entry['id']}"
        self.ok(self.professor, "DELETE", path, status=204)
        self.refused(self.student, "DELETE", path, 404, "NOT_FOUND")
        self.refused(self.student, "PUT", path, 404, "NOT_FOUND", entry_body())


class ApprovalTests(RegisterTestCase):
    def test_approval_of_all_locks_and_raises_the_version(self):
        first, second = self.add(), self.add("12:00", "13:00")
        self.approve(first, second)
        found = self.read()
        self.assertEqual(
            [(e["status"], e["version"]) for e in found["entries"]], [("APPROVED", 2)] * 2
        )
        self.assertTrue(all(e["approvedAt"] for e in found["entries"]))
        self.assertEqual((found["approvedMinutes"], found["loggedMinutes"]), (180, 180))
        path = f"{self.entries}/{first['id']}"
        self.refused(self.student, "PUT", path, 409, "ENTRY_LOCKED", entry_body("15:00", "16:00"))
        self.refused(self.professor, "DELETE", path, 409, "ENTRY_LOCKED")

    def test_a_changed_entry_is_not_approved_and_nothing_else_is(self):
        first, second = self.add(), self.add("12:00", "13:00")
        self.ok(self.student, "PUT", f"{self.entries}/{second['id']}", entry_body("12:00", "14:00"))
        body = {"entries": [{"id": e["id"], "version": 1} for e in (first, second)]}
        self.refused(self.delegate, "POST", self.base + "/approvals", 409, "ENTRY_CHANGED", body)
        self.assertEqual({e["status"] for e in self.read()["entries"]}, {"PENDING"})
        self.approve(self.current(first), self.current(second))

    def test_deleted_or_already_decided_entries(self):
        deleted, approved, rejected = (
            self.add(),
            self.add("12:00", "13:00"),
            self.add("14:00", "15:00"),
        )
        self.ok(self.student, "DELETE", f"{self.entries}/{deleted['id']}", status=204)
        self.approve(approved)
        self.reject(rejected)
        for entry, version, code in (
            (deleted, 1, "ENTRY_CHANGED"),
            (approved, 1, "ENTRY_CHANGED"),
            (approved, 2, "ENTRY_LOCKED"),
            (rejected, 1, "ENTRY_CHANGED"),
            (rejected, 2, "ENTRY_CHANGED"),
        ):
            seen = {"id": entry["id"], "version": version}
            with self.subTest(code=code, version=version):
                self.refused(
                    self.delegate,
                    "POST",
                    self.base + "/approvals",
                    409,
                    code,
                    {"entries": [seen]},
                )
                self.refused(
                    self.delegate,
                    "POST",
                    f"{self.entries}/{entry['id']}/reject",
                    409,
                    code,
                    {"version": version, "reason": "no"},
                )

    def test_rejected_entries_do_not_count_and_a_correction_waits_again(self):
        entry = self.add()
        self.reject(entry)
        found = self.current(entry)
        self.assertEqual(
            (found["status"], found["rejectionReason"], found["version"]),
            ("REJECTED", "Errata", 2),
        )
        self.assertEqual(self.read()["loggedMinutes"], 0)
        fixed = self.ok(self.student, "PUT", f"{self.entries}/{entry['id']}", entry_body())
        self.assertEqual(
            (fixed["status"], fixed["rejectionReason"], fixed["version"]), ("PENDING", None, 3)
        )

    def test_approval_bodies(self):
        path = self.base + "/approvals"
        for body in (
            {"entries": []},
            {},
            {"entries": [{"id": "x", "version": 1}]},
            {"entries": [{"id": str(self.active.id), "version": 0}]},
            {"entries": [{"id": str(self.active.id), "version": "1"}]},
        ):
            with self.subTest(body=body):
                self.refused(self.delegate, "POST", path, 422, "VALIDATION_ERROR", body)


class RegisterRuleTests(RegisterTestCase):
    def test_no_overlap_with_an_approved_entry_but_with_a_rejected_one(self):
        approved, rejected = self.add("09:00", "11:00"), self.add("12:00", "13:00")
        self.approve(approved)
        self.reject(rejected)
        body = entry_body("10:00", "10:30")
        self.refused(self.student, "POST", self.entries, 409, "ENTRY_OVERLAP", body)
        self.add("12:00", "13:00")
        # The rejected one cannot be corrected onto hours taken meanwhile.
        path = f"{self.entries}/{rejected['id']}"
        body = entry_body("12:30", "14:00")
        self.refused(self.student, "PUT", path, 409, "ENTRY_OVERLAP", body)
        self.assertEqual(self.current(rejected)["status"], "REJECTED")

    def test_a_rejected_entry_can_be_deleted(self):
        entry = self.add()
        self.reject(entry)
        self.ok(self.student, "DELETE", f"{self.entries}/{entry['id']}", status=204)
        self.assertFalse(RegisterEntry.objects.exists())

    def test_a_rejection_needs_a_reason(self):
        entry = self.add()
        path = f"{self.entries}/{entry['id']}/reject"
        for body in ({"version": 1}, {"version": 1, "reason": "  "}):
            with self.subTest(body=body):
                self.refused(self.delegate, "POST", path, 422, "VALIDATION_ERROR", body)
        self.assertEqual(self.current(entry)["status"], "PENDING")

    def test_one_entry_of_another_register_and_nothing_is_approved(self):
        entry = self.add()
        other = make_entry(self.internship("ACTIVE", self.other_student, self.other_professor))
        seen = [{"id": i, "version": 1} for i in (entry["id"], str(other.id))]
        self.refused(
            self.delegate,
            "POST",
            self.base + "/approvals",
            409,
            "ENTRY_CHANGED",
            {"entries": seen},
        )
        self.assertEqual(set(RegisterEntry.objects.values_list("status", flat=True)), {"PENDING"})

    def test_who_cannot_write_or_read(self):
        entry = self.add()
        path = f"{self.entries}/{entry['id']}"
        for user, status, code in (
            (self.admin, 403, "FORBIDDEN"),
            (self.delegate, 403, "FORBIDDEN"),
            (self.other_student, 404, "NOT_FOUND"),
            (self.other_professor, 404, "NOT_FOUND"),
        ):
            with self.subTest(user=user.email):
                body = entry_body("15:00", "16:00")
                self.refused(user, "POST", self.entries, status, code, body)
                self.refused(user, "PUT", path, status, code, body)
                self.refused(user, "DELETE", path, status, code)
        for user in (self.student, self.professor, self.admin, self.other_delegate):
            with self.subTest(approver=user.email):
                seen = {"entries": [{"id": entry["id"], "version": 1}]}
                status = 404 if user == self.other_delegate else 403
                response = self.call(user, "POST", self.base + "/approvals", seen)
                self.assertEqual(response.status_code, status, response.content)
        self.refused(self.admin, "GET", self.base, 403, "FORBIDDEN")
        self.assertEqual(self.current(entry)["version"], 1)


class StartDayTests(RegisterTestCase):
    """Entries only from the day the internship became active, as dated in Italy."""

    NOW = datetime(2026, 3, 20, 12, tzinfo=UTC)

    def setUp(self):
        super().setUp()
        self.start_at(datetime(2026, 3, 10, 8, tzinfo=UTC))

    def start_at(self, instant):
        Internship.objects.filter(pk=self.active.pk).update(started_at=instant)

    def written(self):
        return (
            list(RegisterEntry.objects.order_by("pk").values()),
            list(Notification.objects.order_by("pk").values()),
        )

    def assert_too_early(self, user, method, path, day, start="09:00", end="11:00"):
        before = self.written()
        body = entry_body(start, end, day=day)
        self.refused(user, method, path, 422, "ENTRY_BEFORE_START", body)
        self.assertEqual(self.written(), before)

    def test_adding_and_changing(self):
        first, today = date(2026, 3, 10), self.NOW.date()
        with frozen_at(self.NOW):
            for user, hours in ((self.student, "09"), (self.professor, "14")):
                start, end = f"{hours}:00", f"{hours}:30"
                with self.subTest(role=user.role):
                    before = date(2026, 3, 9)
                    self.assert_too_early(user, "POST", self.entries, before, start, end)
                    entry = self.add(start, end, user, day=first)
                    self.add(start, end, user, day=today)
                    path = f"{self.entries}/{entry['id']}"
                    self.assert_too_early(user, "PUT", path, before, start, end)
                    for day in (date(2026, 3, 11), first):
                        self.ok(user, "PUT", path, entry_body(start, end, day=day))

    def test_it_would_have_reached_the_hours(self):
        """A refused entry does not count, and does not notify."""
        with frozen_at(self.NOW):
            self.assert_too_early(
                self.student, "POST", self.entries, date(2026, 3, 9), "09:00", "18:00"
            )
        self.assertFalse(Notification.objects.exists())

    def test_the_first_day_is_the_italian_one(self):
        for started, first in (
            (datetime(2026, 3, 9, 23, 30, tzinfo=UTC), date(2026, 3, 10)),  # Winter time.
            (datetime(2026, 3, 10, 22, 30, tzinfo=UTC), date(2026, 3, 10)),  # 23:30 in Italy.
            (datetime(2026, 6, 30, 22, 30, tzinfo=UTC), date(2026, 7, 1)),  # Summer time.
            (datetime(2026, 6, 30, 21, 30, tzinfo=UTC), date(2026, 6, 30)),
        ):
            now = datetime(2026, 7, 15, 12, tzinfo=UTC)
            self.start_at(started)
            RegisterEntry.objects.all().delete()
            self._bearers.clear()
            with self.subTest(started=started), frozen_at(now):
                before = first - timedelta(days=1)
                self.assert_too_early(self.student, "POST", self.entries, before)
                self.add(day=first)

    def test_an_entry_from_before_the_start(self):
        """Already there: it cannot be changed where it is; the rest works as before."""
        old = make_entry(self.active, 9, 13, day=date(2026, 3, 9))
        other = make_entry(self.active, 14, 15, day=date(2026, 3, 9))
        path = f"{self.entries}/{old.id}"
        with frozen_at(self.NOW):
            for user in (self.student, self.professor):
                self.assert_too_early(user, "PUT", path, old.date, "09:00", "12:00")
            self.ok(self.student, "DELETE", f"{self.entries}/{other.id}", status=204)
            self.approve({"id": str(old.id), "version": 1})
            self.final(240)

    def test_moving_an_old_entry_after_the_start(self):
        old = make_entry(self.active, day=date(2026, 3, 9))
        with frozen_at(self.NOW):
            body = entry_body(day=date(2026, 3, 10))
            self.ok(self.student, "PUT", f"{self.entries}/{old.id}", body)

    def test_an_internship_not_active_answers_first(self):
        Internship.objects.filter(pk=self.active.pk).update(status="INTERRUPTED")
        body = entry_body(day=date(2026, 3, 9))
        with frozen_at(self.NOW):
            self.refused(self.student, "POST", self.entries, 409, "INTERNSHIP_NOT_ACTIVE", body)

    def test_the_real_approval_and_a_new_internship_after_an_interruption(self):
        Internship.objects.all().delete()
        for started in (self.NOW - timedelta(days=5), self.NOW):
            self._bearers.clear()
            with self.subTest(started=started), frozen_at(started):
                body = {"offerId": str(self.offer.id)}
                made = self.ok(self.student, "POST", "/api/internships", body, 201)
                path = f"/api/internships/{made['id']}"
                self.ok(self.professor, "POST", path + "/approve")
                self.ok(self.delegate, "POST", path + "/approve")
                self.entries = path + "/register/entries"
                before = started.date() - timedelta(days=1)
                self.assert_too_early(self.student, "POST", self.entries, before)
                self.add(day=started.date())
                self.ok(self.admin, "POST", path + "/interrupt", {"reason": "x"})


class FinalApprovalTests(RegisterTestCase):
    def test_only_with_enough_approved_hours_and_nothing_waiting(self):
        first = self.add("09:00", "11:00")
        self.final(0, "REGISTER_NOT_APPROVABLE")
        self.approve(first)
        self.final(120, "REGISTER_NOT_APPROVABLE")  # Below the required hours.
        second = self.add("12:00", "14:00")
        self.final(120, "REGISTER_NOT_APPROVABLE")  # Logged, not approved.
        self.approve(second)
        third = self.add("15:00", "16:00")
        self.final(240, "REGISTER_NOT_APPROVABLE")
        self.reject(third)
        self.final(240, "REGISTER_NOT_APPROVABLE")
        self.final(999, "REGISTER_NOT_APPROVABLE")  # It wins over REGISTER_CHANGED.
        self.ok(self.student, "DELETE", f"{self.entries}/{third['id']}", status=204)
        self.final(239, "REGISTER_CHANGED")
        self.final(240)

        found = self.read()
        self.assertEqual(found["finalApproval"]["professorId"], str(self.professor.id))
        done = self.ok(self.student, "GET", f"/api/internships/{self.active.id}")
        self.assertEqual((done["status"], done["approvedMinutes"]), ("COMPLETED", 240))
        self.assertIsNotNone(done["completedAt"])
        self.final(240, "INTERNSHIP_NOT_ACTIVE")


class InactiveInternshipTests(RegisterTestCase):
    def setUp(self):
        super().setUp()
        self.entry = make_entry(self.active)
        self.path = f"{self.entries}/{self.entry.id}"

    def writes(self):
        seen = {"entries": [{"id": str(self.entry.id), "version": 1}]}
        return (
            (self.student, "POST", self.entries, entry_body("14:00", "15:00")),
            (self.student, "PUT", self.path, entry_body()),
            (self.professor, "DELETE", self.path, None),
            (self.delegate, "POST", self.base + "/approvals", seen),
            (self.delegate, "POST", self.path + "/reject", {"version": 1, "reason": "no"}),
            (self.professor, "POST", self.base + "/final-approval", {"approvedMinutes": 0}),
        )

    def set_status(self, status):
        self.active.status = status
        self.active.save()

    def test_nothing_is_written_unless_active(self):
        for status in ("PENDING_COMPANY", "COMPLETED", "CANCELLED"):
            self.set_status(status)
            for user, method, path, body in self.writes():
                with self.subTest(status=status, method=method, path=path):
                    self.refused(user, method, path, 409, "INTERNSHIP_NOT_ACTIVE", body)
        self.entry.refresh_from_db()
        self.assertEqual((self.entry.status, self.entry.version), ("PENDING", 1))
        self.assertEqual(RegisterEntry.objects.count(), 1)

    def test_malformed_fields_come_first(self):
        self.set_status("COMPLETED")
        body = entry_body() | {"startTime": "x"}
        self.refused(self.student, "POST", self.entries, 422, "VALIDATION_ERROR", body)

    def test_an_entry_that_does_not_exist_is_404_first(self):
        """Contract §8: checked after 404; PUT and DELETE of a missing entry answer 404."""
        self.set_status("COMPLETED")
        path = f"{self.entries}/{self.active.id}"
        for method, body in (("PUT", entry_body()), ("DELETE", None)):
            with self.subTest(method=method):
                self.refused(self.student, method, path, 404, "NOT_FOUND", body)

    def test_it_comes_before_the_rules_on_dates_times_and_overlaps(self):
        """Contract 0.7 §8: after 401, 403, 404 and the 422 on the form of the fields only."""
        make_entry(self.active, 14, 15)
        self.set_status("COMPLETED")
        for name, body in (
            ("range", entry_body("11:00", "09:00")),
            ("future", entry_body(day=date(2099, 1, 1))),
            ("overlap", entry_body("14:00", "15:00")),
        ):
            for method, path in (("POST", self.entries), ("PUT", self.path)):
                with self.subTest(rule=name, method=method):
                    self.refused(self.student, method, path, 409, "INTERNSHIP_NOT_ACTIVE", body)


class HoursNotificationTests(RegisterTestCase):
    def notifications(self):
        return self.ok(self.student, "GET", "/api/notifications")

    def test_once_when_the_logged_hours_reach_the_required_ones(self):
        self.add("09:00", "12:00")
        self.assertEqual(self.notifications(), [])
        last = self.add("13:00", "14:00", self.professor)
        (notification,) = self.notifications()
        self.assertEqual(
            (notification["type"], notification["internshipId"]),
            ("HOURS_REACHED", str(self.active.id)),
        )
        self.assertIsNone(notification["offerTitle"])
        self.ok(self.student, "DELETE", f"{self.entries}/{last['id']}", status=204)
        self.add("13:00", "16:00")
        self.assertEqual(len(self.notifications()), 1)
        self.assertEqual(self.ok(self.professor, "GET", "/api/notifications"), [])

    def test_reached_by_changing_an_entry(self):
        entry = self.add("09:00", "10:00")
        self.ok(self.student, "PUT", f"{self.entries}/{entry['id']}", entry_body("09:00", "13:00"))
        self.assertEqual(len(self.notifications()), 1)

    def test_mark_read(self):
        self.add("09:00", "13:00")
        (notification,) = self.notifications()
        path = f"/api/notifications/{notification['id']}/read"
        self.ok(self.student, "POST", path, status=204)
        read_at = self.notifications()[0]["readAt"]
        self.assertIsNotNone(read_at)
        self.ok(self.student, "POST", path, status=204)
        self.assertEqual(self.notifications()[0]["readAt"], read_at)

    def test_at_most_50_the_newest_first(self):
        for hour in range(51):
            with frozen_at(datetime(2026, 1, 1 + hour // 24, hour % 24, tzinfo=UTC)):
                Notification.objects.create(user=self.student, type="HOURS_REACHED")
        found = self.notifications()
        self.assertEqual(len(found), 50)
        times = [n["createdAt"] for n in found]
        self.assertEqual(times, sorted(times, reverse=True))


class FeedbackTests(WorldTestCase):
    def test_only_while_active_or_completed(self):
        internship = self.internship("PENDING_COMPANY")
        path = f"/api/internships/{internship.id}/feedback"
        body = {"text": "Bene"}
        for status in ("PENDING_COMPANY", "REJECTED", "CANCELLED"):
            fields = {"status": status, "professor_approved_at": datetime(2026, 1, 1, tzinfo=UTC)}
            Internship.objects.filter(pk=internship.pk).update(**fields)
            with self.subTest(status=status):
                self.refused(self.delegate, "POST", path, 409, "INTERNSHIP_NOT_ACTIVE", body)
        for status in ("ACTIVE", "COMPLETED"):
            Internship.objects.filter(pk=internship.pk).update(status=status)
            self.ok(self.delegate, "POST", path, body, 201)
        texts = self.ok(self.professor, "GET", path)
        self.assertEqual(len(texts), 2)
        self.assertGreaterEqual(texts[0]["createdAt"], texts[1]["createdAt"])

    def test_text_limits(self):
        internship = self.internship()
        path = f"/api/internships/{internship.id}/feedback"
        for text in ("", "  ", "x" * 5001):
            with self.subTest(length=len(text)):
                self.refused(
                    self.delegate,
                    "POST",
                    path,
                    422,
                    "VALIDATION_ERROR",
                    {"text": text},
                    field="text",
                )
        self.ok(self.delegate, "POST", path, {"text": "x" * 5000}, 201)
