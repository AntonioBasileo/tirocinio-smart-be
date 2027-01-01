"""The endpoints are split by role, each in its file, and each one declares who may call it."""

from django.core.exceptions import ImproperlyConfigured

from api.main import create_app
from api.routes import ROUTERS, admin, common, host_tutor, promoter_tutor, trainee
from api.security import roles_allowed
from tests.browser import Browser
from tests.test_access import MATRIX, A, C, P, S
from tests.test_api import EXPECTED_PUBLIC
from tests.world import WorldTestCase

BY_ROLE = {A: admin, S: trainee, P: promoter_tutor, C: host_tutor}


def declared():
    for router in ROUTERS:
        for route in router.routes:
            for method in route.methods:
                yield (method, route.path), route.endpoint.__module__


class PlacementTests(WorldTestCase):
    def test_every_endpoint_is_declared_once_in_the_file_of_who_may_call_it(self):
        found = list(declared())
        endpoints = dict(found)
        self.assertEqual(len(found), len(endpoints), "declared twice")
        self.assertEqual(set(endpoints), EXPECTED_PUBLIC | set(MATRIX))
        for key, module in endpoints.items():
            roles = MATRIX.get(key, ())
            expected = BY_ROLE[roles[0]] if len(roles) == 1 else common
            with self.subTest(endpoint=key):
                self.assertEqual(module, expected.__name__)


class NewEndpointTests(WorldTestCase):
    def test_a_new_endpoint_without_a_role_keeps_the_application_down(self):
        for role, module in BY_ROLE.items():
            before = len(module.router.routes)
            path = f"/new-of-{role.lower()}"
            module.router.add_api_route(path, lambda: None, methods=["GET"])
            try:
                with self.subTest(role=role), self.assertRaises(ImproperlyConfigured):
                    create_app()
            finally:
                del module.router.routes[before:]

    def test_a_new_endpoint_of_a_role_router_is_protected_and_checks_the_role(self):
        users = {S: self.trainee, P: self.promoter_tutor, C: self.host_tutor, A: self.admin}
        for role, module in BY_ROLE.items():
            path = f"/new-of-{role.lower()}"
            before = len(module.router.routes)
            endpoint = roles_allowed(role)(lambda: {"ok": True})
            module.router.add_api_route(path, endpoint, methods=["GET"])
            try:
                app = create_app()
                with self.subTest(role=role, caller=None):
                    response = Browser(app=app).get("/api" + path)
                    self.assert_problem(response, 401, "UNAUTHENTICATED")
                for caller, user in users.items():
                    with self.subTest(role=role, caller=caller):
                        response = Browser(app=app).get("/api" + path, self.bearer(user))
                        if caller == role:
                            self.assertEqual(response.status_code, 200, response.content)
                        else:
                            self.assert_problem(response, 403, "FORBIDDEN")
            finally:
                del module.router.routes[before:]
