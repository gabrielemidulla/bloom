"""Tests of `bloom_sdk.testing`, the fake core module tests use."""

import http
import pathlib

import pydantic
import pytest

import bloom_sdk
from bloom_sdk import testing


class _Settings(pydantic.BaseModel):
    tone: str = "warm"


@pytest.fixture
def app(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> bloom_sdk.Module[_Settings]:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "0001_notes.sql").write_text(
        "CREATE TABLE notes (user_id TEXT, text TEXT);"
    )
    module = bloom_sdk.Module(settings=_Settings)

    @module.post("/notes")
    async def add_note(user: bloom_sdk.User) -> dict[str, str]:
        settings = await module.settings()
        text = await module.models.chat("writer", settings.tone)
        await module.db.execute(
            "INSERT INTO notes VALUES (?, ?)", (user.id, text)
        )
        return {"text": text, "user": user.name}

    @module.get("/stream")
    async def stream() -> list[str]:
        return [piece async for piece in module.models.chat_stream("w", "")]

    @module.get("/painter")
    async def painter() -> dict[str, object] | None:
        return await module.models.image("painter")

    return module


def test_fake_core_answers_model_calls_and_settings(
    app: bloom_sdk.Module[_Settings], tmp_path: pathlib.Path
) -> None:
    core = testing.FakeCore(app, tmp_path / "data")
    core.settings = {"tone": "dry"}
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: testing.chat_reply(request.content.decode()),
    )

    with core.client() as client:
        note = client.post("/notes").json()
        other = client.post(
            "/notes",
            headers=testing.headers(
                bloom_sdk.UserInfo("u-2", "Grace", "g@example.com", "admin")
            ),
        ).json()

    assert '"content":"dry"' in note["text"]
    assert note["user"] == testing.USER.name
    assert other["user"] == "Grace"
    assert (tmp_path / "data" / "module.sqlite3").is_file()
    assert [request.url.path for request in core.requests] == [
        "/api/v1/module/settings",
        "/api/v1/inference/v1/chat/completions",
    ] * 2


def test_fake_core_tells_what_an_image_slot_can_do(
    app: bloom_sdk.Module[_Settings], tmp_path: pathlib.Path
) -> None:
    core = testing.FakeCore(app, tmp_path / "data")
    painter = {
        "size": 512,
        "steps": 4,
        "model": "sdxs-512",
        "model_name": "SDXS",
        "variant": "sdxs-512",
    }

    with core.client() as client:
        before = client.get("/painter").json()
        core.images["painter"] = painter
        after = client.get("/painter").json()

    assert (before, after) == (None, {**painter, "provider": None})


def test_fake_core_streams_and_reports_missing_routes(
    app: bloom_sdk.Module[_Settings], tmp_path: pathlib.Path
) -> None:
    core = testing.FakeCore(app, tmp_path)
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: testing.chat_stream_reply(["Hel", "lo"]),
    )

    with core.client() as client:
        pieces = client.get("/stream").json()
    with core.client() as client:
        core.on(
            "POST",
            "/inference/v1/chat/completions",
            lambda request: testing.problem(
                http.HTTPStatus.CONFLICT, "model_not_downloaded", "x"
            ),
        )
        failed = client.get("/stream")

    assert pieces == ["Hel", "lo"]
    assert failed.status_code == http.HTTPStatus.BAD_GATEWAY
    assert failed.json()["code"] == "model_not_downloaded"
