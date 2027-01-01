"""The settings of the copy: rules of the register and features that can be turned off (N11)."""

from unittest import mock

from django.db.models import QuerySet

from tests.browser import Browser
from tests.world import WorldTestCase, app_settings_body, make_entry, set_rules
from tirocinio_smart.models import AppSettings, Feedback, Internship, Proposal

PATH = "/api/settings/app"
PUBLIC = "/api/app-config"


class ReadingTests(WorldTestCase):
    def test_the_defaults_before_the_first_save(self):
        defaults = app_settings_body()
        response = Browser().get(PUBLIC)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), {name: defaults[name] for name in ("features", "rules")})
        self.assertEqual(self.ok(self.admin, "GET", PATH), defaults)
        self.assertFalse(AppSettings.objects.exists())  # Reading creates nothing.

    def test_a_token_that_is_not_valid_is_not_even_read(self):
        for value in ("Bearer nonsense", "Bearer ", "Basic eDp5", "nonsense"):
            with self.subTest(value=value):
                response = Browser().get(PUBLIC, {"authorization": value})
                self.assertEqual(response.status_code, 200, response.content)
                response = Browser().get(PATH, {"authorization": value})
                self.assert_problem(response, 401, "UNAUTHENTICATED")

    def test_the_token_is_not_looked_up(self):
        headers = self.bearer(self.admin)
        with mock.patch("api.auth._find_user", return_value=self.admin) as lookup:
            self.assertEqual(Browser().get(PUBLIC, headers).status_code, 200)
            lookup.assert_not_called()
            self.assertEqual(Browser().get(PATH, headers).status_code, 200)
            lookup.assert_called_once()  # The control: a protected route does look it up.

    def test_only_the_administrator_reads_and_writes_the_settings(self):
        for user in (self.trainee, self.promoter_tutor, self.host_tutor):
            self.refused(user, "GET", PATH, 403, "FORBIDDEN")
            self.refused(user, "PUT", PATH, 403, "FORBIDDEN", app_settings_body(feedback=False))
        self.assertFalse(AppSettings.objects.exists())


class WritingTests(WorldTestCase):
    def put(self, body, status=200):
        return self.ok(self.admin, "PUT", PATH, body, status)

    def test_everything_saved_is_read_back_by_everybody(self):
        body = app_settings_body(
            feedback=False,
            proposals=False,
            recommendations=False,
            traineeCodeRequired=True,
            registerMaxHoursPerDay=24,
            registerWeekendsAllowed=False,
            registerEntryDeadlineDays=0,
        )
        made = self.put(body)
        self.assertEqual(made, body | {"version": 2})
        self.assertEqual(self.ok(self.admin, "GET", PATH), made)
        public = Browser().get(PUBLIC).json()
        self.assertEqual(public, {"features": made["features"], "rules": made["rules"]})
        back = self.put(app_settings_body(version=2, registerEntryDeadlineDays=365))
        self.assertEqual((back["version"], back["rules"]["registerEntryDeadlineDays"]), (3, 365))

    def test_nothing_changed_keeps_the_version(self):
        self.assertEqual(self.put(app_settings_body())["version"], 1)
        changed = app_settings_body(registerMaxHoursPerDay=8)
        self.assertEqual(self.put(changed)["version"], 2)
        self.assertEqual(self.put(changed | {"version": 2})["version"], 2)

    def test_an_old_version_changes_nothing(self):
        self.put(app_settings_body(registerMaxHoursPerDay=8))
        for version in (1, 3):
            with self.subTest(version=version):
                body = app_settings_body(version, registerMaxHoursPerDay=2, feedback=False)
                self.assertEqual(self.put(body, 409)["code"], "SETTINGS_CHANGED")
        now = self.ok(self.admin, "GET", PATH)
        self.assertEqual(now, app_settings_body(2, registerMaxHoursPerDay=8))

    def test_two_administrators_saving_at_once(self):
        real = QuerySet.select_for_update
        done = []

        def meanwhile(queryset, *args, **kwargs):
            if queryset.model is AppSettings and not done:
                done.append(True)  # Stops the recursion: the other save locks too.
                set_rules(register_max_hours_per_day=3, version=2)
            return real(queryset, *args, **kwargs)

        self.bearer(self.admin)
        with mock.patch.object(QuerySet, "select_for_update", autospec=True, side_effect=meanwhile):
            answer = self.put(app_settings_body(registerMaxHoursPerDay=8), 409)
        self.assertEqual((done, answer["code"]), ([True], "SETTINGS_CHANGED"))

    def assert_invalid(self, body, field):
        answer = self.put(body, 422)
        self.assertEqual(answer["code"], "VALIDATION_ERROR", answer)
        if field:
            self.assertEqual([e["field"] for e in answer["errors"]], [field], answer)
        self.assertFalse(AppSettings.objects.exists())

    def test_every_property_is_mandatory(self):
        full = app_settings_body(feedback=False)
        for name in ("version", "features", "rules"):
            with self.subTest(missing=name):
                self.assert_invalid({k: v for k, v in full.items() if k != name}, name)
        for group in ("features", "rules"):
            for name in full[group]:
                with self.subTest(missing=f"{group}.{name}"):
                    rest = {k: v for k, v in full[group].items() if k != name}
                    self.assert_invalid(full | {group: rest}, f"{group}.{name}")
        self.assert_invalid({}, None)

    def test_no_property_more(self):
        full = app_settings_body()
        self.assert_invalid(full | {"extra": 1}, "extra")
        for group in ("features", "rules"):
            self.assert_invalid(full | {group: full[group] | {"extra": 1}}, f"{group}.extra")

    def test_types_and_limits(self):
        booleans = (
            "feedback",
            "proposals",
            "recommendations",
            "traineeCodeRequired",
            "registerWeekendsAllowed",
        )
        wrong = [(name, value) for name in booleans for value in ("true", 1, 0, None)]
        wrong += [("registerMaxHoursPerDay", v) for v in ("8", 8.5, 8.0, 0, 25, -1, True)]
        wrong += [("registerEntryDeadlineDays", v) for v in ("1", 1.5, -1, 366, False)]
        for name, value in wrong:
            group = "features" if name in app_settings_body()["features"] else "rules"
            with self.subTest(name=name, value=value):
                self.assert_invalid(app_settings_body(**{name: value}), f"{group}.{name}")
        for version in ("1", 0, -1, 1.5, None, 2**31):
            with self.subTest(version=version):
                self.assert_invalid(app_settings_body(version), "version")


class FeatureTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        self.active = self.internship("ACTIVE")
        self.feedback = f"/api/internships/{self.active.id}/feedback"
        self.proposal = {"traineeId": str(self.trainee.id), "offerId": str(self.offer.id)}

    def calls(self):
        """(feature, who may call it, method, path, body, status when it is on)."""
        trainee = f"/api/trainees/{self.trainee.id}/recommendations"
        return (
            ("feedback", self.host_tutor, "GET", self.feedback, None, 200),
            ("feedback", self.promoter_tutor, "GET", self.feedback, None, 200),
            ("feedback", self.host_tutor, "POST", self.feedback, {"text": "x"}, 201),
            ("proposals", self.trainee, "GET", "/api/proposals", None, 200),
            ("proposals", self.promoter_tutor, "GET", "/api/proposals", None, 200),
            ("proposals", self.promoter_tutor, "POST", "/api/proposals", self.proposal, 201),
            ("recommendations", self.trainee, "GET", "/api/me/recommendations", None, 200),
            ("recommendations", self.promoter_tutor, "GET", trainee, None, 200),
        )

    def test_each_switch_closes_its_own_endpoints_only(self):
        for off in ("feedback", "proposals", "recommendations"):
            AppSettings.objects.all().delete()
            set_rules(**{off: False})
            for feature, user, method, path, body, status in self.calls():
                with self.subTest(off=off, feature=feature, method=method, role=user.role):
                    response = self.call(user, method, path, body)
                    if feature == off:
                        self.assert_problem(response, 403, "FEATURE_DISABLED")
                    else:
                        self.assertEqual(response.status_code, status, response.content)

    def test_the_role_and_the_body_are_checked_first(self):
        set_rules(feedback=False, proposals=False, recommendations=False)
        for user in (self.trainee, self.admin):
            self.refused(user, "GET", self.feedback, 403, "FORBIDDEN")
        self.refused(self.host_tutor, "GET", "/api/proposals", 403, "FORBIDDEN")
        self.refused(self.admin, "GET", "/api/me/recommendations", 403, "FORBIDDEN")
        self.refused(self.host_tutor, "POST", self.feedback, 422, "VALIDATION_ERROR", {})
        self.refused(self.promoter_tutor, "POST", "/api/proposals", 422, "VALIDATION_ERROR", {})
        self.assert_problem(self.call(None, "GET", self.feedback), 401, "UNAUTHENTICATED")

    def test_the_answer_says_nothing_about_who_owns_what(self):
        set_rules(feedback=False)
        for user in (self.host_tutor, self.other_host_tutor):
            self.refused(user, "GET", self.feedback, 403, "FEATURE_DISABLED")

    def test_the_data_is_hidden_and_comes_back(self):
        self.ok(self.host_tutor, "POST", self.feedback, {"text": "Bravo"}, 201)
        self.ok(self.promoter_tutor, "POST", "/api/proposals", self.proposal, 201)
        body = app_settings_body(feedback=False, proposals=False)
        self.ok(self.admin, "PUT", PATH, body)
        self.refused(self.host_tutor, "GET", self.feedback, 403, "FEATURE_DISABLED")
        self.refused(self.trainee, "GET", "/api/proposals", 403, "FEATURE_DISABLED")
        self.assertEqual((Feedback.objects.count(), Proposal.objects.count()), (1, 1))
        self.ok(self.admin, "PUT", PATH, app_settings_body(2))
        (seen,) = self.ok(self.host_tutor, "GET", self.feedback)
        self.assertEqual(seen["text"], "Bravo")
        self.assertEqual(len(self.ok(self.trainee, "GET", "/api/proposals")), 1)

    def test_erasing_a_trainee_takes_the_hidden_data_too(self):
        Feedback.objects.create(internship=self.active, author=self.host_tutor, text="ok")
        Proposal.objects.create(
            trainee=self.trainee, promoter_tutor=self.promoter_tutor, offer=self.offer
        )
        make_entry(self.active)
        self.active.status = "COMPLETED"
        self.active.save()
        set_rules(feedback=False, proposals=False)
        path = f"/api/users/{self.trainee.id}/erase"
        self.ok(self.admin, "POST", path, {"confirmEmail": self.trainee.email}, 204)
        for model in (Feedback, Proposal, Internship):
            self.assertFalse(model.objects.exists(), model.__name__)
