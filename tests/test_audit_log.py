"""The register of the actions of the administrators (decision of the user, contract 0.10 §4)."""

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.db import connection
from django.db.models import QuerySet
from django.utils import timezone

from tests.browser import Browser
from tests.support import make_user
from tests.world import WorldTestCase, make_student, offer_body
from tirocinio.models import (
    AuditLogEntry,
    Company,
    Internship,
    InternshipHoursSettings,
    Notification,
    Offer,
    OneTimeToken,
    Role,
    StudentProfile,
    User,
)

LOG = "/api/audit-log"
FIELDS = (
    "targetId",
    "targetEmail",
    "previousEmail",
    "companyName",
    "role",
    "agreementStatus",
    "offerStatus",
    "replacementProfessorId",
    "replacementProfessorEmail",
    "bachelorHours",
    "masterHours",
)


class AuditTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.bearer(self.admin)

    def entries(self, query=""):
        return self.ok(self.admin, "GET", f"{LOG}?size=100{query}")["items"]

    def assert_entry(self, entry, action, **fields):
        self.assertEqual(
            set(entry), {"id", "createdAt", "action", "actorId", "actorEmail", *FIELDS}
        )
        self.assertTrue(entry["id"] and entry["createdAt"])
        self.assertEqual(
            {k: v for k, v in entry.items() if k not in ("id", "createdAt")},
            dict.fromkeys(FIELDS)
            | {"action": action, "actorId": str(self.admin.id), "actorEmail": self.admin.email}
            | fields,
        )


class EveryActionTests(AuditTestCase):
    """Each scenario prepares what it needs and returns the request and, once the request has been
    answered, what the entry must hold."""

    def invited(self):
        return make_user("inv@unisa.it", Role.PROFESSOR, status="INVITED")

    def person(self, user):
        return {"targetId": str(user.id), "targetEmail": user.email, "role": user.role}

    def scenarios(self):
        company = f"/api/companies/{self.company.id}"
        student = f"/api/users/{self.student.id}"

        def invite():
            body = {"email": "new@unisa.it", "firstName": "A", "lastName": "B", "role": "ADMIN"}
            return (
                ("POST", "/api/users/invitations", body, 201),
                lambda: self.person(User.objects.get(email="new@unisa.it")),
            )

        def reinvite():
            user = self.invited()
            path = f"/api/users/{user.id}/invitation"
            return ("POST", path, None, 204), lambda: self.person(user)

        def deactivate():
            user = make_user("lonely@unisa.it", Role.PROFESSOR)
            path = f"/api/users/{user.id}/deactivate"
            return ("POST", path, {}, 200), lambda: self.person(user)

        def hand_over():
            body = {"replacementProfessorId": str(self.other_professor.id)}
            path = f"/api/users/{self.professor.id}/deactivate"
            return (
                ("POST", path, body, 200),
                lambda: (
                    self.person(self.professor)
                    | {
                        "replacementProfessorId": str(self.other_professor.id),
                        "replacementProfessorEmail": self.other_professor.email,
                    }
                ),
            )

        def reactivate():
            user = make_user("off@unisa.it", Role.PROFESSOR, status="DISABLED")
            path = f"/api/users/{user.id}/reactivate"
            return ("POST", path, None, 200), lambda: self.person(user)

        def erase():
            body = {"confirmEmail": self.student.email}
            return ("POST", student + "/erase", body, 204), lambda: {}

        def number():
            body = {"studentNumber": "0599"}
            return (
                ("PUT", student + "/student-number", body, 200),
                lambda: {"targetId": str(self.student.id), "targetEmail": self.student.email},
            )

        def create_company():
            delegate = {"email": "boss@new.test", "firstName": "A", "lastName": "B"}
            body = {"name": "Nuova", "vatNumber": "IT777", "delegate": delegate}
            return (
                ("POST", "/api/companies", body, 201),
                lambda: {
                    "targetId": str(Company.objects.get(name="Nuova").id),
                    "targetEmail": "boss@new.test",
                    "companyName": "Nuova",
                },
            )

        def replace():
            body = {"email": "next@acme.test", "firstName": "A", "lastName": "B"}
            return (
                ("PUT", company + "/delegate", body, 200),
                lambda: {
                    "targetId": str(self.company.id),
                    "targetEmail": "next@acme.test",
                    "previousEmail": "hr@acme.test",
                    "companyName": "Acme",
                },
            )

        def agreement():
            return (
                ("PUT", company + "/agreement", {"status": "INACTIVE"}, 200),
                lambda: {
                    "targetId": str(self.company.id),
                    "companyName": "Acme",
                    "agreementStatus": "INACTIVE",
                },
            )

        def interrupt():
            found = self.internship("ACTIVE")
            path = f"/api/internships/{found.id}/interrupt"
            return (
                ("POST", path, {"reason": "motivo riservato"}, 200),
                lambda: {"targetId": str(found.id), "targetEmail": self.student.email},
            )

        def hours():
            body = {"bachelor": 111, "master": 222}
            return (
                ("PUT", "/api/settings/internship-hours", body, 200),
                lambda: {"bachelorHours": 111, "masterHours": 222},
            )

        def create_offer():
            body = offer_body(companyId=str(self.company.id))
            return (
                ("POST", "/api/offers", body, 201),
                lambda: {
                    "targetId": str(Offer.objects.get(title="Sviluppo").id),
                    "companyName": "Acme",
                    "offerStatus": "OPEN",
                },
            )

        def update_offer():
            self.internship("PENDING_PROFESSOR")  # Removed by the closure.
            body = offer_body(status="CLOSED")
            return (
                ("PUT", f"/api/offers/{self.offer.id}", body, 200),
                lambda: {
                    "targetId": str(self.offer.id),
                    "companyName": "Acme",
                    "offerStatus": "CLOSED",
                },
            )

        return {
            "create_offer": ("OFFER_CREATED", create_offer),
            "update_offer": ("OFFER_UPDATED", update_offer),
            "invite": ("USER_INVITED", invite),
            "reinvite": ("INVITATION_RESENT", reinvite),
            "deactivate": ("USER_DEACTIVATED", deactivate),
            "hand_over": ("USER_DEACTIVATED", hand_over),
            "reactivate": ("USER_REACTIVATED", reactivate),
            "erase": ("STUDENT_ERASED", erase),
            "number": ("STUDENT_NUMBER_CHANGED", number),
            "create_company": ("COMPANY_CREATED", create_company),
            "replace": ("DELEGATE_REPLACED", replace),
            "agreement": ("AGREEMENT_CHANGED", agreement),
            "interrupt": ("INTERNSHIP_INTERRUPTED", interrupt),
            "hours": ("INTERNSHIP_HOURS_CHANGED", hours),
        }

    def state(self):
        return [
            list(model.objects.order_by("pk").values())
            for model in (
                User,
                StudentProfile,
                Company,
                Offer,
                Internship,
                InternshipHoursSettings,
                Notification,
                OneTimeToken,
                AuditLogEntry,
            )
        ]

    def test_every_action_is_covered(self):
        self.assertEqual(
            {action for action, _ in self.scenarios().values()}, set(AuditLogEntry.Action.values)
        )

    def check(self, name):
        action, scenario = self.scenarios()[name]
        (method, path, body, status), fields = scenario()
        self.ok(self.admin, method, path, body, status)
        (entry,) = self.entries()
        self.assert_entry(entry, action, **fields())

    def check_rollback(self, name):
        _, scenario = self.scenarios()[name]
        (method, path, body, _), _fields = scenario()
        before = self.state()
        with (
            mock.patch.object(AuditLogEntry.objects, "create", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            self.ok(self.admin, method, path, body, 500)
        self.assertEqual(self.state(), before)
        self.assertEqual(mail.outbox, [])


for _name in (
    "create_offer",
    "update_offer",
    "invite",
    "reinvite",
    "deactivate",
    "hand_over",
    "reactivate",
    "erase",
    "number",
    "create_company",
    "replace",
    "agreement",
    "interrupt",
    "hours",
):
    setattr(EveryActionTests, f"test_entry_of_{_name}", lambda self, n=_name: self.check(n))
    setattr(
        EveryActionTests,
        f"test_{_name}_is_undone_if_the_register_fails",
        lambda self, n=_name: self.check_rollback(n),
    )


class NothingToRecordTests(AuditTestCase):
    def test_what_changes_nothing(self):
        professor = make_user("off@unisa.it", Role.PROFESSOR, status="DISABLED")
        self.ok(self.admin, "POST", f"/api/users/{professor.id}/deactivate", {})
        agreement = f"/api/companies/{self.company.id}/agreement"
        self.ok(self.admin, "PUT", agreement, {"status": "ACTIVE"})
        number = f"/api/users/{self.student.id}/student-number"
        self.ok(self.admin, "PUT", number, {"studentNumber": "0512100001"})
        hours = self.ok(self.admin, "GET", "/api/settings/internship-hours")
        same = {"bachelor": hours["bachelor"], "master": hours["master"]}
        self.ok(self.admin, "PUT", "/api/settings/internship-hours", same)
        self.assertEqual(self.entries(), [])

    def test_refused_actions(self):
        done = self.internship("COMPLETED")
        user = f"/api/users/{self.professor.id}"
        student = f"/api/users/{self.student.id}"
        company = f"/api/companies/{self.company.id}"
        taken = {"email": self.admin.email, "firstName": "A", "lastName": "B"}
        for method, path, body, status in (
            ("POST", "/api/users/invitations", taken | {"role": "ADMIN"}, 409),
            ("POST", user + "/invitation", None, 409),
            ("POST", f"/api/users/{self.admin.id}/deactivate", {}, 409),
            ("POST", user + "/deactivate", {}, 409),
            ("POST", user + "/reactivate", None, 409),
            ("POST", student + "/erase", {"confirmEmail": "x@unisa.it"}, 422),
            ("PUT", student + "/student-number", {"studentNumber": "0512100002"}, 409),
            ("PUT", student + "/student-number", {"studentNumber": ""}, 422),
            ("PUT", user + "/student-number", {"studentNumber": "1"}, 404),
            ("POST", f"/api/internships/{done.id}/interrupt", {"reason": " "}, 422),
            ("POST", f"/api/internships/{self.admin.id}/interrupt", {"reason": "x"}, 404),
            ("POST", "/api/companies", {"name": "A", "vatNumber": "IT001", "delegate": taken}, 409),
            ("PUT", company + "/delegate", taken, 409),
            ("PUT", "/api/companies/nope/agreement", {"status": "INACTIVE"}, 404),
            ("POST", f"/api/internships/{done.id}/interrupt", {"reason": "x"}, 409),
            ("PUT", "/api/settings/internship-hours", {"bachelor": 0, "master": 1}, 422),
        ):
            with self.subTest(path=path, status=status):
                self.ok(self.admin, method, path, body, status)
        self.assertEqual(AuditLogEntry.objects.count(), 0)


class ErasedStudentTests(AuditTestCase):
    def rows(self):
        """Every row of every table, as lowercase text."""
        found = []
        with connection.cursor() as cursor:
            for table in connection.introspection.table_names(cursor):
                cursor.execute(f'SELECT * FROM "{table}"')  # noqa: S608  (names of the schema)
                found += [(table, str(row).lower()) for row in cursor.fetchall()]
        return found

    def test_nothing_about_the_student_is_left_anywhere(self):
        student = make_student(
            "zelinda.q@studenti.unisa.it",
            "0777123456",
            self.professor,
            first_name="Zelinda",
            last_name="Quarantotto",
        )
        base = f"/api/users/{student.id}"
        self.ok(self.admin, "PUT", base + "/student-number", {"studentNumber": "0777999999"})
        found = self.internship("ACTIVE", student)
        self.ok(self.admin, "POST", f"/api/internships/{found.id}/interrupt", {"reason": "Zelinda"})
        # The entries about somebody else keep their reference and address.
        theirs = self.internship("ACTIVE", self.other_student, self.other_professor)
        self.ok(self.admin, "POST", f"/api/internships/{theirs.id}/interrupt", {"reason": "x"})
        other = f"/api/users/{self.other_student.id}/student-number"
        self.ok(self.admin, "PUT", other, {"studentNumber": "0588"})
        entries = self.entries()
        self.assertEqual(
            [(e["targetId"], e["targetEmail"]) for e in entries],
            [
                (str(self.other_student.id), self.other_student.email),
                (str(theirs.id), self.other_student.email),
                (str(found.id), student.email),
                (str(student.id), student.email),
            ],
        )
        for number in ("0777123456", "0777999999", "0588", "0512100002"):
            self.assertNotIn(number, str(entries))
            self.assertNotIn(number, str(list(AuditLogEntry.objects.values())))
        self.tokens_for(student, Browser())
        self.ok(None, "POST", "/api/auth/password-reset/request", {"email": student.email}, 202)

        # The control: the search does find them while the student exists.
        before = str(self.rows())
        for trace in ("zelinda", student.email, "0777999999", student.id.hex, found.id.hex):
            self.assertIn(trace, before)

        with self.assertLogs(level="DEBUG") as logs:
            self.ok(self.admin, "POST", base + "/erase", {"confirmEmail": student.email}, 204)

        traces = (
            "zelinda",
            student.email,
            "quarantotto",
            "0777123456",
            "0777999999",
            str(student.id),
            student.id.hex,
            str(found.id),
            found.id.hex,
        )
        rows = self.rows()
        answer = self.ok(self.admin, "GET", LOG)
        for trace in traces:
            with self.subTest(trace=trace):
                self.assertEqual([t for t, row in rows if trace in row], [])
                self.assertNotIn(trace, str(answer).lower())
                self.assertNotIn(trace, "\n".join(logs.output).lower())

        erased, unrelated, their_interruption, interrupted, changed = answer["items"]
        self.assert_entry(erased, "STUDENT_ERASED")
        self.assertEqual([unrelated, their_interruption], entries[:2])
        self.assert_entry(interrupted, "INTERNSHIP_INTERRUPTED")
        self.assert_entry(changed, "STUDENT_NUMBER_CHANGED")


class ReplacementStillShownTests(AuditTestCase):
    def test_the_email_of_a_replacement_deactivated_later(self):
        body = {"replacementProfessorId": str(self.other_professor.id)}
        self.ok(self.admin, "POST", f"/api/users/{self.professor.id}/deactivate", body)
        third = make_user("prof3@unisa.it", Role.PROFESSOR)
        body = {"replacementProfessorId": str(third.id)}
        self.ok(self.admin, "POST", f"/api/users/{self.other_professor.id}/deactivate", body)
        first = self.entries()[-1]
        self.assertEqual(
            (first["replacementProfessorId"], first["replacementProfessorEmail"]),
            (str(self.other_professor.id), self.other_professor.email),
        )


class ReadingTests(AuditTestCase):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        self.ids = []
        for age, action in enumerate(
            ("USER_INVITED", "STUDENT_ERASED", "USER_INVITED", "AGREEMENT_CHANGED")
        ):
            row = AuditLogEntry.objects.create(
                action=action, actor_id=self.admin.pk, actor_email=self.admin.email
            )
            moment = now - timedelta(minutes=age)
            AuditLogEntry.objects.filter(pk=row.pk).update(created_at=moment)
            self.ids.append(str(row.pk))  # The latest first.

    def page(self, query=""):
        found = self.ok(self.admin, "GET", f"{LOG}?{query}")
        return [e["id"] for e in found["items"]], found["total"], found["page"], found["size"]

    def test_latest_first_in_pages(self):
        self.assertEqual(self.page(), (self.ids, 4, 0, 20))
        self.assertEqual(self.page("size=3"), (self.ids[:3], 4, 0, 3))
        self.assertEqual(self.page("size=3&page=1"), (self.ids[3:], 4, 1, 3))
        self.assertEqual(self.page("page=9"), ([], 4, 9, 20))

    def test_filter_by_repeated_action(self):
        first, erased, third, agreement = self.ids
        self.assertEqual(self.page("action=USER_INVITED")[:2], ([first, third], 2))
        self.assertEqual(
            self.page("action=STUDENT_ERASED&action=AGREEMENT_CHANGED")[:2],
            ([erased, agreement], 2),
        )
        self.assertEqual(self.page("action=COMPANY_CREATED")[:2], ([], 0))

    def test_wrong_parameters(self):
        for query, field in (
            ("action=ERASED", "action"),
            ("action=USER_INVITED&action=x", "action"),
            ("action=USER_INVITED,STUDENT_ERASED", "action"),
            ("page=-1", "page"),
            ("size=0", "size"),
            ("size=101", "size"),
        ):
            with self.subTest(query=query):
                self.refused(
                    self.admin, "GET", f"{LOG}?{query}", 422, "VALIDATION_ERROR", field=field
                )

    def test_only_the_administrator(self):
        for user in (self.student, self.professor, self.delegate):
            self.refused(user, "GET", LOG, 403, "FORBIDDEN")

    def test_it_cannot_be_changed(self):
        before = list(AuditLogEntry.objects.order_by("pk").values())
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path, status in ((LOG, 405), (f"{LOG}/{self.ids[0]}", 404)):
                with self.subTest(method=method, path=path):
                    response = self.call(self.admin, method, path, {})
                    self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(list(AuditLogEntry.objects.order_by("pk").values()), before)


class DefaultHoursTests(AuditTestCase):
    HOURS = "/api/settings/internship-hours"

    def put(self, bachelor, master):
        self.ok(self.admin, "PUT", self.HOURS, {"bachelor": bachelor, "master": master})

    def recorded(self):
        entries = self.entries("&action=INTERNSHIP_HOURS_CHANGED")
        return [(e["bachelorHours"], e["masterHours"]) for e in entries]

    def rows(self):
        return list(InternshipHoursSettings.objects.values_list("bachelor", "master"))

    def put_after_another_change(self):
        """Another request commits (10, 20) just before this one locks the row, and this one sends
        the values that were there before the other."""
        real = QuerySet.select_for_update
        done = []

        def meanwhile(queryset, *args, **kwargs):
            if queryset.model is InternshipHoursSettings and not done:
                done.append(True)  # Also stops the recursion: the other change locks too.
                InternshipHoursSettings.objects.update_or_create(
                    pk=1, defaults={"bachelor": 10, "master": 20}
                )
            return real(queryset, *args, **kwargs)

        with mock.patch.object(QuerySet, "select_for_update", autospec=True, side_effect=meanwhile):
            self.put(300, 450)
        self.assertEqual(done, [True], "the other change never happened")
        self.assertEqual(self.rows(), [(300, 450)])
        self.assertEqual(self.recorded(), [(300, 450)])

    def test_another_change_just_before_the_lock(self):
        InternshipHoursSettings.objects.update_or_create(
            pk=1, defaults={"bachelor": 300, "master": 450}
        )
        self.put_after_another_change()

    def test_another_change_just_before_the_lock_without_the_row(self):
        InternshipHoursSettings.objects.all().delete()
        self.put_after_another_change()

    def test_the_default_values_without_the_row_create_it_and_record_nothing(self):
        InternshipHoursSettings.objects.all().delete()
        self.put(300, 450)
        self.assertEqual(self.rows(), [(300, 450)])
        self.assertEqual(self.recorded(), [])

    def test_repeating_the_same_values_records_nothing(self):
        self.put(111, 222)
        self.put(111, 222)
        self.assertEqual(self.rows(), [(111, 222)])
        self.assertEqual(self.recorded(), [(111, 222)])


class OfferTests(AuditTestCase):
    def setUp(self):
        super().setUp()
        self.path = f"/api/offers/{self.offer.id}"

    def body(self, **fields):
        """The offer as it is, with the given changes."""
        offer = Offer.objects.get(pk=self.offer.pk)
        return (
            offer_body(
                title=offer.title,
                description=offer.description,
                degreeLevel=offer.degree_level,
                requiredHours=offer.required_hours,
                hardSkills=offer.hard_skills,
                softSkills=offer.soft_skills,
                location=offer.location,
                status=offer.status,
            )
            | fields
        )

    def put(self, user=None, **fields):
        self.ok(user or self.admin, "PUT", self.path, self.body(**fields))

    def recorded(self):
        return [(e["action"], e["offerStatus"]) for e in self.entries()]

    def test_created_changed_and_closed(self):
        body = offer_body(companyId=str(self.company.id), status="CLOSED")
        made = self.ok(self.admin, "POST", "/api/offers", body, 201)
        self.assert_entry(
            self.entries()[0],
            "OFFER_CREATED",
            targetId=made["id"],
            companyName="Acme",
            offerStatus="CLOSED",
        )
        self.put(title="Nuovo")
        self.put(status="CLOSED")
        self.put(status="OPEN")
        self.assertEqual(
            self.recorded(),
            [
                ("OFFER_UPDATED", "OPEN"),
                ("OFFER_UPDATED", "CLOSED"),
                ("OFFER_UPDATED", "OPEN"),
                ("OFFER_CREATED", "CLOSED"),
            ],
        )

    def test_each_field_counts(self):
        for count, fields in enumerate(
            (
                {"title": "T"},
                {"description": "D"},
                {"degreeLevel": "MASTER"},
                {"requiredHours": 9},
                {"hardSkills": ["Java"]},
                {"softSkills": ["Ascolto"]},
                {"location": "Salerno"},
                {"location": None},
            ),
            start=1,
        ):
            with self.subTest(fields=fields):
                self.put(**fields)
                self.assertEqual(len(self.entries()), count)

    def test_the_same_values_record_nothing(self):
        self.put()
        self.assertEqual(self.entries(), [])
        self.put(hardSkills=["Java", "SQL"], softSkills=["Ascolto"], location="  ")
        for fields in (
            {},
            {"hardSkills": [" Java ", "SQL", "java", ""], "softSkills": ["Ascolto", "ASCOLTO"]},
            {"title": " Stage "},
        ):
            with self.subTest(fields=fields):
                self.put(**fields)
                self.assertEqual(len(self.entries()), 1)

    def test_the_work_of_a_company_is_not_recorded(self):
        self.ok(self.delegate, "POST", "/api/offers", offer_body(), 201)
        self.put(self.delegate, title="Nuovo")
        self.put(self.delegate, status="CLOSED")
        self.assertEqual(AuditLogEntry.objects.count(), 0)

    def pending(self):
        third = make_student(
            "zelinda.q@studenti.unisa.it",
            "0777123456",
            self.professor,
            first_name="Zelinda",
            last_name="Quarantotto",
        )
        return [
            self.internship("PENDING_PROFESSOR", third),
            self.internship("PENDING_COMPANY", self.other_student, self.other_professor),
        ]

    def close_with_pending_requests(self, user):
        waiting = self.pending()
        active = self.internship("ACTIVE")
        self.put(user, status="CLOSED")
        self.assertEqual(list(Internship.objects.values_list("pk", flat=True)), [active.pk])
        self.assertEqual(
            sorted(Notification.objects.values_list("user_id", "type")),
            sorted((i.student_id, "INTERNSHIP_REQUEST_REMOVED") for i in waiting),
        )

    def test_the_company_closing_tells_the_students_and_records_nothing(self):
        self.close_with_pending_requests(self.delegate)
        self.assertEqual(self.entries(), [])

    def test_the_administrator_closing_records_nothing_about_the_students(self):
        self.close_with_pending_requests(self.admin)
        (entry,) = self.entries()
        self.assert_entry(
            entry,
            "OFFER_UPDATED",
            targetId=str(self.offer.id),
            companyName="Acme",
            offerStatus="CLOSED",
        )
        row = str(AuditLogEntry.objects.values().get()).lower()
        for trace in ("zelinda", "quarantotto", "0777123456", "studenti", "rossi", "0512100002"):
            self.assertNotIn(trace, row)

    def test_nothing_changes_if_the_register_fails(self):
        self.pending()

        def state():
            return [
                list(model.objects.order_by("pk").values())
                for model in (Offer, Internship, Notification, AuditLogEntry)
            ]

        before = state()
        for method, path, body in (
            ("PUT", self.path, self.body(status="CLOSED", title="Nuovo")),
            ("POST", "/api/offers", offer_body(companyId=str(self.company.id))),
        ):
            with (
                self.subTest(method=method),
                mock.patch.object(AuditLogEntry.objects, "create", side_effect=RuntimeError),
                self.assertLogs("api.main", "ERROR"),
            ):
                self.ok(self.admin, method, path, body, 500)
                self.assertEqual(state(), before)

    def put_after_another_change(self, **sent):
        """Another request sets the title "Altro" just before this one locks the offer."""
        real = QuerySet.select_for_update
        done = []

        def meanwhile(queryset, *args, **kwargs):
            if queryset.model in (Company, Offer) and not done:
                done.append(True)
                Offer.objects.filter(pk=self.offer.pk).update(title="Altro")
            return real(queryset, *args, **kwargs)

        body = self.body(**sent)  # Read before the other change.
        with mock.patch.object(QuerySet, "select_for_update", autospec=True, side_effect=meanwhile):
            self.ok(self.admin, "PUT", self.path, body)
        self.assertEqual(done, [True], "the other change never happened")

    def test_the_old_values_sent_after_another_change_are_a_change(self):
        self.put_after_another_change()
        self.assertEqual(self.recorded(), [("OFFER_UPDATED", "OPEN")])

    def test_the_values_just_saved_by_another_are_not_a_change(self):
        self.put_after_another_change(title="Altro")
        self.assertEqual(self.recorded(), [])


class ErasedAddressTests(AuditTestCase):
    EMAIL = "zelinda.q@studenti.unisa.it"

    def test_the_address_of_a_delegate_who_never_accepted(self):
        def delegate(email):
            return {"email": email, "firstName": "A", "lastName": "B"}

        body = {"name": "Nuova", "vatNumber": "IT777", "delegate": delegate(self.EMAIL)}
        company = self.ok(self.admin, "POST", "/api/companies", body, 201)
        resend = f"/api/users/{company['delegate']['id']}/invitation"
        self.ok(self.admin, "POST", resend, status=204)
        path = f"/api/companies/{company['id']}/delegate"
        self.ok(self.admin, "PUT", path, delegate("next@nuova.test"))
        # A professor is never deleted: the column is filled by hand. And other spellings.
        AuditLogEntry.objects.create(
            action="USER_DEACTIVATED",
            actor_id=self.admin.pk,
            actor_email=self.admin.email,
            replacement_professor_email=self.EMAIL.title(),
        )
        AuditLogEntry.objects.filter(action="COMPANY_CREATED").update(
            target_email=self.EMAIL.upper()
        )
        student = make_student(self.EMAIL, "0777123456", self.professor)
        before = list(AuditLogEntry.objects.order_by("pk").values())
        self.assertEqual(str(before).lower().count(self.EMAIL), 4)

        erase = f"/api/users/{student.id}/erase"
        self.ok(self.admin, "POST", erase, {"confirmEmail": self.EMAIL}, 204)

        columns = ("target_email", "previous_email", "replacement_professor_email")
        expected = [
            row | {c: "" for c in columns if row[c].lower() == self.EMAIL} for row in before
        ]
        after = AuditLogEntry.objects.exclude(action="STUDENT_ERASED").order_by("pk").values()
        self.assertEqual(list(after), expected)
        self.assertNotIn("zelinda", str(self.entries()).lower())
        (replaced,) = self.entries("&action=DELEGATE_REPLACED")
        self.assertEqual(
            (replaced["targetEmail"], replaced["previousEmail"], replaced["companyName"]),
            ("next@nuova.test", None, "Nuova"),
        )
