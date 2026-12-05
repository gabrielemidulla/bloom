"""Tests of the Assistant module's API (module id `chat`)."""

import asyncio
from collections.abc import AsyncIterator
from concurrent import futures
import datetime
import http
import json
import time
from unittest import mock

import bloom_sdk
from bloom_sdk import testing
from fastapi import testclient
import httpx

import main

_CHAT = "/inference/v1/chat/completions"
_OTHER = testing.headers(
    bloom_sdk.UserInfo("u-2", "Grace Hopper", "grace@example.com", "member")
)


def _events(response: httpx.Response) -> list[dict]:
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def _model(request: httpx.Request) -> httpx.Response:
    """Answers in two pieces when streaming, and titles otherwise."""
    if json.loads(request.content).get("stream"):
        return testing.chat_stream_reply(["Use `sorted`", "."])
    return testing.chat_reply('"Sorting in Python."\n')


def _start(client: testclient.TestClient) -> str:
    response = client.post("/conversations")
    assert response.status_code == http.HTTPStatus.CREATED
    return response.json()["id"]


def _ask(client: testclient.TestClient, conversation: str) -> None:
    response = client.post(
        f"/conversations/{conversation}/messages", json={"content": "Hi"}
    )
    assert response.status_code == http.HTTPStatus.OK, response.text


def test_conversations_can_be_created_renamed_and_deleted(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        first = _start(client)
        second = _start(client)
        _ask(client, first)
        _ask(client, second)
        renamed = client.patch(
            f"/conversations/{first}", json={"title": "  Plans  "}
        )
        listed = client.get("/conversations").json()
        deleted = client.delete(f"/conversations/{second}")
        after = client.get("/conversations").json()

    assert renamed.json()["title"] == "Plans"
    assert {c["id"] for c in listed} == {first, second}
    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert [c["id"] for c in after] == [first]


def test_users_only_see_their_own_conversations(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        mine = _start(client)
        _ask(client, mine)
        core.requests.clear()
        calls = [
            client.get(f"/conversations/{mine}/messages", headers=_OTHER),
            client.patch(
                f"/conversations/{mine}", json={"title": "x"}, headers=_OTHER
            ),
            client.post(
                f"/conversations/{mine}/messages",
                json={"content": "Hi"},
                headers=_OTHER,
            ),
            client.post(f"/conversations/{mine}/stop", headers=_OTHER),
            client.delete(f"/conversations/{mine}", headers=_OTHER),
        ]
        theirs = client.get("/conversations", headers=_OTHER).json()
        still_mine = client.get("/conversations").json()

    for response in calls:
        assert response.status_code == http.HTTPStatus.NOT_FOUND
        assert response.json()["code"] == "conversation_not_found"
    assert theirs == []
    assert [c["id"] for c in still_mine] == [mine]
    assert not [r for r in core.requests if r.url.path.endswith(_CHAT)]


def test_reply_streams_is_saved_and_names_the_conversation(
    core: testing.FakeCore,
) -> None:
    core.settings = {"system_prompt": "Be brief."}
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        response = client.post(
            f"/conversations/{conversation}/messages",
            json={"content": "How do I sort a list?"},
        )
        messages = client.get(f"/conversations/{conversation}/messages")
        listed = client.get("/conversations").json()

    events = _events(response)
    assert response.headers["content-type"].startswith("text/event-stream")
    assert [event["type"] for event in events] == [
        "delta",
        "delta",
        "done",
        "title",
    ]
    assert events[0]["text"] == "Use `sorted`"
    assert events[2]["message"]["content"] == "Use `sorted`."
    assert events[3]["title"] == "Sorting in Python"
    assert listed[0]["title"] == "Sorting in Python"
    assert [(m["role"], m["content"]) for m in messages.json()] == [
        ("user", "How do I sort a list?"),
        ("assistant", "Use `sorted`."),
    ]
    stream, title = (
        json.loads(r.content)
        for r in core.requests
        if r.url.path.endswith(_CHAT)
    )
    assert stream["model"] == "assistant"
    assert stream["messages"][0] == {"role": "system", "content": "Be brief."}
    assert stream["thinking"] is False
    assert title["thinking"] is False


def test_later_messages_carry_the_conversation(
    core: testing.FakeCore,
) -> None:
    core.settings = {"thinking": True}
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        for question in ("First?", "Second?"):
            response = client.post(
                f"/conversations/{conversation}/messages",
                json={"content": question},
            )

    last = json.loads(core.requests[-1].content)
    assert [event["type"] for event in _events(response)] == [
        "delta",
        "delta",
        "done",
    ]
    assert [m["content"] for m in last["messages"][1:]] == [
        "First?",
        "Use `sorted`.",
        "Second?",
    ]
    assert last["thinking"] is True


def test_model_error_before_a_word_saves_nothing(
    core: testing.FakeCore,
) -> None:
    core.on(
        "POST",
        _CHAT,
        lambda request: testing.problem(
            http.HTTPStatus.CONFLICT,
            "model_not_downloaded",
            "Qwen3.5 0.8B is not downloaded yet.",
        ),
    )
    with core.client() as client:
        conversation = _start(client)
        response = client.post(
            f"/conversations/{conversation}/messages", json={"content": "Hi"}
        )
        messages = client.get(f"/conversations/{conversation}/messages")
        listed = client.get("/conversations")

    assert _events(response) == [
        {
            "type": "error",
            "code": "model_not_downloaded",
            "detail": "Qwen3.5 0.8B is not downloaded yet.",
        }
    ]
    assert messages.json() == []
    assert listed.json() == []


def test_conversations_left_empty_are_deleted_after_a_day(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        empty = _start(client)
        asked = _start(client)
        _ask(client, asked)
        old = (
            datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=2)
        ).isoformat()
        asyncio.run(
            main.app.db.execute(
                "UPDATE conversations SET created_at = ?", (old,)
            )
        )
        fresh = _start(client)
        gone = client.get(f"/conversations/{empty}/messages")
        kept = client.get(f"/conversations/{asked}/messages")
        new = client.get(f"/conversations/{fresh}/messages")

    assert gone.status_code == http.HTTPStatus.NOT_FOUND
    assert kept.status_code == http.HTTPStatus.OK
    assert new.status_code == http.HTTPStatus.OK


def test_one_reply_at_a_time_and_empty_messages_are_refused(
    core: testing.FakeCore,
) -> None:
    with core.client() as client:
        conversation = _start(client)
        with mock.patch.dict(main._replies, {conversation: mock.Mock()}):
            busy = client.post(
                f"/conversations/{conversation}/messages",
                json={"content": "Hi"},
            )
        empty = client.post(
            f"/conversations/{conversation}/messages", json={"content": " "}
        )

    assert busy.status_code == http.HTTPStatus.CONFLICT
    assert busy.json()["code"] == "already_answering"
    assert empty.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT


def test_stopping_keeps_what_was_written(core: testing.FakeCore) -> None:
    async def endless_story() -> AsyncIterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"Once upon"}}]}\n\n'
        await asyncio.sleep(3600)

    core.on(
        "POST",
        _CHAT,
        lambda request: httpx.Response(
            http.HTTPStatus.OK,
            content=endless_story(),
            headers={"content-type": "text/event-stream"},
        ),
    )
    with core.client() as client, futures.ThreadPoolExecutor() as pool:
        conversation = _start(client)
        sent = pool.submit(
            client.post,
            f"/conversations/{conversation}/messages",
            json={"content": "A story?"},
        )
        while not any(r.url.path.endswith(_CHAT) for r in core.requests):
            time.sleep(0.01)
        time.sleep(0.1)
        stopped = client.post(f"/conversations/{conversation}/stop")
        response = sent.result(timeout=5)
        messages = client.get(f"/conversations/{conversation}/messages")

    assert stopped.status_code == http.HTTPStatus.NO_CONTENT
    assert [event["type"] for event in _events(response)] == [
        "delta",
        "done",
        "title",
    ]
    assert messages.json()[1]["content"] == "Once upon"
    assert messages.json()[1]["stopped"]
    assert not main._replies


def test_empty_answer_saves_nothing_and_says_so(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, lambda request: testing.chat_stream_reply([" "]))
    with core.client() as client:
        conversation = _start(client)
        response = client.post(
            f"/conversations/{conversation}/messages", json={"content": "Hi"}
        )
        messages = client.get(f"/conversations/{conversation}/messages")

    assert _events(response)[-1] == {
        "type": "error",
        "code": "empty_answer",
        "detail": "The model returned an empty answer. Try again.",
    }
    assert messages.json() == []


def _titled(core: testing.FakeCore, title: str) -> str:
    """Asks a question whose title the model answers with `title`."""

    def model(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            return testing.chat_stream_reply(["Use `sorted`", "."])
        return testing.chat_reply(title)

    core.on("POST", _CHAT, model)
    with core.client() as client:
        conversation = _start(client)
        client.post(
            f"/conversations/{conversation}/messages",
            json={"content": "How do I sort a list in Python, quickly?"},
        )
        return client.get("/conversations").json()[0]["title"]


def test_title_is_asked_from_the_question_alone(
    core: testing.FakeCore,
) -> None:
    title = _titled(core, "**Sorting lists in Python with the sorted builtin**")

    request = json.loads(core.requests[-1].content)
    assert title == "Sorting lists in Python with the"
    assert request["thinking"] is False
    assert request["messages"][1] == {
        "role": "user",
        "content": "How do I sort a list in Python, quickly?",
    }


def test_title_that_repeats_the_answer_falls_back_to_the_question(
    core: testing.FakeCore,
) -> None:
    title = _titled(core, "Use `sorted`.")

    assert title == "How do I sort a list in Python, quickly?"


def test_title_that_repeats_the_instructions_falls_back_to_the_question(
    core: testing.FakeCore,
) -> None:
    title = _titled(core, "In two to six words.")

    assert title == "How do I sort a list in Python, quickly?"


def _agent_model(request: httpx.Request) -> httpx.Response:
    """Calls a tool first, then answers with what it returned."""
    body = json.loads(request.content)
    if not body.get("stream"):
        return testing.chat_reply("Installed modules")
    if body["messages"][-1]["role"] == "tool":
        return testing.chat_stream_reply(["Only Chat is installed."])
    name = body["tools"][0]["function"]["name"]
    assert name == "core_list_modules"
    return testing.chat_stream_tool_call("core.list_modules", {})


def test_the_assistant_calls_tools_and_keeps_them_with_the_reply(
    core: testing.FakeCore,
) -> None:
    core.tool(
        "core.list_modules",
        [{"id": "chat"}],
        title="List modules",
        description="Lists the installed modules.",
    )
    core.on("POST", _CHAT, _agent_model)
    with core.client() as client:
        conversation = _start(client)
        response = client.post(
            f"/conversations/{conversation}/messages",
            json={"content": "Which modules are installed?"},
        )
        messages = client.get(f"/conversations/{conversation}/messages")

    events = _events(response)
    assert [event["type"] for event in events] == [
        "tool_call",
        "tool_result",
        "delta",
        "done",
        "title",
    ]
    assert events[0]["name"] == "core.list_modules"
    assert events[1]["status"] == "ok"
    step = {
        "id": events[0]["id"],
        "name": "core.list_modules",
        "title": "List modules",
        "args": {},
        "risk": "read",
        "status": "ok",
        "summary": '[{"id": "chat"}]',
    }
    assert events[3]["message"]["tools"] == [step]
    question, answer = messages.json()
    assert question["tools"] == []
    assert answer["content"] == "Only Chat is installed."
    assert answer["tools"] == [step]
    assert core.tool_calls[0]["name"] == "core.list_modules"


def test_a_call_waiting_for_approval_is_streamed(
    core: testing.FakeCore,
) -> None:
    core.tool(
        "core.list_modules",
        None,
        risk="write",
        approval="denied",
    )
    core.on("POST", _CHAT, _agent_model)
    with core.client() as client:
        conversation = _start(client)
        response = client.post(
            f"/conversations/{conversation}/messages",
            json={"content": "Disable it."},
        )
        messages = client.get(f"/conversations/{conversation}/messages")

    events = _events(response)
    assert [event["type"] for event in events][:3] == [
        "tool_call",
        "approval_required",
        "tool_result",
    ]
    assert events[2]["status"] == "denied"
    assert messages.json()[1]["tools"][0]["status"] == "denied"


def test_without_tools_the_assistant_says_so_and_answers(
    core: testing.FakeCore,
) -> None:
    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "tools" in body:
            return testing.problem(
                http.HTTPStatus.BAD_REQUEST,
                "tools_unsupported",
                "This model cannot call tools.",
            )
        if body.get("stream"):
            return testing.chat_stream_reply(["Hello."])
        return testing.chat_reply("Greeting")

    core.tool("core.list_modules", [])
    core.on("POST", _CHAT, model)
    with core.client() as client:
        conversation = _start(client)
        response = client.post(
            f"/conversations/{conversation}/messages", json={"content": "Hi"}
        )

    events = _events(response)
    assert events[0]["type"] == "error"
    assert events[0]["code"] == "tools_unavailable"
    assert [event["type"] for event in events[1:]] == [
        "delta",
        "done",
        "title",
    ]
    assert events[2]["message"]["content"] == "Hello."
