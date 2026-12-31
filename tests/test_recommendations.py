"""The recommendations (contract §11): UNAVAILABLE for now, but already protected.

"His professor" is the one in the student's profile now (decision of the user).
"""

from uuid import uuid4

from tests.browser import Browser
from tests.support import OAuthTestCase, make_company, make_user
from tirocinio.models import Internship, Offer, Role, StudentProfile, User

MINE = "/api/me/recommendations"
UNAVAILABLE = {"status": "UNAVAILABLE", "generatedAt": None, "items": []}


def of_student(student_id):
    return f"/api/students/{student_id}/recommendations"


class RecommendationsTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.student = make_user()
        self.professor = make_user("prof@unisa.it", Role.PROFESSOR)
        self.other = make_user("other@unisa.it", Role.PROFESSOR)
        self.profile = StudentProfile.objects.create(
            user=self.student,
            student_number="0512100001",
            degree_level="BACHELOR",
            professor=self.professor,
        )

    def bearer(self, user):
        token = self.tokens_for(user, Browser())["access_token"]
        return {"authorization": f"Bearer {token}"}

    def get(self, path, headers):
        return Browser().get(path, headers)

    def assert_unavailable(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), UNAVAILABLE)

    def test_a_token_is_required(self):
        for path in (MINE, of_student(self.student.id), of_student("anything")):
            with self.subTest(path=path):
                self.assert_problem(Browser().get(path), 401, "UNAUTHENTICATED")

    def test_the_sign_in_cookie_is_not_enough(self):
        self.sign_in(self.student.email)
        self.assertEqual(self.client.get(MINE).status_code, 401)

    def test_own_recommendations_are_for_students_only(self):
        self.assert_unavailable(self.get(MINE, self.bearer(self.student)))
        company = make_user("hr@acme.test", Role.COMPANY)
        make_company(company)
        admin = make_user("admin@unisa.it", Role.ADMIN)
        for user in (self.professor, company, admin):
            with self.subTest(role=user.role):
                self.assert_problem(self.get(MINE, self.bearer(user)), 403, "FORBIDDEN")

    def test_a_student_without_a_profile_or_professor_still_gets_his_own(self):
        lonely = make_user("lonely@studenti.unisa.it")
        self.assert_unavailable(self.get(MINE, self.bearer(lonely)))

    def test_of_a_student_is_for_professors_only_and_the_role_comes_first(self):
        company = make_user("hr@acme.test", Role.COMPANY)
        admin = make_user("admin@unisa.it", Role.ADMIN)
        for user in (self.student, company, admin):
            headers = self.bearer(user)
            for student_id in (self.student.id, uuid4()):  # No hint on which exist.
                with self.subTest(role=user.role, student_id=student_id):
                    response = self.get(of_student(student_id), headers)
                    self.assert_problem(response, 403, "FORBIDDEN")

    def test_only_the_professor_of_the_profile(self):
        self.assert_unavailable(self.get(of_student(self.student.id), self.bearer(self.professor)))
        response = self.get(of_student(self.student.id), self.bearer(self.other))
        self.assert_problem(response, 404, "NOT_FOUND")

    def test_after_a_change_the_former_professor_loses_access_with_the_same_token(self):
        former, new = self.bearer(self.professor), self.bearer(self.other)
        # A past internship followed by the former professor gives no access.
        company = make_company(make_user("hr@acme.test", Role.COMPANY))
        offer = Offer.objects.create(
            company=company,
            title="t",
            description="d",
            degree_level="BACHELOR",
            required_hours=300,
        )
        Internship.objects.create(
            student=self.student,
            professor=self.professor,
            offer=offer,
            required_hours=300,
            status=Internship.Status.COMPLETED,
        )
        self.assert_unavailable(self.get(of_student(self.student.id), former))
        self.profile.professor = self.other
        self.profile.save()
        self.assert_problem(self.get(of_student(self.student.id), former), 404, "NOT_FOUND")
        self.assert_unavailable(self.get(of_student(self.student.id), new))

    def test_profile_without_a_professor(self):
        self.profile.professor = None
        self.profile.save()
        response = self.get(of_student(self.student.id), self.bearer(self.professor))
        self.assert_problem(response, 404, "NOT_FOUND")

    def test_every_case_not_to_reveal_answers_the_same_404(self):
        headers = self.bearer(self.other)
        answers = set()
        for student_id in (
            self.student.id,  # Of another professor.
            make_user("noprofile@studenti.unisa.it").id,
            self.professor.id,  # Not a student.
            uuid4(),
            "not-a-uuid",
            "%00",
            "1" * 5000,
        ):
            with self.subTest(student_id=str(student_id)[:40]):
                response = self.get(of_student(student_id), headers)
                self.assert_problem(response, 404, "NOT_FOUND")
                answers.add(response.content)
        self.assertEqual(len(answers), 1)

    def test_a_deactivated_professor_is_out(self):
        headers = self.bearer(self.professor)
        User.objects.filter(pk=self.professor.pk).update(status=User.Status.DISABLED)
        self.assertEqual(self.get(of_student(self.student.id), headers).status_code, 401)

    def test_read_only(self):
        headers = self.bearer(self.student)
        response = Browser().request("POST", MINE, headers=headers)
        self.assert_problem(response, 405, "METHOD_NOT_ALLOWED")
