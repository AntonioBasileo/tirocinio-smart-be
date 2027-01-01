"""The list of promoter_tutors, the filters and the search by words (contract 0.8 §1, §6, §7)."""

from tests.support import make_user
from tests.world import WorldTestCase, make_trainee
from tirocinio_smart.models import Role


class PromoterTutorListTests(WorldTestCase):
    def test_the_email_is_for_the_administrator_only(self):
        for user, email in ((self.admin, True), (self.trainee, False)):
            found = self.ok(user, "GET", "/api/promoter-tutors")
            with self.subTest(role=user.role):
                self.assertEqual(
                    found,
                    [
                        {
                            "id": str(promoter_tutor.id),
                            "firstName": promoter_tutor.first_name,
                            "lastName": promoter_tutor.last_name,
                            "email": promoter_tutor.email if email else None,
                        }
                        for promoter_tutor in (self.promoter_tutor, self.other_promoter_tutor)
                    ],
                )

    def test_only_active_promoter_tutors(self):
        make_user("off@ente.test", Role.PROMOTER_TUTOR, status="DISABLED")
        for user in (self.admin, self.trainee):
            found = self.ok(user, "GET", "/api/promoter-tutors")
            self.assertEqual([p["lastName"] for p in found], ["Bianchi", "Verdi"])

    def test_nobody_else(self):
        for user in (self.promoter_tutor, self.host_tutor):
            self.refused(user, "GET", "/api/promoter-tutors", 403, "FORBIDDEN")


class SearchTestCase(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.anna = make_trainee(
            "s3@studenti.ente.test",
            "0999900003",
            self.promoter_tutor,
            first_name="Anna",
            last_name="Neri",
        )
        self.mine = self.internship("ACTIVE")
        self.past = self.internship("COMPLETED")
        self.hers = self.internship("REJECTED", self.anna, rejected_by="HOST")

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
                self.assertEqual(self.found(self.promoter_tutor, f"/api/trainees?q={query}"), anna)
                self.assertEqual(
                    self.found(self.admin, f"/api/internships?q={query}"), {str(self.hers.id)}
                )
        for path in ("/api/users", "/api/internships"):
            self.assertEqual(self.found(self.admin, f"{path}?q=Anna+Rossi"), set())

    def test_users_by_trainee_code(self):
        for query in ("0999900003", "99990"):
            self.assertEqual(self.found(self.admin, f"/api/users?q={query}"), {str(self.anna.id)})
        everyone = self.found(self.admin, "/api/users?size=100")
        self.assertIn(str(self.promoter_tutor.id), everyone)

    def test_internships_by_trainee_code(self):
        mine = {str(self.mine.id), str(self.past.id)}
        for query in ("0512100001", "121000", "0512100001+mario+stage"):
            for user in (self.admin, self.promoter_tutor, self.trainee):
                with self.subTest(role=user.role, query=query):
                    self.assertEqual(self.found(user, f"/api/internships?q={query}"), mine)

    def test_a_host_organization_never_finds_by_trainee_code(self):
        for query in ("0512100001", "121000", "0", "0999900003", "mario+0512100001"):
            with self.subTest(query=query):
                self.assertEqual(self.found(self.host_tutor, f"/api/internships?q={query}"), set())
        mine = {str(self.mine.id), str(self.past.id)}
        for query in ("Rossi+Mario", "stage+mario", "acme+rossi"):
            self.assertEqual(self.found(self.host_tutor, f"/api/internships?q={query}"), mine)
        self.assertNotIn("0512100001", str(self.ok(self.host_tutor, "GET", "/api/internships")))

    def test_the_search_never_widens_the_visibility(self):
        self.assertEqual(
            self.found(self.other_promoter_tutor, "/api/internships?q=0512100001"), set()
        )
        self.assertEqual(self.found(self.trainee, "/api/internships?q=anna"), set())


class FilterTests(SearchTestCase):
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
            self.found(self.other_promoter_tutor, "/api/internships?status=ACTIVE&status=REJECTED"),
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
