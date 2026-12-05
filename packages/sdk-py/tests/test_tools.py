"""Tests of tools: offering them with `@app.tool`, calling them via core."""

import http
import pathlib

import pydantic
import pytest

import bloom_sdk
from bloom_sdk import testing
from tests import conftest

_COUNT = 3


class Note(pydantic.BaseModel):
    """A note to save."""

    title: str
    body: str = ""


def _module(tmp_path: pathlib.Path) -> tuple[bloom_sdk.Module, list]:
    app = bloom_sdk.Module()
    seen: list = []

    @app.tool(risk="read")
    async def count_notes(user: bloom_sdk.User, tag: str = "") -> int:
        """Counts the user's notes, optionally with a tag."""
        seen.append((user.id, tag))
        return _COUNT

    @app.tool(risk="write", name="save_note")
    async def save(note: Note, user: bloom_sdk.User) -> dict[str, str]:
        """Saves a note."""
        seen.append((user.id, note.title))
        return {"saved": note.title}

    testing.FakeCore(app, tmp_path)
    return app, seen


def test_tools_are_listed_with_their_schemas(tmp_path: pathlib.Path) -> None:
    app, _ = _module(tmp_path)
    core = testing.FakeCore(app, tmp_path)

    with core.client() as client:
        listed = {t["name"]: t for t in client.get("/_bloom/tools").json()}

    assert set(listed) == {"count_notes", "save_note"}
    count = listed["count_notes"]
    assert count["risk"] == "read"
    assert count["description"] == (
        "Counts the user's notes, optionally with a tag."
    )
    assert count["input_schema"]["properties"] == {
        "tag": {"default": "", "title": "Tag", "type": "string"}
    }
    assert listed["save_note"]["input_schema"]["required"] == ["title"]


def test_tools_run_for_the_user_core_names(tmp_path: pathlib.Path) -> None:
    app, seen = _module(tmp_path)
    core = testing.FakeCore(app, tmp_path)

    with core.client() as client:
        counted = client.post("/_bloom/tools/count_notes", json={"tag": "x"})
        saved = client.post("/_bloom/tools/save_note", json={"title": "Hi"})
        invalid = client.post("/_bloom/tools/save_note", json={"body": "?"})
        unknown = client.post("/_bloom/tools/nope", json={})

    assert counted.json() == _COUNT
    assert saved.json() == {"saved": "Hi"}
    assert seen == [(testing.USER.id, "x"), (testing.USER.id, "Hi")]
    assert invalid.status_code == http.HTTPStatus.UNPROCESSABLE_ENTITY
    assert invalid.json()["code"] == "invalid_arguments"
    assert unknown.json()["code"] == "tool_not_found"


def test_a_tool_must_be_an_async_function_with_a_plain_name() -> None:
    app = bloom_sdk.Module()

    def sync_tool() -> None:
        """Not async."""

    async def tool() -> None:
        """Fine, but badly named."""

    with pytest.raises(TypeError, match="async"):
        app.tool(risk="read")(sync_tool)
    with pytest.raises(TypeError, match="lowercase"):
        app.tool(risk="read", name="Bad-Name")(tool)
    with pytest.raises(TypeError, match="risk"):
        app.tool(risk="harmless")(tool)  # type: ignore[arg-type]


async def test_tools_client_sends_the_delegation(
    core: conftest.FakeCore, module: bloom_sdk.Module[conftest.Settings]
) -> None:
    core.on(
        "GET",
        "/tools",
        lambda request: testing._json(
            [
                {
                    "name": "core.list_modules",
                    "title": "List modules",
                    "description": "Lists the modules.",
                    "input_schema": {"type": "object"},
                    "permission": "modules:read",
                    "risk": "read",
                    "source": "core",
                }
            ]
        ),
    )
    user = bloom_sdk.UserInfo("u-1", "Bob", "b@x", "member", "token-1")

    found = await module.tools.search(user, "modules")

    request = core.requests[-1]
    assert request.headers["x-bloom-delegation"] == "token-1"
    assert request.url.params["q"] == "modules"
    assert found.as_openai() == [
        {
            "type": "function",
            "function": {
                "name": "core_list_modules",
                "description": "Lists the modules.",
                "parameters": {"type": "object"},
            },
        }
    ]


async def test_tools_client_needs_a_delegation(
    module: bloom_sdk.Module[conftest.Settings],
) -> None:
    user = bloom_sdk.UserInfo("u-1", "Bob", "b@x", "member")

    with pytest.raises(bloom_sdk.BloomError) as raised:
        await module.tools.call(user, "core.list_modules", {})

    assert raised.value.code == "delegation_missing"


async def test_waiting_for_approval_asks_core_until_it_ends(
    tmp_path: pathlib.Path,
) -> None:
    app = bloom_sdk.Module()
    core = testing.FakeCore(app, tmp_path)
    core.tool("core.enable_module", {"ok": True}, approval="approved")
    with core.client():
        call = await app.tools.call(
            testing.USER, "core.enable_module", {}, run_id="r1"
        )
        ended = await app.tools.wait(testing.USER, call)

    assert call.status == "awaiting_approval"
    assert ended.status == "ok"
    assert ended.result == {"ok": True}
    assert core.tool_calls == [
        {"name": "core.enable_module", "args": {}, "run_id": "r1"}
    ]
