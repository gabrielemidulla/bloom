"""Shared fixtures: a module app whose calls to core are answered by a fake."""

from collections.abc import Callable, Iterator
import json
import pathlib

from fastapi import testclient
import httpx
import pydantic
import pytest

import bloom_sdk

Handler = Callable[[httpx.Request], httpx.Response]


class Settings(pydantic.BaseModel):
    """Settings of the test module."""

    greeting: str = "Hello"
    count: int = pydantic.Field(1, ge=0)


class FakeCore:
    """Answers a module's calls to core and remembers them."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.routes: dict[tuple[str, str], Handler] = {}

    def on(self, method: str, path: str, handler: Handler) -> None:
        """Answers `method path` (under /api/v1) with a handler."""
        self.routes[(method, f"/api/v1{path}")] = handler

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Serves a request from the routes."""
        self.requests.append(request)
        handler = self.routes.get((request.method, request.url.path))
        if handler is None:
            return httpx.Response(404, json={"detail": "No route."})
        return handler(request)


def json_body(request: httpx.Request) -> dict:
    """Returns the JSON body of a request."""
    return json.loads(request.content)


@pytest.fixture
def core(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> FakeCore:
    """Makes modules created in the test run under a fake core."""
    monkeypatch.setenv("BLOOM_CORE_URL", "http://core")
    monkeypatch.setenv("BLOOM_MODULE_TOKEN", "module-token")
    monkeypatch.setenv("BLOOM_MODULE_ID", "test")
    monkeypatch.setenv("BLOOM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    return FakeCore()


@pytest.fixture
def module(core: FakeCore) -> bloom_sdk.Module[Settings]:
    """Returns a module app whose calls reach the fake core."""
    app = bloom_sdk.Module(settings=Settings)
    app.core._client = httpx.AsyncClient(
        base_url="http://core/api/v1",
        headers={"Authorization": "Bearer module-token"},
        transport=httpx.MockTransport(core.handle),
    )
    return app


@pytest.fixture
def client(
    module: bloom_sdk.Module[Settings],
) -> Iterator[testclient.TestClient]:
    """Yields a client of the module, as core would call it."""
    with testclient.TestClient(module) as test_client:
        yield test_client


USER_HEADERS = {
    "X-Bloom-User-Id": "u-1",
    "X-Bloom-User-Name": "Bob%20M%C3%BCller",
    "X-Bloom-User-Email": "bob%40example.com",
    "X-Bloom-User-Role": "member",
}
