"""The second check (api.security.SecuredRoute): an endpoint runs only if its own route is the
one AuthMiddleware checked. And no frontend route of FastAPI, which cannot declare its access."""

import asyncio
import tempfile
from contextlib import contextmanager
from unittest import mock

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase
from fastapi import APIRouter, FastAPI, Request
from fastapi.routing import APIRoute, iter_route_contexts

from api.main import create_app
from api.routes import ROUTERS
from api.security import CHECKED_ROUTE, SecuredRoute, permit_all
from config.asgi import app as application
from tests.browser import Browser
from tests.test_health import forget_checks
from tests.world import WorldTestCase


def context_of(path, method="GET"):
    """The route of the application declared with this path."""
    for route in iter_route_contexts(application.routes):
        if route.path == path and method in route.methods:
            return route
    raise AssertionError(f"No route {method} {path}")


@contextmanager
def middleware_finds(route):
    """The middleware disagrees with the router: it finds `route`, or nothing."""
    with mock.patch("api.auth.find_route", return_value=route):
        yield


class DisagreementTests(WorldTestCase):
    def setUp(self):
        super().setUp()
        forget_checks()
        self.addCleanup(forget_checks)
        # Before the simulation: obtaining a token goes through the routes.
        self.trainee_headers = self.bearer(self.trainee)
        self.admin_headers = self.bearer(self.admin)

    def assert_not_run(self, method, path, found, headers, status):
        """`status` is what the caller gets, and FastAPI runs no endpoint."""
        with (
            middleware_finds(found),
            mock.patch("fastapi.routing.run_endpoint_function") as run,
        ):
            response = Browser().request(method, path, headers=headers)
        self.assertEqual(response.status_code, status, response.content)
        run.assert_not_called()

    def test_the_spy_sees_the_endpoints_that_run(self):
        with mock.patch("fastapi.routing.run_endpoint_function", return_value=[]) as run:
            Browser().request("GET", "/api/promoter-tutors", headers=self.admin_headers)
            Browser().get("/health/live")
        self.assertEqual(run.call_count, 2)

    def test_every_route_of_the_application_has_the_second_check(self):
        routes = list(iter_route_contexts(application.routes))
        self.assertEqual(len(routes), 62)
        for route in routes:
            with self.subTest(path=route.path):
                self.assertIsInstance(route.original_route, SecuredRoute)

    def test_no_endpoint_runs_when_the_route_is_not_found(self):
        for route in iter_route_contexts(application.routes):
            path = route.path.replace("{", "").replace("}", "")
            for method in route.methods:
                with self.subTest(method=method, path=path):
                    with (
                        middleware_finds(None),
                        mock.patch("fastapi.routing.run_endpoint_function") as run,
                    ):
                        anonymous = Browser().request(method, path)
                        signed = Browser().request(method, path, headers=self.admin_headers)
                    self.assert_problem(anonymous, 401, "UNAUTHENTICATED")
                    # The probes do not read a token only when their route is found.
                    self.assert_problem(signed, 403, "FORBIDDEN")
                    run.assert_not_called()

    def test_another_protected_route_is_found(self):
        # One the trainee may call, in place of one of the administrators and of another of theirs.
        found = context_of("/api/me")
        for path in ("/api/users", "/api/notifications"):
            with self.subTest(path=path):
                self.assert_not_run("GET", path, found, self.trainee_headers, 403)
                self.assert_not_run("GET", path, found, {}, 401)

    def test_a_public_route_is_found_in_place_of_a_protected_one(self):
        for found in (context_of("/health/live"), context_of("/api/oauth/authorize")):
            for headers in ({}, self.trainee_headers, self.admin_headers):
                with self.subTest(found=found.path, signed=bool(headers)):
                    # The middleware lets anyone through to a public route: the route refuses.
                    self.assert_not_run("GET", "/api/users", found, headers, 403)

    def test_a_public_endpoint_too_runs_only_when_checked(self):
        found = context_of("/api/me")
        self.assert_not_run("GET", "/health/ready", found, self.admin_headers, 403)
        self.assert_not_run("GET", "/health/ready", found, {}, 401)

    def test_a_writing_request_does_not_run(self):
        found = context_of("/api/notifications/read-all", "POST")
        self.assert_not_run("POST", "/api/users", found, self.trainee_headers, 403)

    def test_the_client_cannot_say_which_route_was_checked(self):
        values = ("/api/users", str(id(context_of("/api/users").original_route)))
        for value in values:
            headers = self.admin_headers | {
                CHECKED_ROUTE: value,
                "checked-route": value,
                "x-checked-route": value,
                "cookie": f"{CHECKED_ROUTE}={value}",
                "content-type": "application/json",
            }
            with self.subTest(value=value), middleware_finds(None):
                response = Browser().request(
                    "GET",
                    f"/api/users?{CHECKED_ROUTE}={value}",
                    f'{{"{CHECKED_ROUTE}": "{value}"}}'.encode(),
                    headers,
                )
                self.assert_problem(response, 403, "FORBIDDEN")

    def test_a_value_already_in_the_state_is_overwritten(self):
        # The state of the server is shared by the requests: nothing of one may stay in it.
        shared = {CHECKED_ROUTE: context_of("/api/users").original_route}
        before = dict(shared)

        async def app(scope, receive, send):
            await application({**scope, "state": shared}, receive, send)

        with middleware_finds(None):
            response = Browser(app=app).get("/api/users", self.admin_headers)
        self.assert_problem(response, 403, "FORBIDDEN")
        response = Browser(app=app).get("/api/users", self.admin_headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(shared, before)

    def test_normal_requests_are_answered_as_before(self):
        trainee, admin = self.trainee_headers, self.admin_headers
        for method, path, headers, status in (
            ("GET", "/api/me", trainee, 200),
            ("GET", "/api/users", admin, 200),
            ("GET", "/api/users", trainee, 403),
            ("GET", "/api/offers/not-an-id", trainee, 404),
            ("GET", "/api/nothing", trainee, 404),
            ("GET", "/api/nothing", {}, 401),
            ("DELETE", "/api/me", trainee, 405),
            ("HEAD", "/api/users", admin, 405),
            ("POST", "/health/live", admin, 405),
            ("GET", "/api/users/", admin, 307),
            ("GET", "/api/users/", {}, 401),
            ("GET", "/health/live", {}, 204),
            ("GET", "/health/ready", {}, 204),
            ("GET", "/api/oauth/authorize", {}, 302),  # To the sign-in page.
            ("POST", "/api/auth/logout", {}, 401),
        ):
            with self.subTest(method=method, path=path, signed=bool(headers)):
                response = Browser().request(method, path, headers=headers)
                self.assertEqual(response.status_code, status, response.content)


class ConcurrentRequestsTests(SimpleTestCase):
    def test_each_request_keeps_the_route_checked_for_it(self):
        seen, inside = {}, []
        router = APIRouter(route_class=SecuredRoute)

        async def scenario():
            everyone_in = asyncio.Event()

            def endpoint_of(name):
                async def handler(request: Request):
                    inside.append(name)
                    if len(inside) == 2:
                        everyone_in.set()
                    await everyone_in.wait()  # Both requests are under way.
                    seen[name] = getattr(request.state, CHECKED_ROUTE).path

                return handler

            for name in ("first", "second"):
                router.add_api_route(f"/{name}", permit_all(endpoint_of(name)))
            with mock.patch("api.main.ROUTERS", (router,)):
                app = create_app()
            shared = {}

            async def call(path):
                sent = []
                scope = {
                    "type": "http",
                    "method": "GET",
                    "path": path,
                    "query_string": b"",
                    "headers": [(b"host", b"localhost")],
                    "state": shared,
                }

                async def receive():
                    return {"type": "http.request", "body": b""}

                async def send(message):
                    sent.append(message)

                await app(scope, receive, send)
                return sent[0]["status"]

            statuses = await asyncio.wait_for(
                asyncio.gather(call("/first"), call("/second")), timeout=10
            )
            return statuses, shared

        statuses, shared = asyncio.run(scenario())
        self.assertEqual(statuses, [200, 200])
        self.assertEqual(seen, {"first": "/first", "second": "/second"})
        self.assertEqual(shared, {})


class FrontendTests(SimpleTestCase):
    MESSAGE = "app.frontend() serves files without any access check"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def assert_does_not_start(self, *routers):
        with (
            mock.patch("api.main.ROUTERS", (*ROUTERS, *routers)),
            self.assertRaisesMessage(ImproperlyConfigured, self.MESSAGE),
        ):
            create_app()

    def test_on_the_application(self):
        folder = self.folder

        class WithFrontend(FastAPI):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self.frontend("/site", directory=folder)

        with (
            mock.patch("api.main.FastAPI", WithFrontend),
            self.assertRaisesMessage(ImproperlyConfigured, self.MESSAGE),
        ):
            create_app()

    def test_on_an_included_router(self):
        for route_class in (APIRoute, SecuredRoute):
            with self.subTest(route_class=route_class.__name__):
                router = APIRouter(route_class=route_class)
                router.frontend("/site", directory=self.folder)
                self.assert_does_not_start(router)

    def test_on_a_router_included_in_another(self):
        inner, outer = APIRouter(), APIRouter()
        inner.frontend("/site", directory=self.folder)
        outer.include_router(inner, prefix="/inner")
        self.assert_does_not_start(outer)
