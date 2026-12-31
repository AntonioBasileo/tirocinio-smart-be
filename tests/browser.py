"""A minimal browser over the real ASGI application (standard library only)."""

import asyncio
import json
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

from django.utils.datastructures import CaseInsensitiveMapping

from config.asgi import app as application

ORIGIN = "https://localhost"


def run_asgi(app, scope, messages):
    """Drive one ASGI connection and return what the application sent."""
    sent = []

    async def run():
        pending = list(messages)

        async def receive():
            if pending:
                return pending.pop(0)
            await asyncio.Event().wait()  # The client stays connected.

        async def send(message):
            sent.append(message)

        await asyncio.wait_for(app(scope, receive, send), timeout=30)

    asyncio.run(run())
    return sent


class Response:
    def __init__(self, status, headers, content, cookies):
        self.status_code = status
        self.headers = CaseInsensitiveMapping(headers)
        self.content = content
        self.cookies = cookies  # Only those set by this response.

    def __getitem__(self, name):
        return self.headers[name]

    def json(self):
        return json.loads(self.content)


class Browser:
    """Keeps cookies between requests. Like a real browser, it declares the Origin of every request
    that changes something; a header set to None is not sent."""

    def __init__(self, address="127.0.0.1", app=application):
        self.address = address
        self.app = app
        self.cookies = SimpleCookie()

    def request(self, method, path, body=b"", headers=None, chunk_size=None):
        url = urlsplit(path)
        sent_headers = {"host": "localhost", "content-length": str(len(body))}
        if method not in ("GET", "HEAD", "OPTIONS"):
            sent_headers["origin"] = ORIGIN
        sent_headers |= {k.lower(): v for k, v in (headers or {}).items()}
        sent_headers = {k: v for k, v in sent_headers.items() if v is not None}
        if self.cookies and "cookie" not in sent_headers:
            sent_headers["cookie"] = "; ".join(f"{k}={m.value}" for k, m in self.cookies.items())
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": url.path,
            "raw_path": url.path.encode(),
            "root_path": "",
            "query_string": url.query.encode(),
            "headers": [(k.encode(), v.encode("latin-1")) for k, v in sent_headers.items()],
            "client": (self.address, 50000),
            "server": ("localhost", 8080),
        }
        size = chunk_size or max(len(body), 1)
        chunks = [body[i : i + size] for i in range(0, len(body), size)] or [b""]
        messages = [
            {"type": "http.request", "body": chunk, "more_body": n < len(chunks) - 1}
            for n, chunk in enumerate(chunks)
        ]
        sent = run_asgi(self.app, scope, messages)
        start = next(m for m in sent if m["type"] == "http.response.start")
        received, cookies = {}, SimpleCookie()
        for key, value in start["headers"]:
            name, value = key.decode().lower(), value.decode("latin-1")
            if name == "set-cookie":
                cookies.load(value)
            received[name] = value
        for name, morsel in cookies.items():
            if str(morsel["max-age"]) == "0":
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = morsel.value
        content = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        return Response(start["status"], received, content, cookies)

    def get(self, path, headers=None):
        return self.request("GET", path, headers=headers)

    def post(self, path, data=b"", content_type="application/json", headers=None):
        body = data.encode() if isinstance(data, str) else data
        return self.request("POST", path, body, {"content-type": content_type} | (headers or {}))

    def sign_in(self, email, password):
        return self.post("/api/auth/login", json.dumps({"email": email, "password": password}))

    def sign_out(self, access_token=None):
        headers = {"authorization": f"Bearer {access_token}"} if access_token else {}
        return self.request("POST", "/api/auth/logout", headers=headers)
