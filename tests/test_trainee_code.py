"""The trainee code: optional and unique, required only when the administrator says so (N3, N11)."""

from tests.orm import rows
from tests.world import WorldTestCase, set_rules
from tirocinio_smart.models import TraineeProfile, User


class TraineeCodeTestCase(WorldTestCase):
    def create(self, number, status=201, **fields):
        body = {
            "role": "TRAINEE",
            "email": f"n{number}@example.test",
            "firstName": "Nina",
            "lastName": "Nuova",
            "hardSkills": [],
            "softSkills": [],
        } | fields
        return self.ok(self.admin, "POST", "/api/users", body, status)

    def put(self, code, status=200, user=None):
        path = f"/api/users/{(user or self.trainee).id}/trainee-code"
        return self.ok(self.admin, "PUT", path, {"traineeCode": code}, status)

    def stored(self, user_id):
        return rows(TraineeProfile).get(user_id=user_id).trainee_code


class OptionalCodeTests(TraineeCodeTestCase):
    def test_absent_null_empty_and_blank_all_mean_none_and_many_can_have_none(self):
        cases = ({}, {"traineeCode": None}, {"traineeCode": ""}, {"traineeCode": "   "})
        for number, fields in enumerate(cases):
            with self.subTest(fields=fields):
                made = self.create(number, **fields)["user"]
                self.assertIsNone(made["traineeCode"])
                self.assertIsNone(self.stored(made["id"]))  # Never "", which would be unique.

    def test_kept_as_written_without_the_spaces_around(self):
        made = self.create(1, traineeCode="  Ab/12-x y ")["user"]
        self.assertEqual(made["traineeCode"], "Ab/12-x y")
        self.assertEqual(self.create(2, traineeCode="x" * 20)["user"]["traineeCode"], "x" * 20)

    def test_a_used_code_and_one_too_long(self):
        before = rows(User).count()
        for code, status, name, field_code in (
            (" 0512100001 ", 409, "TRAINEE_CODE_TAKEN", "VALUE_ERROR"),
            ("x" * 21, 422, "VALIDATION_ERROR", "STRING_TOO_LONG"),
        ):
            created = self.create(1, status, traineeCode=code)
            corrected = self.put(code, status, self.other_trainee)
            for answer in (created, corrected):
                with self.subTest(code=code):
                    self.assertEqual(
                        (answer["code"], answer["errors"]),
                        (name, [{"field": "traineeCode", "code": field_code}]),
                    )
        self.assertEqual(rows(User).count(), before)
        self.assertEqual(self.stored(self.other_trainee.id), "0512100002")

    def test_the_correction_can_clear_it_for_more_than_one(self):
        for user, code in ((self.trainee, "Q1"), (self.other_trainee, "Q2")):
            for empty in (None, "", "  "):
                with self.subTest(user=user.email, empty=empty):
                    self.put(code, user=user)
                    self.assertIsNone(self.put(empty, user=user)["traineeCode"])
        self.assertEqual(rows(TraineeProfile).filter(trainee_code=None).count(), 2)
        self.put("0512100001", user=self.other_trainee)  # Free again.

    def test_the_property_of_the_correction_is_mandatory(self):
        path = f"/api/users/{self.trainee.id}/trainee-code"
        self.refused(self.admin, "PUT", path, 422, "VALIDATION_ERROR", {}, field="traineeCode")
        self.assertEqual(self.stored(self.trainee.id), "0512100001")

    def test_a_profile_without_code(self):
        self.put(None)
        self.assertIsNone(self.ok(self.trainee, "GET", "/api/me/trainee-profile")["traineeCode"])
        found = self.ok(self.promoter_tutor, "GET", "/api/trainees")["items"]
        self.assertEqual([t["traineeCode"] for t in found], [None])
        found = self.ok(self.promoter_tutor, "GET", "/api/trainees?q=0512100001")
        self.assertEqual(found["total"], 0)


class RequiredCodeTests(TraineeCodeTestCase):
    def setUp(self):
        super().setUp()
        rows(TraineeProfile).filter(user=self.trainee).update(trainee_code=None)
        set_rules(trainee_code_required=True)

    def assert_required(self, answer):
        self.assertEqual(
            (answer["code"], answer["errors"]),
            ("TRAINEE_CODE_REQUIRED", [{"field": "traineeCode", "code": "VALUE_ERROR"}]),
        )

    def test_for_who_is_created_and_for_every_correction(self):
        before = rows(User).count()
        for fields in ({}, {"traineeCode": None}, {"traineeCode": " "}):
            with self.subTest(fields=fields):
                self.assert_required(self.create(1, 422, **fields))
        for empty in (None, ""):
            self.assert_required(self.put(empty, 422, self.other_trainee))
            self.assert_required(self.put(empty, 422, self.trainee))
        self.assertEqual(rows(User).count(), before)
        self.assertEqual(self.stored(self.other_trainee.id), "0512100002")
        self.create(2, traineeCode="N2")
        self.put("N3")

    def test_who_has_none_is_not_blocked(self):
        self.ok(self.trainee, "GET", "/api/me")
        body = {
            "promoterTutorId": str(self.promoter_tutor.id),
            "hardSkills": [],
            "softSkills": [],
        }
        self.ok(self.trainee, "PUT", "/api/me/trainee-profile", body)
        self.ok(self.trainee, "POST", "/api/internships", {"offerId": str(self.offer.id)}, 201)

    def test_the_other_roles_need_none(self):
        body = {
            "role": "PROMOTER_TUTOR",
            "email": "p@example.test",
            "firstName": "a",
            "lastName": "b",
        }
        self.ok(self.admin, "POST", "/api/users", body, 201)
