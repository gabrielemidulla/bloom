"""Tests of `bloom_sdk.Module`, the user dependency and settings."""

import asyncio
import http
import pathlib

from fastapi import testclient
import httpx
import pydantic
import pytest

import bloom_sdk
from bloom_sdk import app as app_lib
from tests import conftest


def test_health_and_settings_schema(client: testclient.TestClient) -> None:
    health = client.get("/_bloom/health")
    schema = client.get("/_bloom/settings-schema").json()

    assert health.json() == {"status": "ok"}
    assert schema["properties"]["count"]["minimum"] == 0
    assert "/_bloom/health" not in client.get("/openapi.json").text


def test_module_without_settings_has_empty_schema(
    core: conftest.FakeCore,
) -> None:
    with testclient.TestClient(bloom_sdk.Module()) as client:
        schema = client.get("/_bloom/settings-schema").json()

    assert schema == {"type": "object", "properties": {}}


def test_advanced_settings_are_marked_in_the_schema(
    core: conftest.FakeCore,
) -> None:
    class Settings(pydantic.BaseModel):
        greeting: str = "Hello"
        top_k: int = pydantic.Field(
            40, json_schema_extra={"x-bloom-advanced": True}
        )

    with testclient.TestClient(bloom_sdk.Module(settings=Settings)) as client:
        schema = client.get("/_bloom/settings-schema").json()

    assert "x-bloom-advanced" not in schema["properties"]["greeting"]
    assert schema["properties"]["top_k"]["x-bloom-advanced"] is True


def test_advanced_settings_need_a_default() -> None:
    class Settings(pydantic.BaseModel):
        top_k: int = pydantic.Field(
            json_schema_extra={"x-bloom-advanced": True}
        )

    with pytest.raises(TypeError, match="needs a default"):
        bloom_sdk.Module(settings=Settings)


def test_advanced_mark_is_a_boolean() -> None:
    class Settings(pydantic.BaseModel):
        top_k: int = pydantic.Field(
            40, json_schema_extra={"x-bloom-advanced": "yes"}
        )

    with pytest.raises(TypeError, match="True or False"):
        bloom_sdk.Module(settings=Settings)


def test_operation_ids_are_function_names(
    module: bloom_sdk.Module[conftest.Settings],
) -> None:
    @module.get("/notes")
    def list_notes() -> list[str]:
        return []

    operation = module.openapi()["paths"]["/notes"]["get"]

    assert operation["operationId"] == "list_notes"


def test_user_comes_from_core_headers(
    module: bloom_sdk.Module[conftest.Settings],
    client: testclient.TestClient,
) -> None:
    @module.get("/me")
    def me(user: bloom_sdk.User) -> dict[str, object]:
        return {**user.__dict__, "is_admin": user.is_admin}

    seen = client.get("/me", headers=conftest.USER_HEADERS).json()
    anonymous = client.get("/me")

    assert seen == {
        "id": "u-1",
        "name": "Bob Müller",
        "email": "bob@example.com",
        "role": "member",
        "delegation": "",
        "is_admin": False,
    }
    assert anonymous.status_code == http.HTTPStatus.UNAUTHORIZED


async def test_settings_come_from_core(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "GET",
        "/module/settings",
        lambda request: httpx.Response(200, json={"greeting": "Ciao"}),
    )

    settings = await module.settings()

    assert settings == conftest.Settings(greeting="Ciao", count=1)
    assert core.requests[0].headers["authorization"] == "Bearer module-token"


async def test_save_settings_sends_them_to_core(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "PUT",
        "/module/settings",
        lambda request: httpx.Response(200, json=conftest.json_body(request)),
    )

    await module.save_settings(conftest.Settings(count=5))

    assert conftest.json_body(core.requests[0]) == {
        "greeting": "Hello",
        "count": 5,
    }


async def test_settings_are_defaults_without_core(
    monkeypatch: pytest.MonkeyPatch, core: conftest.FakeCore
) -> None:
    monkeypatch.delenv("BLOOM_CORE_URL")
    app = bloom_sdk.Module(settings=conftest.Settings)

    assert await app.settings() == conftest.Settings()
    assert not app.core.connected


def test_failed_core_call_is_a_problem_response(
    module: bloom_sdk.Module[conftest.Settings],
    client: testclient.TestClient,
    core: conftest.FakeCore,
) -> None:
    core.on(
        "GET",
        "/module/settings",
        lambda request: httpx.Response(
            403, json={"detail": "Not allowed.", "code": "nope"}
        ),
    )

    @module.get("/greeting")
    async def greeting() -> str:
        return (await module.settings()).greeting

    response = client.get("/greeting")

    assert response.status_code == http.HTTPStatus.BAD_GATEWAY
    assert response.json()["detail"] == "Not allowed."
    assert response.json()["code"] == "nope"


def test_problem_error_is_a_problem_response(
    module: bloom_sdk.Module[conftest.Settings],
    client: testclient.TestClient,
) -> None:
    @module.get("/notes/{note_id}")
    async def get_note(note_id: str) -> str:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.NOT_FOUND, "note_not_found", f"No note {note_id}."
        )

    response = client.get("/notes/7")

    assert response.status_code == http.HTTPStatus.NOT_FOUND
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {
        "type": "about:blank",
        "title": "Not Found",
        "status": http.HTTPStatus.NOT_FOUND,
        "detail": "No note 7.",
        "code": "note_not_found",
    }


async def test_events_are_published_to_core(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on("POST", "/module/events", lambda request: httpx.Response(204))

    await module.events.publish("note.created", {"id": 1}, user_id="u-1")

    assert conftest.json_body(core.requests[0]) == {
        "name": "note.created",
        "data": {"id": 1},
        "user_id": "u-1",
    }


@pytest.mark.usefixtures("core")
def test_migrations_run_on_startup() -> None:
    migrations = pathlib.Path("migrations")
    migrations.mkdir()
    (migrations / "0001_notes.sql").write_text(
        "CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT);"
    )
    app = bloom_sdk.Module()

    with testclient.TestClient(app):
        pass

    assert (app.data_dir / "module.sqlite3").exists()


async def test_busy_holds_a_call_to_core_while_the_work_lasts(
    module: bloom_sdk.Module[conftest.Settings],
    core: conftest.FakeCore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_lib, "_BUSY_RETRY_SECONDS", 0.01)
    # Core drops each call at once here: the module holds it again.
    core.on("POST", "/module/busy", lambda request: httpx.Response(204))

    async with module.busy():
        await asyncio.sleep(0.1)
    held = len(core.requests)
    await asyncio.sleep(0.05)

    assert held > 1
    assert len(core.requests) == held
    assert {r.url.path for r in core.requests} == {"/api/v1/module/busy"}


async def test_busy_blocks_share_one_call_to_core(
    module: bloom_sdk.Module[conftest.Settings],
    core: conftest.FakeCore,
) -> None:
    async def hold(request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError("never answered")

    core.on("POST", "/module/busy", hold)
    first_done = asyncio.Event()

    async def work(done: asyncio.Event | None) -> None:
        async with module.busy():
            await asyncio.sleep(0.05)
            if done is not None:
                done.set()
            else:
                await first_done.wait()
                await asyncio.sleep(0.05)

    await asyncio.gather(work(first_done), work(None), work(None))
    calls = len(core.requests)
    async with module.busy():
        await asyncio.sleep(0.05)

    assert calls == 1
    # Held again for work after all ended.
    assert len(core.requests) == calls + 1


async def test_busy_does_nothing_without_core(
    monkeypatch: pytest.MonkeyPatch, core: conftest.FakeCore
) -> None:
    monkeypatch.delenv("BLOOM_CORE_URL")
    app = bloom_sdk.Module()

    async with app.busy():
        pass

    assert not core.requests
