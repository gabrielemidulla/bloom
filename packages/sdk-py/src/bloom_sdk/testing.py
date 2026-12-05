"""Test a module without Bloom core: a fake core answers the module's calls.

    from bloom_sdk import testing

    import main


    def test_poem(tmp_path):
        core = testing.FakeCore(main.app, tmp_path)
        core.on(
            "POST",
            "/inference/v1/chat/completions",
            lambda request: testing.chat_reply("Roses are red..."),
        )
        with core.client() as client:
            poem = client.post("/poem", json={"topic": "roses"}).json()
        assert poem["text"] == "Roses are red..."

Run tests from the module's directory, where its `migrations/` are.
"""

from collections.abc import Callable, Iterable
import http
import json
import pathlib
import urllib.parse

from fastapi import testclient
import httpx

from bloom_sdk import app as app_lib
from bloom_sdk import db as db_lib
from bloom_sdk import users

Handler = Callable[[httpx.Request], httpx.Response]

USER = users.UserInfo(
    id="00000000-0000-0000-0000-000000000001",
    name="Ada Lovelace",
    email="ada@example.com",
    role="member",
)
"""The user `FakeCore.client` calls the module as, unless told otherwise."""


class FakeCore:
    """Stands in for core: answers a module's calls and remembers them.

    Attributes:
        app: The module under test.
        requests: Every request the module sent to core, in order.
        settings: What `app.settings()` returns, as JSON; empty means the
            defaults. `app.save_settings` updates it.
    """

    def __init__(self, app: app_lib.Module, data_dir: pathlib.Path) -> None:
        """Points a module at this fake core and an empty data directory.

        Args:
            app: The module's app.
            data_dir: Its data directory for the test, e.g. `tmp_path`.
        """
        self.requests: list[httpx.Request] = []
        self.settings: dict[str, object] = {}
        self._routes: dict[tuple[str, str], Handler] = {}
        self.app = app
        app.data_dir = data_dir
        app.db = db_lib.Database(data_dir / "module.sqlite3")
        app.core.url = "http://core.test"
        app.core.token = "module-token"
        self.on("GET", "/module/settings", lambda _: _json(self.settings))
        self.on("PUT", "/module/settings", self._save_settings)

    def on(self, method: str, path: str, handler: Handler) -> None:
        """Answers the module's `method path` calls with a handler.

        Args:
            method: The HTTP method, e.g. `"POST"`.
            path: The path under core's `/api/v1`, e.g.
                `"/inference/v1/chat/completions"`.
            handler: Gets the request, returns the response.
        """
        self._routes[(method, path)] = handler

    def client(self, user: users.UserInfo = USER) -> testclient.TestClient:
        """Returns a client calling the module as core would, for a user.

        Use it as a context manager: that runs the module's startup,
        including its migrations. To call as someone else, pass
        `headers=testing.headers(other_user)` to a request.

        Args:
            user: Who the requests are made for.
        """
        # The module closes its client to core on shutdown; each test
        # client gets a fresh one.
        self.app.core._client = httpx.AsyncClient(
            base_url="http://core.test/api/v1",
            headers={"Authorization": "Bearer module-token"},
            transport=httpx.MockTransport(self._handle),
        )
        return testclient.TestClient(self.app, headers=headers(user))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/api/v1")
        handler = self._routes.get((request.method, path))
        if handler is None:
            return problem(
                http.HTTPStatus.NOT_FOUND,
                "not_found",
                f"The fake core has no answer for {request.method} {path}. "
                "Add one with FakeCore.on.",
            )
        return handler(request)

    def _save_settings(self, request: httpx.Request) -> httpx.Response:
        self.settings = json.loads(request.content)
        return _json(self.settings)


def headers(user: users.UserInfo) -> dict[str, str]:
    """Returns the headers with which core tells a module who is calling."""
    return {
        "X-Bloom-User-Id": user.id,
        "X-Bloom-User-Name": urllib.parse.quote(user.name),
        "X-Bloom-User-Email": urllib.parse.quote(user.email),
        "X-Bloom-User-Role": user.role,
    }


def _json(data: object) -> httpx.Response:
    return httpx.Response(http.HTTPStatus.OK, json=data)


def chat_reply(text: str) -> httpx.Response:
    """Returns a chat completion answering `text`."""
    return _json({"choices": [{"message": {"content": text}}]})


def chat_stream_reply(pieces: Iterable[str]) -> httpx.Response:
    """Returns a streamed chat completion that writes `pieces` in turn."""
    events = [{"choices": [{"delta": {"content": piece}}]} for piece in pieces]
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(
        http.HTTPStatus.OK,
        content=f"{body}data: [DONE]\n\n".encode(),
        headers={"content-type": "text/event-stream"},
    )


def problem(status: int, code: str, detail: str) -> httpx.Response:
    """Returns an error as core sends it: a problem document with a code."""
    return httpx.Response(
        status,
        json={"status": status, "code": code, "detail": detail},
        headers={"content-type": "application/problem+json"},
    )
