"""The list of professors, the filters and the search by words (contract 0.8 §1, §6, §7)."""

from tests.support import make_user
from tests.world import WorldTestCase, make_student
from tirocinio.models import Role


class ProfessorListTests(WorldTestCase):
    def test_the_email_is_for_the_administrator_only(self):
        for user, email in ((self.admin, True), (self.student, False)):
            found = self.ok(user, "GET", "/api/professors")
            with self.subTest(role=user.role):
                self.assertEqual(
                    found,
                    [
                        {
                            "id": str(professor.id),
                            "firstName": professor.first_name,
                            "lastName": professor.last_name,
                            "email": professor.email if email else None,
                        }
                        for professor in (self.professor, self.other_professor)
                    ],
                )

    def test_only_active_professors(self):
        make_user("inv@unisa.it", Role.PROFESSOR, status="INVITED")
        make_user("off@unisa.it", Role.PROFESSOR, status="DISABLED")
        for user in (self.admin, self.student):
            found = self.ok(user, "GET", "/api/professors")
            self.assertEqual([p["lastName"] for p in found], ["Bianchi", "Verdi"])

    def test_nobody_else(self):
        for user in (self.professor, self.delegate):
            self.refused(user, "GET", "/api/professors", 403, "FORBIDDEN")


class SearchTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.anna = make_student(
            "s3@studenti.unisa.it",
            "0999900003",
            self.professor,
            level="MASTER",
            first_name="Anna",
            last_name="Neri",
        )
        self.mine = self.internship("ACTIVE", professor_approved_at="2026-01-01T00:00:00Z")
        self.past = self.internship("COMPLETED", professor_approved_at="2025-01-01T00:00:00Z")
        self.hers = self.internship("REJECTED", self.anna, rejected_by="COMPANY")

    def found(self, user, path):
        answer = self.ok(user, "GET", path)
        self.assertEqual(answer["total"], len(answer["items"]))
        return {item["id"] for item in answer["items"]}


class WordTests(SearchTestCase):
    def test_every_word_in_any_order(self):
        anna = {str(self.anna.id)}
        for query in ("Anna+Neri", "neri+ANNA", "ne+nn", "0999900003+anna"):
            with self.subTest(query=query):
                self.assertEqual(self.found(self.admin, f"/api/users?q={query}"), anna)
                self.assertEqual(self.found(self.professor, f"/api/students?q={query}"), anna)
                self.assertEqual(
                    self.found(self.admin, f"/api/internships?q={query}"), {str(self.hers.id)}
                )
        for path in ("/api/users", "/api/internships"):
            self.assertEqual(self.found(self.admin, f"{path}?q=Anna+Rossi"), set())

    def test_users_by_student_number(self):
        for query in ("0999900003", "99990"):
            self.assertEqual(self.found(self.admin, f"/api/users?q={query}"), {str(self.anna.id)})
        everyone = self.found(self.admin, "/api/users?size=100")
        self.assertIn(str(self.professor.id), everyone)

    def test_internships_by_student_number(self):
        mine = {str(self.mine.id), str(self.past.id)}
        for query in ("0512100001", "121000", "0512100001+mario+stage"):
            for user in (self.admin, self.professor, self.student):
                with self.subTest(role=user.role, query=query):
                    self.assertEqual(self.found(user, f"/api/internships?q={query}"), mine)

    def test_a_company_never_finds_by_student_number(self):
        for query in ("0512100001", "121000", "0", "0999900003", "mario+0512100001"):
            with self.subTest(query=query):
                self.assertEqual(self.found(self.delegate, f"/api/internships?q={query}"), set())
        mine = {str(self.mine.id), str(self.past.id)}
        for query in ("Rossi+Mario", "stage+mario", "acme+rossi"):
            self.assertEqual(self.found(self.delegate, f"/api/internships?q={query}"), mine)
        self.assertNotIn("0512100001", str(self.ok(self.delegate, "GET", "/api/internships")))

    def test_the_search_never_widens_the_visibility(self):
        self.assertEqual(self.found(self.other_professor, "/api/internships?q=0512100001"), set())
        self.assertEqual(self.found(self.student, "/api/internships?q=anna"), set())


class FilterTests(SearchTestCase):
    def test_degree_level_of_the_students(self):
        rossi, anna = str(self.student.id), str(self.anna.id)
        for query, expected in (
            ("", {rossi, anna}),
            ("degreeLevel=BACHELOR", {rossi}),
            ("degreeLevel=MASTER", {anna}),
            ("degreeLevel=MASTER&q=neri&sort=lastName,desc", {anna}),
            ("degreeLevel=MASTER&q=rossi", set()),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.found(self.professor, f"/api/students?{query}"), expected)
        page = self.ok(self.professor, "GET", "/api/students?degreeLevel=MASTER&size=1&page=1")
        self.assertEqual((page["total"], page["items"]), (1, []))

    def test_wrong_degree_level(self):
        for value in ("PHD", "bachelor", "BACHELOR,MASTER"):
            with self.subTest(value=value):
                self.refused(
                    self.professor,
                    "GET",
                    f"/api/students?degreeLevel={value}",
                    422,
                    "VALIDATION_ERROR",
                    field="degreeLevel",
                )

    def test_status_can_be_repeated(self):
        mine, past, hers = (str(i.id) for i in (self.mine, self.past, self.hers))
        for query, expected in (
            ("status=ACTIVE", {mine}),
            ("status=ACTIVE&status=COMPLETED", {mine, past}),
            ("status=COMPLETED&status=REJECTED&status=ACTIVE", {mine, past, hers}),
            ("status=ACTIVE&status=ACTIVE", {mine}),
            ("status=ACTIVE&status=REJECTED&q=anna", {hers}),
            ("status=CANCELLED&status=INTERRUPTED", set()),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.found(self.admin, f"/api/internships?{query}"), expected)
        self.assertEqual(
            self.found(self.other_professor, "/api/internships?status=ACTIVE&status=REJECTED"),
            set(),
        )

    def test_wrong_status(self):
        for query in ("status=DRAFT", "status=ACTIVE&status=DRAFT", "status=ACTIVE,COMPLETED"):
            with self.subTest(query=query):
                self.refused(
                    self.admin,
                    "GET",
                    f"/api/internships?{query}",
                    422,
                    "VALIDATION_ERROR",
                    field="status",
                )
