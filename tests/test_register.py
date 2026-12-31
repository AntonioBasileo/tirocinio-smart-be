"""The attendance register, the hours notification and the feedback (contract §8-§10)."""

from datetime import UTC, date, datetime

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
