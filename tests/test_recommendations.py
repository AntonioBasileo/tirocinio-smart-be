"""The recommendations (contract §11): UNAVAILABLE for now, but already protected.

"His promoter_tutor" is the one in the trainee's profile now (decision of the user).
"""

from uuid import uuid4

from tests.browser import Browser
from tests.orm import rows
from tests.support import OAuthTestCase, make_host_organization, make_user, save
from tirocinio_smart.models import Internship, Offer, Role, TraineeProfile, User

MINE = "/api/me/recommendations"
UNAVAILABLE = {"status": "UNAVAILABLE", "generatedAt": None, "items": []}


def of_trainee(trainee_id):
    return f"/api/trainees/{trainee_id}/recommendations"


class RecommendationsTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.trainee = make_user()
        self.promoter_tutor = make_user("prof@ente.test", Role.PROMOTER_TUTOR)
        self.other = make_user("other@ente.test", Role.PROMOTER_TUTOR)
        self.profile = rows(TraineeProfile).create(
            user=self.trainee,
            trainee_code="0512100001",
            promoter_tutor=self.promoter_tutor,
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
        for path in (MINE, of_trainee(self.trainee.id), of_trainee("anything")):
            with self.subTest(path=path):
                self.assert_problem(Browser().get(path), 401, "UNAUTHENTICATED")

    def test_the_sign_in_cookie_is_not_enough(self):
        self.sign_in(self.trainee.email)
        self.assertEqual(self.client.get(MINE).status_code, 401)

    def test_own_recommendations_are_for_trainees_only(self):
        self.assert_unavailable(self.get(MINE, self.bearer(self.trainee)))
        host_tutor = make_host_organization().host_tutor
        admin = make_user("admin@ente.test", Role.ADMIN)
        for user in (self.promoter_tutor, host_tutor, admin):
            with self.subTest(role=user.role):
                self.assert_problem(self.get(MINE, self.bearer(user)), 403, "FORBIDDEN")

    def test_a_trainee_without_a_profile_or_promoter_tutor_still_gets_his_own(self):
        lonely = make_user("lonely@studenti.ente.test")
        self.assert_unavailable(self.get(MINE, self.bearer(lonely)))

    def test_of_a_trainee_is_for_promoter_tutors_only_and_the_role_comes_first(self):
        host_tutor = make_host_organization().host_tutor
        admin = make_user("admin@ente.test", Role.ADMIN)
        for user in (self.trainee, host_tutor, admin):
            headers = self.bearer(user)
            for trainee_id in (self.trainee.id, uuid4()):  # No hint on which exist.
                with self.subTest(role=user.role, trainee_id=trainee_id):
                    response = self.get(of_trainee(trainee_id), headers)
                    self.assert_problem(response, 403, "FORBIDDEN")

    def test_only_the_promoter_tutor_of_the_profile(self):
        self.assert_unavailable(
            self.get(of_trainee(self.trainee.id), self.bearer(self.promoter_tutor))
        )
        response = self.get(of_trainee(self.trainee.id), self.bearer(self.other))
        self.assert_problem(response, 404, "NOT_FOUND")

    def test_after_a_change_the_former_promoter_tutor_loses_access_with_the_same_token(self):
        former, new = self.bearer(self.promoter_tutor), self.bearer(self.other)
        # A past internship followed by the former promoter_tutor gives no access.
        host_organization = make_host_organization()
        offer = rows(Offer).create(
            host_organization=host_organization,
            host_tutor=host_organization.host_tutor,
            title="t",
            description="d",
            required_hours=300,
        )
        rows(Internship).create(
            trainee=self.trainee,
            promoter_tutor=self.promoter_tutor,
            offer=offer,
            required_hours=300,
            status=Internship.Status.COMPLETED,
        )
        self.assert_unavailable(self.get(of_trainee(self.trainee.id), former))
        self.profile.promoter_tutor = self.other
        save(self.profile)
        self.assert_problem(self.get(of_trainee(self.trainee.id), former), 404, "NOT_FOUND")
        self.assert_unavailable(self.get(of_trainee(self.trainee.id), new))

    def test_profile_without_a_promoter_tutor(self):
        self.profile.promoter_tutor = None
        save(self.profile)
        response = self.get(of_trainee(self.trainee.id), self.bearer(self.promoter_tutor))
        self.assert_problem(response, 404, "NOT_FOUND")

    def test_every_case_not_to_reveal_answers_the_same_404(self):
        headers = self.bearer(self.other)
        answers = set()
        for trainee_id in (
            self.trainee.id,  # Of another promoter_tutor.
            make_user("noprofile@studenti.ente.test").id,
            self.promoter_tutor.id,  # Not a trainee.
            uuid4(),
            "not-a-uuid",
            "%00",
            "1" * 5000,
        ):
            with self.subTest(trainee_id=str(trainee_id)[:40]):
                response = self.get(of_trainee(trainee_id), headers)
                self.assert_problem(response, 404, "NOT_FOUND")
                answers.add(response.content)
        self.assertEqual(len(answers), 1)

    def test_a_deactivated_promoter_tutor_is_out(self):
        headers = self.bearer(self.promoter_tutor)
        rows(User).filter(pk=self.promoter_tutor.pk).update(status=User.Status.DISABLED)
        self.assertEqual(self.get(of_trainee(self.trainee.id), headers).status_code, 401)

    def test_read_only(self):
        headers = self.bearer(self.trainee)
        response = Browser().request("POST", MINE, headers=headers)
        self.assert_problem(response, 405, "METHOD_NOT_ALLOWED")
