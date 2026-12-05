"""Tests of the agent loop, against a fake core and a scripted model."""

from collections.abc import Callable
import json
import pathlib

import httpx
import pytest

import bloom_sdk
from bloom_sdk import agent as agent_lib
from bloom_sdk import testing

_CHAT = "/inference/v1/chat/completions"
_QUESTION = [{"role": "user", "content": "Which modules are installed?"}]

Reply = Callable[[dict], httpx.Response]


@pytest.fixture
def app() -> bloom_sdk.Module:
    return bloom_sdk.Module()


@pytest.fixture
def core(app: bloom_sdk.Module, tmp_path: pathlib.Path) -> testing.FakeCore:
    core = testing.FakeCore(app, tmp_path)
    core.tool(
        "core.list_modules",
        [{"id": "chat"}],
        title="List modules",
        description="Lists the installed modules.",
    )
    return core


def _script(core: testing.FakeCore, *replies: Reply) -> list[dict]:
    """Makes the model answer each request with the next reply."""
    bodies: list[dict] = []

    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        return replies[min(len(bodies), len(replies)) - 1](body)

    core.on("POST", _CHAT, model)
    return bodies


def _says(text: str) -> Reply:
    return lambda body: testing.chat_stream_reply([text])


def _calls(name: str, args: dict) -> Reply:
    return lambda body: testing.chat_stream_tool_call(name, args)


async def _run(
    app: bloom_sdk.Module, core: testing.FakeCore, **options: object
) -> list[dict]:
    agent = agent_lib.Agent("assistant", "Be brief.", app=app, **options)
    with core.client():
        return [
            event.model_dump(mode="json")
            async for event in agent.run(_QUESTION, testing.USER)
        ]


async def test_a_read_tool_runs_and_its_result_reaches_the_model(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    bodies = _script(core, _calls("core.list_modules", {}), _says("Only chat."))

    events = await _run(app, core)

    assert [event["type"] for event in events] == [
        "tool_call",
        "tool_result",
        "delta",
        "done",
    ]
    assert events[0]["name"] == "core.list_modules"
    assert events[0]["title"] == "List modules"
    assert events[0]["risk"] == "read"
    assert events[1] == {
        "type": "tool_result",
        "id": events[0]["id"],
        "status": "ok",
        "summary": '[{"id": "chat"}]',
        "preview": None,
    }
    assert events[-1]["message"] == "Only chat."
    first, second = bodies
    assert first["messages"][0] == {"role": "system", "content": "Be brief."}
    offered = [tool["function"]["name"] for tool in first["tools"]]
    assert offered == ["core_list_modules", "find_tools"]
    assert first["parallel_tool_calls"] is False
    assert second["messages"][-1]["role"] == "tool"
    assert second["messages"][-1]["content"] == '[{"id": "chat"}]'
    run_ids = {call["run_id"] for call in core.tool_calls}
    assert len(run_ids) == 1


async def test_a_long_list_is_summed_up_by_its_entries_names(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    modules = [
        {"id": name.lower(), "name": name, "description": "x" * 80}
        for name in ("Assistant", "Hello", "Voice", "Images", "Notes")
    ]
    core.tool("core.list_modules", modules, title="List modules")
    bodies = _script(core, _calls("core.list_modules", {}), _says("Five."))

    events = await _run(app, core)

    assert json.loads(events[1]["summary"]) == [
        {"name": "Assistant"},
        {"name": "Hello"},
        {"name": "Voice"},
        {"name": "Images"},
        {"name": "Notes"},
    ]
    assert json.loads(bodies[1]["messages"][-1]["content"]) == modules


@pytest.mark.parametrize(
    ("preview", "shown"),
    [
        (
            {"image": "data:image/webp;base64,UklGRg==", "href": "/m/a/g/1"},
            {"image": "data:image/webp;base64,UklGRg==", "href": "/m/a/g/1"},
        ),
        ({"image": "https://elsewhere.test/a.png"}, None),
        ({"href": "javascript:alert(1)"}, None),
        ({"href": "//elsewhere.test/"}, None),
    ],
)
async def test_a_preview_reaches_people_but_never_the_model(
    app: bloom_sdk.Module,
    core: testing.FakeCore,
    preview: dict,
    shown: dict | None,
) -> None:
    core.tool(
        "pictures.draw",
        {"id": "1", "preview": preview},
        description="Draws a picture.",
    )
    bodies = _script(core, _calls("pictures.draw", {}), _says("Done."))

    events = await _run(app, core, tools=["pictures.draw"])

    assert events[1]["preview"] == shown
    assert events[1]["summary"] == '{"id": "1"}'
    assert bodies[1]["messages"][-1]["content"] == '{"id": "1"}'


async def test_a_call_waits_for_approval(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    core.tool(
        "core.disable_module",
        {"status": "disabled"},
        risk="write",
        description="Disables a module.",
        approval="approved",
    )
    _script(core, _calls("core.disable_module", {}), _says("Done."))

    events = await _run(app, core, tools=["core.disable_module"])

    assert [event["type"] for event in events] == [
        "tool_call",
        "approval_required",
        "tool_result",
        "delta",
        "done",
    ]
    assert events[1]["id"] == events[0]["id"]
    assert events[2]["status"] == "ok"


@pytest.mark.parametrize("ending", ["denied", "expired"])
async def test_a_denied_or_expired_approval_is_told_to_the_model(
    app: bloom_sdk.Module, core: testing.FakeCore, ending: str
) -> None:
    core.tool(
        "core.disable_module",
        None,
        risk="write",
        approval=ending,  # type: ignore[arg-type]
    )
    bodies = _script(core, _calls("core.disable_module", {}), _says("OK."))

    events = await _run(app, core, tools=["core.disable_module"])

    assert events[2]["status"] == ending
    assert bodies[1]["messages"][-1]["content"].startswith(
        {"denied": "The user did not allow", "expired": "Nobody approved"}[
            ending
        ]
    )


async def test_a_refused_call_is_reported_and_the_run_goes_on(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    core.tool("core.list_users", [], refuse="permission_denied")
    _script(core, _calls("core.list_users", {}), _says("I cannot."))

    events = await _run(app, core, tools=["core.list_users"])

    assert [event["type"] for event in events][:2] == [
        "tool_call",
        "tool_result",
    ]
    assert events[1]["status"] == "denied"
    assert events[-1] == {"type": "done", "message": "I cannot."}


async def test_invalid_arguments_get_one_repair_turn(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    core.tool(
        "core.get_module",
        {"id": "chat"},
        input_schema={"type": "object", "required": ["module_id"]},
    )
    bodies = _script(
        core,
        _calls("core.get_module", {}),
        _calls("core.get_module", {"module_id": "chat"}),
        _says("It is chat."),
    )

    events = await _run(app, core, tools=["core.get_module"])

    assert [event["type"] for event in events] == [
        "tool_call",
        "tool_result",
        "delta",
        "done",
    ]
    repair = bodies[1]["messages"][-1]["content"]
    assert repair.startswith("Error:")
    assert "module_id" in repair


async def test_a_second_invalid_call_ends_the_run(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    core.tool(
        "core.get_module",
        None,
        input_schema={"type": "object", "required": ["module_id"]},
    )
    _script(core, _calls("core.get_module", {}))

    events = await _run(app, core, tools=["core.get_module"])

    assert events == [
        {
            "type": "error",
            "code": "invalid_tool_arguments",
            "detail": events[0]["detail"],
        }
    ]


async def test_the_step_cap_makes_the_model_answer_without_tools(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    bodies = _script(
        core,
        _calls("core.list_modules", {}),
        _calls("core.list_modules", {}),
        _says("Enough."),
    )

    steps = 2
    events = await _run(app, core, max_steps=steps)

    assert [event["type"] for event in events].count("tool_call") == steps
    assert events[-1] == {"type": "done", "message": "Enough."}
    assert "tools" in bodies[1]
    assert "tools" not in bodies[2]


async def test_find_tools_offers_more_tools_next_turn(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    core.tool(
        "core.models_get_storage",
        {"free": 1},
        title="Storage",
        description="Disk space of the model store.",
    )
    bodies = _script(
        core,
        _calls("find_tools", {"query": "disk space"}),
        _says("Plenty."),
    )

    await _run(app, core)

    offered = [tool["function"]["name"] for tool in bodies[1]["tools"]]
    assert "core_models_get_storage" in offered
    assert "core_models_get_storage" in bodies[1]["messages"][-1]["content"]


async def test_a_model_without_tools_answers_as_plain_chat(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    def model(body: dict) -> httpx.Response:
        if "tools" in body:
            return testing.problem(
                400, "tools_unsupported", "Tiny cannot call tools."
            )
        return testing.chat_stream_reply(["Hello."])

    bodies = _script(core, model)

    events = await _run(app, core)

    assert events[0]["type"] == "error"
    assert events[0]["code"] == "tools_unavailable"
    assert events[1:] == [
        {"type": "delta", "text": "Hello."},
        {"type": "done", "message": "Hello."},
    ]
    assert "tools" not in bodies[-1]


async def test_without_any_tool_the_agent_is_plain_chat(
    app: bloom_sdk.Module, tmp_path: pathlib.Path
) -> None:
    core = testing.FakeCore(app, tmp_path)
    bodies = _script(core, _says("Hi."))

    events = await _run(app, core)

    assert events == [
        {"type": "delta", "text": "Hi."},
        {"type": "done", "message": "Hi."},
    ]
    assert "tools" not in bodies[0]


async def test_a_model_error_ends_the_run(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    _script(
        core,
        lambda body: testing.problem(
            409, "model_not_downloaded", "Not downloaded yet."
        ),
    )

    events = await _run(app, core)

    assert events == [
        {
            "type": "error",
            "code": "model_not_downloaded",
            "detail": "Not downloaded yet.",
        }
    ]


async def test_reasoning_reaches_people_before_the_answer(
    app: bloom_sdk.Module, core: testing.FakeCore
) -> None:
    _script(
        core,
        lambda body: testing.chat_stream_reply(["Two."], reasoning=["1+1"]),
    )

    events = await _run(app, core)

    assert [event["type"] for event in events] == [
        "reasoning",
        "delta",
        "done",
    ]
    assert events[0]["text"] == "1+1"
