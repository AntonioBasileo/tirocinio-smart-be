"""The access declared on each endpoint (api.security) and enforced by AuthMiddleware."""

import secrets
from unittest import mock
from urllib.parse import unquote
from uuid import uuid4

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings
from fastapi import APIRouter
from fastapi.routing import APIRoute, iter_route_contexts

from api.main import create_app
from api.routes import ROUTERS
from api.security import SecuredRoute, authenticated, permit_all, roles_allowed
from config.asgi import app as application
from tests import test_access_log
from tests.browser import Browser
from tests.support import later, make_user
from tests.test_api import EXPECTED_PUBLIC
from tests.test_health import forget_checks
from tests.world import WorldTestCase
from tirocinio_smart.models import Role, User

ADMIN, TRAINEE = Role.ADMIN, Role.TRAINEE


def endpoint():
    return {}


def named(name):
    """An endpoint that tells which one ran."""

    def handler():
        return {"ran": name}

    return handler


class StartupTests(SimpleTestCase):
    def assert_does_not_start(self, router):
        with (
            mock.patch("api.main.ROUTERS", (*ROUTERS, router)),
            self.assertRaisesMessage(ImproperlyConfigured, "/undeclared"),
        ):
            create_app()

    def test_without_an_annotation(self):
        router = APIRouter(route_class=SecuredRoute)
        router.add_api_route("/undeclared", named("x"), methods=["GET"])
        self.assert_does_not_start(router)

    def test_with_the_annotation_above_the_route_decorator(self):
        for annotation in (permit_all, authenticated, roles_allowed(ADMIN)):
            with self.subTest(annotation=annotation):
                router = APIRouter(route_class=SecuredRoute)
                annotation(router.get("/undeclared")(named("x")))
                self.assert_does_not_start(router)

    def test_a_route_class_that_does_not_read_the_declaration(self):
        router = APIRouter(route_class=APIRoute)
        router.get("/undeclared")(permit_all(named("x")))
        self.assert_does_not_start(router)

    def test_a_websocket(self):
        router = APIRouter()
        router.add_api_websocket_route("/undeclared", named("x"))
        self.assert_does_not_start(router)


class DeclarationTests(SimpleTestCase):
    def test_only_one_per_endpoint(self):
        annotations = (permit_all, authenticated, roles_allowed(ADMIN))
        for first in annotations:
            for second in (*annotations, permit_all(read_token=False)):
                with self.subTest(first=first, second=second):
                    declared = first(named("x"))
                    with self.assertRaisesMessage(ImproperlyConfigured, "twice"):
                        second(declared)

    def test_roles_allowed_needs_roles(self):
        # The second is `@roles_allowed` written without parentheses.
        for arguments in ((), (endpoint,), ("ADMIN",), (ADMIN, None), ([ADMIN],)):
            with self.subTest(arguments=arguments), self.assertRaises(ImproperlyConfigured):
                roles_allowed(*arguments)

    def test_authenticated_with_parentheses_declares_nothing(self):
        with self.assertRaises(TypeError):
            authenticated()


class AddedAfterTheStartTests(WorldTestCase):
    def test_without_a_declaration_it_is_closed_to_everyone(self):
        app = create_app()
        ran = mock.Mock(return_value={})
        plain = APIRouter()
        plain.add_api_route("/late-router", lambda: ran(), methods=["GET"])
        app.include_router(plain)
        app.add_api_route("/late-app", lambda: ran(), methods=["GET"])
        above = APIRouter(route_class=SecuredRoute)
        permit_all(above.get("/late-above")(lambda: ran()))
        app.include_router(above)
        for path in ("/late-router", "/late-app", "/late-above"):
            with self.subTest(path=path, caller=None):
                self.assert_problem(Browser(app=app).get(path), 401, "UNAUTHENTICATED")
            for user in (self.trainee, self.promoter_tutor, self.host_tutor, self.admin):
                with self.subTest(path=path, caller=user.role):
                    response = Browser(app=app).get(path, self.bearer(user))
                    self.assert_problem(response, 403, "FORBIDDEN")
        ran.assert_not_called()


class PublicTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        forget_checks()
        self.addCleanup(forget_checks)

    def outcome(self, method, path, headers=None):
        response = Browser().request(method, path, headers=headers)
        code = response.json().get("code") if response.content[:1] == b"{" else None
        return response.status_code, code

    def assert_as_anonymous(self, token):
        for method, path in sorted(EXPECTED_PUBLIC):
            with self.subTest(method=method, path=path):
                anonymous = self.outcome(method, path)
                sent = self.outcome(method, path, {"authorization": f"Bearer {token}"})
                self.assertEqual(sent, anonymous)
                self.assertNotEqual(anonymous[0], 403)

    def token_of(self, user):
        return self.bearer(user)["authorization"].split()[1]

    def test_a_false_token(self):
        self.assert_as_anonymous(secrets.token_urlsafe(32))

    def test_an_expired_token(self):
        token = self.token_of(self.trainee)
        with later(days=2):
            self.assertEqual(self.get_me(token).status_code, 401)
            self.assert_as_anonymous(token)

    def test_the_token_of_a_disabled_user(self):
        token = self.token_of(self.trainee)
        User.objects.filter(pk=self.trainee.pk).update(status=User.Status.DISABLED)
        self.assertEqual(self.get_me(token).status_code, 401)
        self.assert_as_anonymous(token)

    def test_anyone_signs_in_whatever_the_token_sent(self):
        user = make_user("free@example.test")
        response = Browser().post(
            "/api/auth/login",
            f'{{"email": "{user.email}", "password": "wrong"}}',
            headers={"authorization": "Bearer false"},
        )
        self.assert_problem(response, 401, "INVALID_CREDENTIALS")
        self.assertEqual(self.sign_in(user.email, browser=Browser()).status_code, 200)


class ReadAtEveryRequestTests(WorldTestCase):
    def test_a_role_or_status_changed_in_the_database(self):
        headers = self.bearer(self.promoter_tutor)
        user = User.objects.filter(pk=self.promoter_tutor.pk)

        def statuses():
            return [
                Browser().get(path, headers).status_code
                for path in ("/api/trainees", "/api/users", "/api/me")
            ]

        self.assertEqual(statuses(), [200, 403, 200])
        user.update(role=ADMIN)
        self.assertEqual(statuses(), [403, 200, 200])
        user.update(status=User.Status.DISABLED)
        self.assertEqual(statuses(), [401, 401, 401])


class BeforeTheBodyTests(WorldTestCase):
    def send(self, headers):
        """A body that is neither JSON nor declared so; tells whether it was asked for."""
        asked = []

        async def app(scope, receive, send):
            async def counted():
                asked.append(True)
                return await receive()

            await application(scope, counted, send)

        headers = headers | {"content-type": "text/plain"}
        response = Browser(app=app).request("POST", "/api/users", b"{not json", headers)
        return response, bool(asked)

    def test_who_may_not_call_is_refused_without_reading_it(self):
        refused = [self.bearer(u) for u in (self.trainee, self.promoter_tutor, self.host_tutor)]
        allowed = self.bearer(self.admin)
        users = User.objects.count()
        for headers in refused:
            response, asked = self.send(headers)
            self.assert_problem(response, 403, "FORBIDDEN")
            self.assertFalse(asked)
        response, asked = self.send({})
        self.assert_problem(response, 401, "UNAUTHENTICATED")
        self.assertFalse(asked)
        response, asked = self.send(allowed)
        self.assert_problem(response, 415, "UNSUPPORTED_MEDIA_TYPE")
        self.assertTrue(asked)
        self.assertEqual(User.objects.count(), users)


class OverlappingRoutesTests(WorldTestCase):
    """The access checked is that of the route that runs."""

    def app(self, *routes):
        """Routes of (method, path, annotation, name), each on a router of its own, in order."""
        app = create_app()
        for method, path, annotation, name in routes:
            router = APIRouter(route_class=SecuredRoute)
            router.add_api_route(path, annotation(named(name)), methods=[method])
            app.include_router(router, prefix="/t")
        return app

    def outcomes(self, app, path, method="GET"):
        """For nobody, a trainee and an administrator: the route that ran, or the status."""
        found = []
        for user in (None, self.trainee, self.admin):
            headers = self.bearer(user) if user else {}
            response = Browser(app=app).request(method, path, headers=headers)
            ok = response.status_code == 200
            found.append(response.json()["ran"] if ok else response.status_code)
        return found

    def test_the_first_route_that_matches_decides(self):
        parameter = ("GET", "/{item}", roles_allowed(ADMIN), "parameter")
        literal = ("GET", "/special", roles_allowed(TRAINEE), "literal")
        app = self.app(parameter, literal)
        self.assertEqual(self.outcomes(app, "/t/special"), [401, 403, "parameter"])
        app = self.app(literal, parameter)
        self.assertEqual(self.outcomes(app, "/t/special"), [401, "literal", 403])
        self.assertEqual(self.outcomes(app, "/t/other"), [401, 403, "parameter"])

    def test_a_public_route_does_not_open_the_one_that_runs_instead(self):
        closed = ("GET", "/{rest:path}", roles_allowed(ADMIN), "closed")
        opened = ("GET", "/open", permit_all, "open")
        app = self.app(closed, opened)
        self.assertEqual(self.outcomes(app, "/t/open"), [401, 403, "closed"])
        app = self.app(opened, closed)
        self.assertEqual(self.outcomes(app, "/t/open"), ["open"] * 3)
        self.assertEqual(self.outcomes(app, "/t/open/more"), [401, 403, "closed"])

    def test_the_method_chooses_too(self):
        app = self.app(
            ("GET", "/same", permit_all, "read"),
            ("POST", "/same", roles_allowed(ADMIN), "write"),
        )
        self.assertEqual(self.outcomes(app, "/t/same"), ["read"] * 3)
        self.assertEqual(self.outcomes(app, "/t/same", "POST"), [401, 403, "write"])


class PathVariantTests(WorldTestCase):
    def status(self, path, user=None, method="GET", app=application):
        headers = self.bearer(user) if user else {}
        return Browser(app=app).request(method, path, headers=headers).status_code

    def test_trailing_and_double_slash(self):
        # The redirect carries no data, and the address it names is checked again.
        for path, trainee in (
            ("/api/users/", 307),
            ("http://localhost//api/users", 404),
            ("/api//users", 404),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.status(path), 401)
                self.assertEqual(self.status(path, self.trainee), trainee)
        response = Browser().get("/api/users/", self.bearer(self.trainee))
        self.assertEqual(response.content, b"")

    def test_an_encoded_slash_reaches_the_check_of_the_route_it_reaches(self):
        # The server decodes the path before both the check and the router.
        path = unquote(f"/api/offers/{uuid4()}%2Fpending-requests")
        self.assertEqual(self.status(path, self.trainee), 403)
        self.assertEqual(self.status(path), 401)

    def test_head_and_options_run_no_endpoint(self):
        paths = {route.path for route in iter_route_contexts(application.routes)}
        for route_path in sorted(paths):
            path = route_path.replace("{", "").replace("}", "")
            for method in ("HEAD", "OPTIONS"):
                with self.subTest(method=method, path=path):
                    self.assertEqual(self.status(path, method=method), 401)
                    self.assertEqual(self.status(path, self.admin, method), 405)

    def test_under_a_root_path(self):
        async def app(scope, receive, send):
            prefixed = {**scope, "root_path": "/base", "path": "/base" + scope["path"]}
            await application(prefixed, receive, send)

        self.assertEqual(self.status("/api/me", app=app), 401)
        self.assertEqual(self.status("/api/me", self.trainee, app=app), 200)
        self.assertEqual(self.status("/api/users", self.trainee, app=app), 403)
        self.assertEqual(self.status("/api/users", self.admin, app=app), 200)
        self.assertEqual(self.status("/health/live", app=app), 204)
        no_origin = Browser(app=app).request("POST", "/api/auth/login", headers={"origin": None})
        self.assert_problem(no_origin, 403, "CSRF_FAILED")
        public = Browser(app=app).post("/api/auth/login", "{}")
        self.assert_problem(public, 422, "VALIDATION_ERROR")
        with mock.patch("api.auth._find_user") as find_user:
            response = Browser(app=app).get("/health/live", {"authorization": "Bearer x"})
        self.assertEqual(response.status_code, 204)
        find_user.assert_not_called()


class ServerPathTests(SimpleTestCase):
    def test_percent_encoded_paths_with_a_real_server(self):
        requests = (
            ("GET", "/%68ealth/live"),
            ("GET", "/api/%6de"),
            ("GET", "/api%2Fusers"),
            ("GET", "/health%2Flive%2F"),
            ("GET", "/health/live%3F"),
            ("GET", "/health/%256Cive"),
        )
        statuses, _out, err = test_access_log.ServerTests.serve(self, requests)
        self.assertEqual(statuses, [204, 401, 401, 401, 401, 401], err)


class OpenApiAccessTests(WorldTestCase):
    PATH = "/api/openapi.json"
    OTHERS = ("HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE")

    def status(self, app, method, path=PATH, headers=None):
        return Browser(app=app).request(method, path, headers=headers).status_code

    def test_with_debug_only_get_is_public(self):
        with override_settings(DEBUG=True):
            app = create_app()
        self.assertEqual(self.status(app, "GET"), 200)
        false = {"authorization": "Bearer false"}
        self.assertEqual(self.status(app, "GET", headers=false), 200)
        self.assertEqual(self.status(app, "GET", self.PATH + "/"), 401)
        for method in self.OTHERS:
            with self.subTest(method=method):
                self.assertEqual(self.status(app, method), 401)

    def test_without_debug_there_is_no_schema(self):
        with override_settings(DEBUG=False):
            app = create_app()
        for method in ("GET", *self.OTHERS):
            with self.subTest(method=method):
                self.assertEqual(self.status(app, method), 401)
        self.assertEqual(self.status(app, "GET", headers=self.bearer(self.admin)), 404)
