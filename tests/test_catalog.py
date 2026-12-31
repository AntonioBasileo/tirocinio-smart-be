"""Offers, default hours, student profile, proposals and paged lists (contract §1, §5, §6)."""

from unittest import mock

from django.db.models import QuerySet

from tests.support import make_user
from tests.world import (
    WorldTestCase,
    make_offer,
    make_student,
    offer_body,
)
from tirocinio.models import (
    Internship,
    InternshipHoursSettings,
    Offer,
    Proposal,
    Role,
    StudentProfile,
)


class OfferTests(WorldTestCase):
    def test_a_company_creates_only_its_own(self):
        body = offer_body(companyId=str(self.other_company.id), location="  ")
        made = self.ok(self.delegate, "POST", "/api/offers", body, 201)
        self.assertEqual(made["company"], {"id": str(self.company.id), "name": "Acme"})
        self.assertIsNone(made["location"])

    def test_the_admin_must_name_the_company(self):
        self.refused(
            self.admin, "POST", "/api/offers", 422, "COMPANY_REQUIRED", offer_body(), "companyId"
        )
        body = offer_body(companyId=str(self.admin.id))
        self.refused(self.admin, "POST", "/api/offers", 404, "NOT_FOUND", body)

    def test_no_new_offer_without_agreement_but_the_old_ones_can_be_edited(self):
        self.company.agreement_status = "INACTIVE"
        self.company.save()
        body = offer_body(companyId=str(self.company.id))
        for user in (self.admin, self.delegate):
            self.refused(user, "POST", "/api/offers", 409, "AGREEMENT_INACTIVE", body)
        self.ok(self.delegate, "PUT", f"/api/offers/{self.offer.id}", offer_body())
        self.assertEqual(Offer.objects.count(), 1)

    def test_both_edit_the_same_offers_and_the_company_never_changes(self):
        path = f"/api/offers/{self.offer.id}"
        for user in (self.admin, self.delegate):
            body = offer_body(companyId=str(self.other_company.id), title=user.role)
            made = self.ok(user, "PUT", path, body)
            self.assertEqual(made["company"]["id"], str(self.company.id))
            self.assertEqual(made["title"], user.role)

    def test_skills_are_cleaned_and_limited(self):
        thirty = [f"s{i}" for i in range(30)]
        body = offer_body(hardSkills=[*thirty, "S0", " s1 "], softSkills=["x" * 50, " "])
        made = self.ok(self.delegate, "POST", "/api/offers", body, 201)
        self.assertEqual((made["hardSkills"], made["softSkills"]), (thirty, ["x" * 50]))
        for fields, code in (
            ({"hardSkills": [*thirty, "one more"]}, "TOO_MANY_SKILLS"),
            ({"softSkills": ["x" * 51]}, "SKILL_TOO_LONG"),
        ):
            self.refused(self.delegate, "POST", "/api/offers", 422, code, offer_body(**fields))

    def test_field_limits(self):
        for field, value in (
            ("requiredHours", 0),
            ("requiredHours", -1),
            ("requiredHours", 1.5),
            ("requiredHours", "100"),
            ("requiredHours", 10001),
            ("title", " "),
            ("title", "x" * 201),
            ("description", "x" * 5001),
            ("location", "x" * 201),
            ("degreeLevel", "PHD"),
            ("status", "DRAFT"),
        ):
            with self.subTest(field=field, value=str(value)[:10]):
                body = offer_body(**{field: value})
                self.refused(
                    self.delegate, "POST", "/api/offers", 422, "VALIDATION_ERROR", body, field
                )

    def test_who_sees_which_offers(self):
        closed = make_offer(self.company, title="Chiusa", status="CLOSED")
        self.other_company.agreement_status = "INACTIVE"
        self.other_company.save()
        hidden = make_offer(self.other_company, title="Senza convenzione")

        def titles(user, query=""):
            return [o["title"] for o in self.ok(user, "GET", f"/api/offers{query}")["items"]]

        for user in (self.student, self.professor):
            self.assertEqual(titles(user), ["Stage"])
            self.assertEqual(titles(user, "?status=CLOSED"), [])
            for offer in (closed, hidden):
                self.refused(user, "GET", f"/api/offers/{offer.id}", 404, "NOT_FOUND")
        self.assertEqual(titles(self.delegate), ["Chiusa", "Stage"])
        self.assertEqual(titles(self.other_delegate), ["Senza convenzione"])
        self.assertEqual(len(titles(self.admin)), 3)
        self.assertEqual(titles(self.admin, "?status=CLOSED"), ["Chiusa"])
        self.assertEqual(titles(self.delegate, f"?companyId={self.other_company.id}"), [])
        self.assertEqual(titles(self.admin, "?companyId=nonsense"), [])

    def test_search_and_filters(self):
        make_offer(
            self.other_company,
            title="Analisi",
            degree_level="MASTER",
            hard_skills=["Python"],
            soft_skills=["Ascolto"],
        )

        def titles(query):
            found = self.ok(self.student, "GET", f"/api/offers?{query}")
            return [o["title"] for o in found["items"]]

        for query in ("q=analisi", "q=OTHER", "q=python", "q=ascolto", "degreeLevel=MASTER"):
            with self.subTest(query=query):
                self.assertEqual(titles(query), ["Analisi"])
        self.assertEqual(titles("q=python+acme"), [])
        self.assertEqual(titles("sort=title,desc"), ["Stage", "Analisi"])


class PageTests(WorldTestCase):
    def test_shape_and_bounds(self):
        for index in range(24):
            make_offer(self.company, title=f"T{index:02}")
        found = self.ok(self.student, "GET", "/api/offers")
        self.assertEqual(
            (found["page"], found["size"], found["total"], len(found["items"])), (0, 20, 25, 20)
        )
        last = self.ok(self.student, "GET", "/api/offers?page=2&size=10")
        self.assertEqual(len(last["items"]), 5)
        self.ok(self.student, "GET", "/api/offers?size=100")
        for query, field in (
            ("size=101", "size"),
            ("size=0", "size"),
            ("page=-1", "page"),
            ("page=x", "page"),
            (f"q={'x' * 101}", "q"),
            ("q=%00", "q"),
            ("sort=description", "sort"),
            ("sort=title,up", "sort"),
            ("sort=company__delegate__password", "sort"),
        ):
            with self.subTest(query=query[:30]):
                self.refused(
                    self.student,
                    "GET",
                    f"/api/offers?{query}",
                    422,
                    "VALIDATION_ERROR",
                    field=field,
                )

    def test_the_sort_fields_of_the_contract(self):
        for path, user, fields in (
            ("/api/users", self.admin, ("lastName", "firstName", "email", "status")),
            ("/api/students", self.professor, ("lastName", "firstName")),
            ("/api/companies", self.admin, ("name", "city", "agreementStatus")),
            ("/api/offers", self.admin, ("title", "requiredHours", "degreeLevel")),
            ("/api/internships", self.admin, ("requestedAt", "status")),
        ):
            for field in fields:
                for suffix in ("", ",asc", ",desc"):
                    with self.subTest(path=path, field=field, suffix=suffix):
                        self.ok(user, "GET", f"{path}?sort={field}{suffix}")

    def test_companies_filter_and_search(self):
        self.other_company.agreement_status = "INACTIVE"
        self.other_company.city = "Salerno"
        self.other_company.save()
        for query in ("agreementStatus=INACTIVE", "q=salerno", "q=it002", "q=OTH"):
            with self.subTest(query=query):
                found = self.ok(self.admin, "GET", f"/api/companies?{query}")
                self.assertEqual([c["name"] for c in found["items"]], ["Other"])


class HourSettingsTests(WorldTestCase):
    PATH = "/api/settings/internship-hours"

    def test_defaults_then_saved_values(self):
        self.assertEqual(self.ok(self.student, "GET", self.PATH), {"bachelor": 300, "master": 450})
        body = {"bachelor": 150, "master": 200}
        self.assertEqual(self.ok(self.admin, "PUT", self.PATH, body), body)
        self.assertEqual(self.ok(self.delegate, "GET", self.PATH), body)
        for bad in (0, -1, 1.5, "10", 10001):
            self.refused(
                self.admin,
                "PUT",
                self.PATH,
                422,
                "VALIDATION_ERROR",
                {"bachelor": bad, "master": 1},
                "bachelor",
            )

    def rows(self):
        return list(InternshipHoursSettings.objects.values_list("bachelor", "master"))

    def put(self, bachelor, master):
        body = {"bachelor": bachelor, "master": master}
        self.assertEqual(self.ok(self.admin, "PUT", self.PATH, body), body)

    def test_the_single_row_is_created_then_updated(self):
        self.assertEqual(self.rows(), [])
        self.put(300, 450)
        self.assertEqual(self.rows(), [(300, 450)])
        self.put(111, 222)
        self.put(111, 222)
        self.assertEqual(self.rows(), [(111, 222)])

    def test_another_change_just_before_the_write(self):
        """The last one wins, whether the row was there or the other request has just made it."""
        real = QuerySet.select_for_update
        for present in (True, False):
            InternshipHoursSettings.objects.all().delete()
            if present:
                self.put(300, 450)
            done = []

            def meanwhile(queryset, *args, done=done, **kwargs):
                if queryset.model is InternshipHoursSettings and not done:
                    done.append(True)  # Also stops the recursion: the other change locks too.
                    InternshipHoursSettings.objects.update_or_create(
                        pk=1, defaults={"bachelor": 10, "master": 20}
                    )
                return real(queryset, *args, **kwargs)

            with (
                self.subTest(row_present=present),
                mock.patch.object(
                    QuerySet, "select_for_update", autospec=True, side_effect=meanwhile
                ),
            ):
                self.put(300, 450)
                self.assertEqual(done, [True], "the other change never happened")
                self.assertEqual(self.rows(), [(300, 450)])

    def test_json_only(self):
        headers = self.bearer(self.admin) | {"content-type": "text/plain"}
        from tests.browser import Browser

        response = Browser().request("PUT", self.PATH, b'{"bachelor":1,"master":1}', headers)
        self.assert_problem(response, 415, "UNSUPPORTED_MEDIA_TYPE")


class ProfileTests(WorldTestCase):
    PATH = "/api/me/student-profile"

    def body(self, professor=None, **fields):
        return {
            "professorId": str(professor.id) if professor else None,
            "hardSkills": [],
            "softSkills": [],
        } | fields

    def test_choose_change_and_remove_the_professor(self):
        made = self.ok(self.student, "PUT", self.PATH, self.body(self.other_professor))
        self.assertEqual(made["professor"]["id"], str(self.other_professor.id))
        self.assertIsNone(self.ok(self.student, "PUT", self.PATH, self.body())["professor"])
        self.assertEqual(self.ok(self.student, "GET", self.PATH)["studentNumber"], "0512100001")

    def test_only_active_professors_can_be_chosen(self):
        invited = make_user("inv@unisa.it", Role.PROFESSOR, status="INVITED")
        names = [p["lastName"] for p in self.ok(self.student, "GET", "/api/professors")]
        self.assertEqual(names, ["Bianchi", "Verdi"])
        for bad in (invited, self.admin, self.other_student):
            self.refused(
                self.student,
                "PUT",
                self.PATH,
                422,
                "VALIDATION_ERROR",
                self.body(bad),
                "professorId",
            )

    def test_locked_while_an_internship_is_open(self):
        for status in ("PENDING_PROFESSOR", "PENDING_COMPANY", "ACTIVE"):
            Internship.objects.all().delete()
            self.internship(status)
            for professor in (self.other_professor, None):
                with self.subTest(status=status, professor=professor):
                    body = self.body(professor, hardSkills=["Go"])
                    self.refused(self.student, "PUT", self.PATH, 409, "PROFESSOR_LOCKED", body)
            self.assertEqual(StudentProfile.objects.get(user=self.student).hard_skills, [])
        body = self.body(self.professor, hardSkills=["Go"])
        self.assertEqual(self.ok(self.student, "PUT", self.PATH, body)["hardSkills"], ["Go"])

    def test_the_former_professor_keeps_only_the_proposals_sent(self):
        done = self.internship("COMPLETED")
        made = self.ok(
            self.professor,
            "POST",
            "/api/proposals",
            {"studentId": str(self.student.id), "offerId": str(self.offer.id)},
            201,
        )
        self.ok(self.student, "PUT", self.PATH, self.body(self.other_professor))
        base = f"/api/internships/{done.id}"
        for path in (base, base + "/register", base + "/feedback"):
            with self.subTest(path=path):
                self.refused(self.professor, "GET", path, 404, "NOT_FOUND")
                self.ok(self.other_professor, "GET", path)
        self.assertEqual(self.ok(self.professor, "GET", "/api/internships")["total"], 0)
        path = f"/api/students/{self.student.id}"
        self.refused(self.professor, "GET", path, 404, "NOT_FOUND")
        sent = self.ok(self.professor, "GET", "/api/proposals")
        self.assertEqual([p["id"] for p in sent], [made["id"]])
        self.assertEqual(self.ok(self.other_professor, "GET", "/api/proposals"), [])
        self.assertEqual(len(self.ok(self.student, "GET", "/api/proposals")), 1)

    def test_the_list_of_followed_students(self):
        make_student("s3@studenti.unisa.it", "0777", self.professor, first_name="Zeno")
        for query, total in (("", 2), ("?q=0777", 1), ("?q=zeno", 1), ("?q=0512100002", 0)):
            with self.subTest(query=query):
                found = self.ok(self.professor, "GET", f"/api/students{query}")
                self.assertEqual(found["total"], total)


class ProposalTests(WorldTestCase):
    def propose(self, offer=None, student=None, message=None, status=201):
        body = {
            "studentId": str((student or self.student).id),
            "offerId": str((offer or self.offer).id),
            "message": message,
        }
        return self.ok(self.professor, "POST", "/api/proposals", body, status)

    def test_to_an_own_student_for_an_available_offer_of_the_level(self):
        made = self.propose(message="  ")
        self.assertIsNone(made["message"])
        self.assertEqual(made["offer"]["id"], str(self.offer.id))
        closed = make_offer(self.company, status="CLOSED")
        master = make_offer(self.company, degree_level="MASTER")
        self.assertEqual(self.propose(closed, status=409)["code"], "OFFER_NOT_AVAILABLE")
        self.assertEqual(self.propose(master, status=409)["code"], "DEGREE_LEVEL_MISMATCH")
        self.propose(student=self.other_student, status=404)
        self.company.agreement_status = "INACTIVE"
        self.company.save()
        self.assertEqual(self.propose(status=409)["code"], "OFFER_NOT_AVAILABLE")
        self.assertEqual(Proposal.objects.count(), 1)

    def test_the_filter_only_narrows(self):
        self.propose()
        Proposal.objects.create(
            student=self.other_student, professor=self.other_professor, offer=self.offer
        )

        def students(user, query=""):
            found = self.ok(user, "GET", f"/api/proposals{query}")
            return [p["student"]["id"] for p in found]

        mine = [str(self.student.id)]
        self.assertEqual(students(self.professor), mine)
        self.assertEqual(students(self.professor, f"?studentId={self.student.id}"), mine)
        for value in (self.other_student.id, "nonsense"):
            self.assertEqual(students(self.professor, f"?studentId={value}"), [])
        self.assertEqual(students(self.student, f"?studentId={self.other_student.id}"), [])
        self.assertEqual(students(self.student), mine)
