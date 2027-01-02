"""The interceptor, the FastAPI standard, GET /api/me, errors, limits and headers."""

import ast
import json
import re
from pathlib import Path
from unittest import TestCase, mock

from fastapi.routing import iter_route_contexts

from api.main import create_app
from api.security import access_of
from config import settings
from tests.browser import Browser, run_asgi
from tests.support import FORM, OAuthTestCase, make_host_organization, make_user
from tirocinio_smart.db import NotFound
from tirocinio_smart.models import Role
from tirocinio_smart.rules import RuleViolation

ROOT = Path(__file__).resolve().parent.parent

# What must be reachable without a token: how one is obtained or given up.
EXPECTED_PUBLIC = {
    ("GET", "/api/app-config"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("POST", "/api/auth/first-password"),
    ("GET", "/api/oauth/authorize"),
    ("POST", "/api/oauth/token"),
    ("POST", "/api/oauth/revoke_token"),
    # The probes of the platform (decision of the user).
    ("GET", "/health/live"),
    ("GET", "/health/ready"),
}

# The sign-up, the invitations and the recovery by email: none of it exists any more.
REMOVED = (
    ("POST", "/api/auth/register"),
    ("POST", "/api/auth/verify-email"),
    ("POST", "/api/auth/password-reset/request"),
    ("POST", "/api/auth/password-reset/confirm"),
    ("POST", "/api/invitations/lookup"),
    ("POST", "/api/invitations/accept"),
    ("POST", "/api/users/invitations"),
    ("POST", "/api/users/00000000-0000-0000-0000-000000000000/invitation"),
)

SECURITY_HEADERS = {
    "cache-control": "no-store",
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
    "cross-origin-opener-policy": "same-origin",
    "referrer-policy": "same-origin",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
}


# Everything else that exists: it needs a token.
EXPECTED_PROTECTED = {
    ("GET", "/api/me"),
    ("POST", "/api/me/password"),
    ("GET", "/api/users"),
    ("POST", "/api/users"),
    ("POST", "/api/users/{user_id}/temporary-password"),
    ("POST", "/api/users/{user_id}/deactivate"),
    ("POST", "/api/users/{user_id}/reactivate"),
    ("POST", "/api/users/{user_id}/erase"),
    ("PUT", "/api/users/{user_id}/trainee-code"),
    ("GET", "/api/host-organizations"),
    ("POST", "/api/host-organizations"),
    ("PUT", "/api/host-organizations/{host_organization_id}/agreement"),
    ("GET", "/api/host-organizations/{host_organization_id}/tutors"),
    ("POST", "/api/host-organizations/{host_organization_id}/tutors"),
    ("GET", "/api/settings/app"),
    ("PUT", "/api/settings/app"),
    ("GET", "/api/host-organizations/{host_organization_id}/pending-requests"),
    ("GET", "/api/offers"),
    ("GET", "/api/offers/{offer_id}"),
    ("GET", "/api/offers/{offer_id}/pending-requests"),
    ("POST", "/api/offers"),
    ("PUT", "/api/offers/{offer_id}"),
    ("GET", "/api/settings/internship-hours"),
    ("PUT", "/api/settings/internship-hours"),
    ("GET", "/api/promoter-tutors"),
    ("GET", "/api/me/trainee-profile"),
    ("PUT", "/api/me/trainee-profile"),
    ("GET", "/api/trainees"),
    ("GET", "/api/trainees/{trainee_id}"),
    ("GET", "/api/proposals"),
    ("POST", "/api/proposals"),
    ("GET", "/api/me/recommendations"),
    ("GET", "/api/trainees/{trainee_id}/recommendations"),
    ("GET", "/api/internships"),
    ("GET", "/api/internships/{internship_id}"),
    ("POST", "/api/internships"),
    ("POST", "/api/internships/{internship_id}/approve"),
    ("POST", "/api/internships/{internship_id}/reject"),
    ("POST", "/api/internships/{internship_id}/cancel"),
    ("POST", "/api/internships/{internship_id}/interrupt"),
    ("GET", "/api/internships/{internship_id}/register"),
    ("POST", "/api/internships/{internship_id}/register/entries"),
    ("PUT", "/api/internships/{internship_id}/register/entries/{entry_id}"),
    ("DELETE", "/api/internships/{internship_id}/register/entries/{entry_id}"),
    ("POST", "/api/internships/{internship_id}/register/approvals"),
    ("POST", "/api/internships/{internship_id}/register/entries/{entry_id}/reject"),
    ("POST", "/api/internships/{internship_id}/register/final-approval"),
    ("GET", "/api/notifications"),
    ("GET", "/api/notifications/unread-count"),
    ("POST", "/api/notifications/read-all"),
    ("POST", "/api/notifications/{notification_id}/read"),
    ("GET", "/api/internships/{internship_id}/feedback"),
    ("POST", "/api/internships/{internship_id}/feedback"),
}


def declared_routes(app):
    return {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }


class MeTests(OAuthTestCase):
    def me_of(self, user):
        response = self.get_me(self.tokens_for(user, Browser())["access_token"])
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_body_for_each_role(self):
        for index, role in enumerate(Role):
            with self.subTest(role=role):
                email = f"user{index}@example.test"
                host_organization = None
                if role == Role.HOST_TUTOR:
                    host_organization = make_host_organization(email)
                    user = host_organization.host_tutor
                else:
                    user = make_user(email, role)
                self.assertEqual(
                    self.me_of(user),
                    {
                        "id": str(user.id),
                        "email": user.email,
                        "firstName": "Mario",
                        "lastName": "Rossi",
                        "role": role.value,
                        "hostOrganizationId": str(host_organization.id)
                        if host_organization
                        else None,
                    },
                )

    def test_the_sign_in_cookie_does_not_authenticate_the_api(self):
        user = make_user()
        self.sign_in(user.email)
        self.assertEqual(self.client.get("/api/me").status_code, 401)


class InterceptorTests(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.token = self.tokens_for(self.user)["access_token"]
        self.authorization = {"authorization": f"Bearer {self.token}"}

    def assert_unauthenticated(self, response):
        self.assert_problem(response, 401, "UNAUTHENTICATED")
        self.assertEqual(response["WWW-Authenticate"], "Bearer")

    def test_missing_or_malformed_credentials(self):
        for headers in (
            {},
            {"authorization": "Bearer not-a-token"},
            {"authorization": "Basic dXNlcjpwdw=="},
            {"authorization": "Bearer"},
            {"authorization": "Bearer "},
            {"authorization": "Bearer \xff\x00"},
            {"authorization": self.token},
        ):
            with self.subTest(headers=headers):
                self.assert_unauthenticated(Browser().get("/api/me", headers))

    def test_token_elsewhere_than_the_header_is_ignored(self):
        self.assert_unauthenticated(Browser().get(f"/api/me?access_token={self.token}"))
        self.assert_unauthenticated(Browser().get("/api/me", {"cookie": f"token={self.token}"}))

    def test_scheme_is_case_insensitive(self):
        response = Browser().get("/api/me", {"authorization": f"bearer {self.token}"})
        self.assertEqual(response.status_code, 200)

    def test_public_routes_are_exactly_the_access_endpoints(self):
        app = create_app()
        public = {
            (method, route.path)
            for route in iter_route_contexts(app.routes)
            for method in route.methods
            if access_of(route.original_route).public
        }
        self.assertEqual(public, EXPECTED_PUBLIC)
        declared = declared_routes(app)
        self.assertEqual(declared, EXPECTED_PUBLIC | EXPECTED_PROTECTED)
        for method, path in sorted(declared):
            with self.subTest(method=method, path=path):
                response = Browser(app=app).request(method, path)
                blocked = b"UNAUTHENTICATED" in response.content
                # An anonymous sign-out answers 401 by itself, after passing the interceptor.
                if path != "/api/auth/logout":
                    self.assertEqual(blocked, (method, path) not in EXPECTED_PUBLIC)

    def test_near_misses_of_public_routes_open_nothing(self):
        """No endpoint runs: 404, 405 or the redirect, also without a token (decision of the
        user)."""
        for method, path, status in (
            ("GET", "/api/me/", 307),
            ("POST", "/api/auth/login/", 307),
            ("GET", "/api/auth/login", 405),
            ("POST", "/api/oauth/token/", 307),
            ("GET", "/api/oauth/authorize/", 307),
            ("HEAD", "/api/oauth/authorize", 405),
            ("OPTIONS", "/api/oauth/authorize", 405),
            ("GET", "/api/nothing", 404),
            ("GET", "/", 404),
            ("GET", "/api/health/live", 404),
            ("GET", "/api/health/ready", 404),
            ("GET", "/health", 404),
            ("GET", "/health/live/", 307),
            ("GET", "/health/ready/", 307),
            ("HEAD", "/health/live", 405),
            ("OPTIONS", "/health/ready", 405),
            ("POST", "/health/ready", 405),
        ):
            with self.subTest(method=method, path=path):
                response = Browser().request(method, path)
                self.assertEqual(response.status_code, status, response.content)

    def test_with_a_token_unknown_paths_and_methods_are_reported(self):
        for method, path, status, code in (
            ("GET", "/api/nothing", 404, "NOT_FOUND"),
            ("POST", "/api/me", 405, "METHOD_NOT_ALLOWED"),
        ):
            for headers in (self.authorization, {}):  # The same without one.
                with self.subTest(path=path, method=method, signed=bool(headers)):
                    response = Browser().request(method, path, headers=headers)
                    self.assert_problem(response, status, code)

    def test_a_foreign_origin_cannot_change_anything_even_with_a_token(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                headers = self.authorization | {"origin": "https://evil.example.test"}
                response = Browser().request(method, "/api/me", headers=headers)
                self.assert_problem(response, 403, "CSRF_FAILED")

    def test_configured_extra_origins_are_accepted(self):
        with mock.patch.object(settings, "CSRF_TRUSTED_ORIGINS", ["https://app.example.org"]):
            response = Browser().post(
                "/api/oauth/revoke_token",
                b"token=x&client_id=tirocinio-smart-fe",
                FORM,
                {"origin": "https://app.example.org"},
            )
        self.assertEqual(response.status_code, 200)

    def test_websockets_are_refused(self):
        scope = {"type": "websocket", "path": "/api/me", "query_string": b"", "headers": []}
        sent = run_asgi(create_app(), scope, [{"type": "websocket.connect"}])
        self.assertEqual(sent, [{"type": "websocket.close", "code": 1008}])

    def test_unexpected_errors_are_problem_documents_without_details(self):
        for target in (
            "tirocinio_smart.services.common.accounts.user_for_access_token",
            "api.presenters.user",
        ):
            with (
                self.subTest(target=target),
                mock.patch(target, side_effect=RuntimeError("s3cr3t detail")),
                self.assertLogs("api.main", "ERROR"),
            ):
                response = self.get_me(self.token)
            self.assert_problem(response, 500, "INTERNAL_ERROR")
            self.assertNotIn(b"s3cr3t", response.content)
            for name, value in SECURITY_HEADERS.items():
                self.assertEqual(response[name], value)

    def test_domain_errors_are_translated(self):
        for error, status, code in (
            (RuleViolation("SKILL_TOO_LONG"), 422, "SKILL_TOO_LONG"),
            (NotFound(), 404, "NOT_FOUND"),
        ):
            with self.subTest(code=code), mock.patch("api.presenters.user", side_effect=error):
                self.assert_problem(self.get_me(self.token), status, code)

    def test_security_headers_on_every_kind_of_answer(self):
        cases = (
            ("GET", "/api/me", self.authorization),
            ("GET", "/api/me", {}),
            ("GET", "/api/nothing", self.authorization),
            ("GET", "/api/oauth/authorize", {}),
            ("GET", "/api/me", {"host": "evil.example.test"}),
            ("POST", "/api/auth/login", {"origin": None}),
            ("POST", "/api/oauth/token", {}),
            ("POST", "/api/oauth/revoke_token", {"content-length": "999999"}),
        )
        for method, path, headers in cases:
            with self.subTest(method=method, path=path, headers=list(headers)):
                response = Browser().request(method, path, headers=headers)
                for name, value in SECURITY_HEADERS.items():
                    self.assertEqual(response[name], value, name)


class RemovedEndpointTests(OAuthTestCase):
    def test_not_found_with_and_without_a_token(self):
        admin = make_user("admin@ente.test", Role.ADMIN)
        token = self.tokens_for(admin, Browser())["access_token"]
        signed = {"authorization": f"Bearer {token}", "content-type": "application/json"}
        anonymous = {"content-type": "application/json"}
        for method, path in REMOVED:
            for headers in (signed, anonymous):
                with self.subTest(method=method, path=path, signed=headers is signed):
                    response = Browser().request(method, path, b"{}", headers)
                    self.assert_problem(response, 404, "NOT_FOUND")


class LimitTests(OAuthTestCase):
    POSTS = (
        ("/api/auth/login", "application/json"),
        ("/api/auth/first-password", "application/json"),
        ("/api/oauth/token", FORM),
        ("/api/oauth/revoke_token", FORM),
    )
    LIMIT = 64 * 1024

    def send(self, path, content_type, size, chunk_size=None, **headers):
        headers = {"content-type": content_type} | headers
        return Browser().request("POST", path, b"a" * size, headers, chunk_size)

    def test_declared_and_streamed_bodies_over_64_kib(self):
        for path, content_type in self.POSTS:
            for name, extra, chunk_size in (
                ("declared", {}, None),
                ("chunked without length", {"content-length": None}, 4096),
                ("lying length", {"content-length": "10"}, 4096),
            ):
                with self.subTest(path=path, how=name):
                    response = self.send(path, content_type, self.LIMIT + 1, chunk_size, **extra)
                    self.assert_problem(response, 413, "PAYLOAD_TOO_LARGE")

    def test_exactly_64_kib_is_read(self):
        for path, content_type in self.POSTS:
            with self.subTest(path=path):
                response = self.send(path, content_type, self.LIMIT, 4096)
                self.assertNotEqual(response.status_code, 413, response.content)
                self.assertLess(response.status_code, 500)

    def test_only_allowed_hosts(self):
        for method, path in sorted(EXPECTED_PUBLIC | {("GET", "/api/me")}):
            with self.subTest(path=path):
                response = Browser().request(method, path, headers={"host": "evil.example.test"})
                self.assert_problem(response, 400, "BAD_REQUEST")


class FastApiOnlyTests(TestCase):
    def test_nothing_of_django_is_left(self):
        forbidden = re.compile(r"(django|oauth2_provider)(\.|$)")
        sources = [ROOT / "manage.py"]
        for folder in ("api", "config", "tirocinio_smart", "tests"):
            sources += (ROOT / folder).rglob("*.py")
        for path in sources:
            imports = []
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom):
                    imports.append(node.module or "")
                elif isinstance(node, ast.Import):
                    imports += [a.name for a in node.names]
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertEqual([i for i in imports if forbidden.match(i)], [])
        requirements = (ROOT / "requirements.txt").read_text().lower()
        self.assertNotRegex(requirements, r"(?m)^(django|asgiref|sqlparse)")

    def test_the_back_end_serves_no_page(self):
        for folder in ("api", "config", "tirocinio_smart"):
            self.assertEqual(list((ROOT / folder).rglob("*.html")), [])


class OpenApiTests(TestCase):
    def test_schema_is_not_served_without_debug(self):
        response = Browser().get("/api/openapi.json")
        self.assert_status_and_no_schema(response)

    def assert_status_and_no_schema(self, response):
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"openapi", response.content)

    def test_schema_is_public_with_debug(self):
        with mock.patch.object(settings, "DEBUG", True):
            app = create_app()
        response = Browser(app=app).get("/api/openapi.json")
        self.assertEqual(response.status_code, 200)
        paths = response.json()["paths"]
        self.assertIn("/api/me", paths)
        for method, path in EXPECTED_PROTECTED:
            self.assertIn("security", paths[path][method.lower()], path)
        for method, path in EXPECTED_PUBLIC:
            self.assertNotIn("security", paths[path][method.lower()], path)
        for path in ("/docs", "/redoc", "/api/docs"):
            self.assertEqual(Browser(app=app).get(path).status_code, 404)
        self.assertNotIn("RuleViolation", json.dumps(paths))


class ReadmeTests(TestCase):
    def test_the_endpoints_named_in_the_readme_exist(self):
        text = (ROOT / "README.md").read_text()
        named = set(re.findall(r"`(GET|POST|PUT|PATCH|DELETE) (/api/[^`?\s]+)", text))
        named.discard(("GET", "/api/openapi.json"))  # Only with DEBUG, and not in itself.
        self.assertIn(("POST", "/api/oauth/token"), named)  # The search does find them.
        with mock.patch.object(settings, "DEBUG", False):
            declared = declared_routes(create_app())
        self.assertEqual(named - declared, set())
