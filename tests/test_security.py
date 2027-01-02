"""The access declared on each endpoint (api.security): a dependency, the first of its route."""

import asyncio
import secrets
import tempfile
from unittest import TestCase, mock
from urllib.parse import unquote
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import iter_route_contexts

from api.main import create_app
from api.routes import ROUTERS
from api.security import (
    ConfigurationError,
    authenticated,
    check_access_declarations,
    permit_all,
    roles_allowed,
)
from config import settings
from config.asgi import app as application
from tests import test_access_log
from tests.browser import Browser
from tests.orm import rows
from tests.support import later, make_user
from tests.test_api import EXPECTED_PUBLIC
from tests.test_health import forget_checks
from tests.world import WorldTestCase
from tirocinio_smart.models import Role, User
from tirocinio_smart.services.common import accounts

ADMIN, TRAINEE = Role.ADMIN, Role.TRAINEE


def endpoint():
    return {}


def named(name):
    """An endpoint that tells which one ran."""

    def handler():
        return {"ran": name}

    return handler


class StartupTests(TestCase):
    """The application does not start with a route that does not say who may call it."""

    def assert_does_not_start(self, *routers, message="/undeclared"):
        with (
            mock.patch("api.main.ROUTERS", (*ROUTERS, *routers)),
            self.assertRaisesRegex(ConfigurationError, message),
        ):
            create_app()

    def route(self, **options):
        router = APIRouter(**options)
        router.add_api_route("/undeclared", named("x"), methods=["GET"])
        return router

    def declared(self, *dependencies, **options):
        router = APIRouter(**options)
        router.add_api_route(
            "/undeclared", named("x"), methods=["GET"], dependencies=list(dependencies)
        )
        return router

    def test_without_a_declaration(self):
        self.assert_does_not_start(self.route())

    def test_the_control_one_declaration_in_first_place_starts(self):
        for marker in (permit_all(), authenticated(), roles_allowed(ADMIN)):
            router = self.declared(marker, Depends(lambda: None))
            with mock.patch("api.main.ROUTERS", (*ROUTERS, router)):
                create_app()

    def test_two_declarations(self):
        markers = (permit_all, authenticated, lambda: roles_allowed(ADMIN))
        for first in markers:
            for second in (*markers, lambda: permit_all(read_token=False)):
                with self.subTest(first=first, second=second):
                    self.assert_does_not_start(self.declared(first(), second()))

    def test_a_declaration_that_is_not_first(self):
        self.assert_does_not_start(self.declared(Depends(lambda: None), authenticated()))

    def test_a_declaration_on_the_router_and_on_the_route(self):
        self.assert_does_not_start(
            self.declared(authenticated(), dependencies=[permit_all(read_token=False)])
        )

    def test_dependencies_of_the_application(self):
        class WithDependency(FastAPI):
            def __init__(self, **options):
                super().__init__(dependencies=[Depends(lambda: None)], **options)

        with mock.patch("api.main.FastAPI", WithDependency):
            self.assert_does_not_start(message="first dependency")

    def test_dependencies_of_the_inclusion_of_a_router(self):
        inner = self.declared(authenticated())
        app = create_app()
        app.include_router(inner, prefix="/t", dependencies=[Depends(lambda: None)])
        with self.assertRaisesRegex(ConfigurationError, "/t/undeclared"):
            check_access_declarations(app, frozenset())
        outer = APIRouter()
        outer.include_router(inner, dependencies=[Depends(lambda: None)])
        self.assert_does_not_start(outer)
        outermost = APIRouter()
        middle = APIRouter()
        middle.include_router(inner)
        outermost.include_router(middle, dependencies=[Depends(lambda: None)])
        self.assert_does_not_start(outermost)
        plain = APIRouter()  # The control: an inclusion without dependencies starts.
        plain.include_router(inner, prefix="/t")
        app = create_app()
        app.include_router(plain)
        check_access_declarations(app, frozenset())

    def lifespan(self, app):
        messages = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
        sent = []

        async def receive():
            return messages.pop(0)

        async def send(message):
            sent.append(message)

        asyncio.run(app({"type": "lifespan", "state": {}}, receive, send))
        return [message["type"] for message in sent]

    def test_a_route_added_after_create_app_stops_the_server_from_starting(self):
        self.assertEqual(
            self.lifespan(create_app()),
            ["lifespan.startup.complete", "lifespan.shutdown.complete"],
        )
        app = create_app()
        app.add_api_route("/undeclared", named("x"), methods=["GET"])
        with self.assertRaisesRegex(ConfigurationError, "/undeclared"):
            self.lifespan(app)

    def test_a_declaration_among_the_parameters_counts_only_if_it_runs_first(self):
        marker = authenticated()

        def handler(_access=marker):
            return {}

        router = APIRouter()
        router.add_api_route("/undeclared", handler, methods=["GET"])
        with mock.patch("api.main.ROUTERS", (*ROUTERS, router)):
            app = create_app()
        self.assertEqual(Browser(app=app).get("/undeclared").status_code, 401)  # Enforced.
        router = APIRouter()
        router.add_api_route(
            "/undeclared", handler, methods=["GET"], dependencies=[Depends(lambda: None)]
        )
        self.assert_does_not_start(router)

    def test_added_to_the_application(self):
        app = create_app()
        app.add_api_route("/undeclared", named("x"), methods=["GET"])
        with self.assertRaisesRegex(ConfigurationError, "/undeclared"):
            check_access_declarations(app, frozenset())

    def test_a_mount_and_a_websocket(self):
        app = create_app()
        app.mount("/undeclared", FastAPI())
        with self.assertRaisesRegex(ConfigurationError, "/undeclared"):
            check_access_declarations(app, frozenset())
        router = APIRouter()
        router.add_api_websocket_route("/undeclared", named("x"))
        self.assert_does_not_start(router)

    def test_a_frontend_of_files(self):
        with tempfile.TemporaryDirectory() as folder:
            message = r"app.frontend\(\) serves files without any access check"
            router = APIRouter()
            router.frontend("/site", directory=folder)
            self.assert_does_not_start(router, message=message)
            outer = APIRouter()
            outer.include_router(router, prefix="/inner")
            self.assert_does_not_start(outer, message=message)

            class WithFrontend(FastAPI):
                def __init__(self, **kwargs):
                    super().__init__(**kwargs)
                    self.frontend("/site", directory=folder)

            with mock.patch("api.main.FastAPI", WithFrontend):
                self.assert_does_not_start(message=message)

    def test_roles_allowed_needs_roles(self):
        for arguments in ((), (endpoint,), ("ADMIN",), (ADMIN, None), ([ADMIN],)):
            with self.subTest(arguments=arguments), self.assertRaises(ConfigurationError):
                roles_allowed(*arguments)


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
        rows(User).filter(pk=self.trainee.pk).update(status=User.Status.DISABLED)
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
        user = rows(User).filter(pk=self.promoter_tutor.pk)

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
    """FastAPI reads the body before the dependencies: who may not call gets 401 or 403 all the
    same, never the error of the body."""

    BODIES = {
        "not JSON": b"{not json",
        "not UTF-8": b'{"email": "\xff\xfe"}',
        "deeply nested": b"[" * 30_000 + b"]" * 30_000,
        "too large": b"a" * (64 * 1024 + 1),
    }

    def test_access_comes_before_the_errors_of_the_body(self):
        callers = {
            "nobody": ({}, 401, "UNAUTHENTICATED"),
            "false token": ({"authorization": "Bearer false"}, 401, "UNAUTHENTICATED"),
            "trainee": (self.bearer(self.trainee), 403, "FORBIDDEN"),
            "promoter tutor": (self.bearer(self.promoter_tutor), 403, "FORBIDDEN"),
            "host tutor": (self.bearer(self.host_tutor), 403, "FORBIDDEN"),
        }
        users = rows(User).count()
        for name, body in self.BODIES.items():
            for content_type in ("application/json", "text/plain"):
                for caller, (headers, status, code) in callers.items():
                    with self.subTest(body=name, type=content_type, caller=caller):
                        sent = headers | {"content-type": content_type}
                        response = Browser().request("POST", "/api/users", body, sent)
                        if name == "too large":  # Refused on its declared length, before all.
                            self.assert_problem(response, 413, "PAYLOAD_TOO_LARGE")
                        else:
                            self.assert_problem(response, status, code)
        self.assertEqual(rows(User).count(), users)

    def test_a_body_too_large_without_a_declared_length(self):
        """Found only while it is read: the access is looked at again before saying so."""
        for caller, headers, status in (
            ("nobody", {}, 401),
            ("trainee", self.bearer(self.trainee), 403),
            ("administrator", self.bearer(self.admin), 413),
        ):
            with self.subTest(caller=caller):
                sent = headers | {"content-type": "application/json", "content-length": None}
                body = self.BODIES["too large"]
                response = Browser().request("POST", "/api/users", body, sent, chunk_size=4096)
                self.assertEqual(response.status_code, status, response.content)

    def test_who_may_call_gets_the_error_of_the_body(self):
        headers = self.bearer(self.admin) | {"content-type": "application/json"}
        expected = {"not JSON": 422, "not UTF-8": 400, "deeply nested": 422, "too large": 413}
        for name, body in self.BODIES.items():
            with self.subTest(body=name):
                response = Browser().request("POST", "/api/users", body, headers)
                self.assertEqual(response.status_code, expected[name], response.content)
                self.assertEqual(response["Content-Type"], "application/problem+json")


class OverlappingRoutesTests(WorldTestCase):
    """The access checked is that of the route that runs."""

    def app(self, *routes):
        """Routes of (method, path, annotation, name), each on a router of its own, in order."""
        app = create_app()
        for method, path, annotation, name in routes:
            router = APIRouter()
            router.add_api_route(path, named(name), methods=[method], dependencies=[annotation])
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
        opened = ("GET", "/open", permit_all(), "open")
        app = self.app(closed, opened)
        self.assertEqual(self.outcomes(app, "/t/open"), [401, 403, "closed"])
        app = self.app(opened, closed)
        self.assertEqual(self.outcomes(app, "/t/open"), ["open"] * 3)
        self.assertEqual(self.outcomes(app, "/t/open/more"), [401, 403, "closed"])

    def test_the_method_chooses_too(self):
        app = self.app(
            ("GET", "/same", permit_all(), "read"),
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
        for path, status in (
            ("/api/users/", 307),
            ("http://localhost//api/users", 404),
            ("/api//users", 404),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.status(path), status)
                self.assertEqual(self.status(path, self.trainee), status)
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
                    signed = self.bearer(self.admin)  # Signing in runs endpoints: before.
                    with mock.patch("fastapi.routing.run_endpoint_function") as run:
                        for headers in ({}, signed):
                            response = Browser().request(method, path, headers=headers)
                            self.assertEqual(response.status_code, 405, response.content)
                    run.assert_not_called()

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
        with mock.patch.object(accounts, "user_for_access_token") as find_user:
            response = Browser(app=app).get("/health/live", {"authorization": "Bearer x"})
        self.assertEqual(response.status_code, 204)
        find_user.assert_not_called()


class ServerPathTests(TestCase):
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
        self.assertEqual(statuses, [204, 401, 401, 307, 404, 404], err)


class AnswerTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        forget_checks()
        self.addCleanup(forget_checks)

    def test_the_status_of_ordinary_and_wrong_requests(self):
        trainee, admin = self.bearer(self.trainee), self.bearer(self.admin)
        for method, path, headers, status in (
            ("GET", "/api/me", trainee, 200),
            ("GET", "/api/users", admin, 200),
            ("GET", "/api/users", trainee, 403),
            ("GET", "/api/offers/not-an-id", trainee, 404),
            ("GET", "/api/nothing", trainee, 404),
            ("GET", "/api/nothing", {}, 404),
            ("DELETE", "/api/me", trainee, 405),
            ("HEAD", "/api/users", admin, 405),
            ("POST", "/health/live", admin, 405),
            ("GET", "/api/users/", admin, 307),
            ("GET", "/api/users/", {}, 307),
            ("GET", "/health/live", {}, 204),
            ("GET", "/health/ready", {}, 204),
            ("GET", "/api/oauth/authorize", {}, 302),  # To the sign-in page.
            ("POST", "/api/auth/logout", {}, 401),
        ):
            with self.subTest(method=method, path=path, signed=bool(headers)):
                response = Browser().request(method, path, headers=headers)
                self.assertEqual(response.status_code, status, response.content)


class OpenApiAccessTests(WorldTestCase):
    PATH = "/api/openapi.json"
    OTHERS = ("HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE")

    def status(self, app, method, path=PATH, headers=None):
        return Browser(app=app).request(method, path, headers=headers).status_code

    def test_with_debug_only_get_is_served(self):
        with mock.patch.object(settings, "DEBUG", True):
            app = create_app()
        self.assertEqual(self.status(app, "GET"), 200)
        false = {"authorization": "Bearer false"}
        self.assertEqual(self.status(app, "GET", headers=false), 200)
        self.assertEqual(self.status(app, "GET", self.PATH + "/"), 307)
        self.assertEqual(self.status(app, "HEAD"), 200)  # The headers of the GET.
        for method in self.OTHERS:
            if method != "HEAD":
                with self.subTest(method=method):
                    self.assertEqual(self.status(app, method), 405)

    def test_without_debug_there_is_no_schema(self):
        with mock.patch.object(settings, "DEBUG", False):
            app = create_app()
        for method in ("GET", *self.OTHERS):
            with self.subTest(method=method):
                self.assertEqual(self.status(app, method), 404)
        self.assertEqual(self.status(app, "GET", headers=self.bearer(self.admin)), 404)
