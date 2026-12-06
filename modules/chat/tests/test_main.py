"""Tests of the Assistant module's API (module id `chat`)."""

import asyncio
from collections.abc import AsyncIterator, Callable
import dataclasses
import datetime
import http
import json
import pathlib
import shutil
import sqlite3
import threading
import time
from unittest import mock

import bloom_sdk
from bloom_sdk import testing
from fastapi import testclient
import httpx

import eventlog
import main
import thread

_CHAT = "/inference/v1/chat/completions"
_ENDED = ("done", "stopped", "failed")
_WAITING = main._WAITING_PER_USER
_GRACE = bloom_sdk.UserInfo(
    "u-2", "Grace Hopper", "grace@example.com", "member", delegation="d-2"
)
_OTHER = testing.headers(_GRACE)

Entries = list[dict]


def _model(request: httpx.Request) -> httpx.Response:
    """Answers in two pieces when streaming, and titles otherwise."""
    if json.loads(request.content).get("stream"):
        return testing.chat_stream_reply(["Use `sorted`", "."])
    return testing.chat_reply('"Sorting in Python."\n')


class _Gate:
    """Holds a slow model's answer until a test lets it go on."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.opened = threading.Event()

    async def wait(self) -> None:
        self.reached.set()
        deadline = time.monotonic() + 5
        while not self.opened.is_set():
            assert time.monotonic() < deadline, "The model was never let go on."
            await asyncio.sleep(0.01)


def _streamed(
    pieces: list[str],
    gate: _Gate | None = None,
    *,
    reasoning: tuple[str, ...] = (),
    held: int = 1,
) -> httpx.Response:
    """A streamed answer that waits at `gate` after its first `held` pieces.

    Its `reasoning` comes first, and counts as pieces.
    """
    deltas = [{"reasoning_content": piece} for piece in reasoning] + [
        {"content": piece} for piece in pieces
    ]

    async def body() -> AsyncIterator[bytes]:
        for i, delta in enumerate(deltas, 1):
            chunk = {"choices": [{"delta": delta}]}
            yield f"data: {json.dumps(chunk)}\n\n".encode()
            if i == held and gate is not None:
                await gate.wait()
        yield b"data: [DONE]\n\n"

    return httpx.Response(
        http.HTTPStatus.OK,
        content=body(),
        headers={"content-type": "text/event-stream"},
    )


def _held(
    gate: _Gate, pieces: list[str] | None = None, **streamed: object
) -> Callable:
    """A model that waits at `gate` in its first answer, then answers.

    `streamed` is passed on to `_streamed`.
    """
    first = threading.Event()

    def model(request: httpx.Request) -> httpx.Response:
        if not json.loads(request.content).get("stream"):
            return testing.chat_reply("A story")
        if first.is_set():
            return testing.chat_stream_reply(["Later."])
        first.set()
        return _streamed(pieces or ["Once upon", " a time."], gate, **streamed)

    return model


def _start(client: testclient.TestClient, **request: object) -> str:
    response = client.post("/conversations", **request)
    assert response.status_code == http.HTTPStatus.CREATED
    return response.json()["id"]


def _send(
    client: testclient.TestClient,
    conversation: str,
    content: str = "Hi",
    body: dict | None = None,
    **request: object,
) -> httpx.Response:
    response = client.post(
        f"/conversations/{conversation}/messages",
        json={"content": content} | (body or {}),
        **request,
    )
    assert response.status_code == http.HTTPStatus.ACCEPTED, response.text
    return response


def _get(client: testclient.TestClient, conversation: str, **request) -> dict:
    response = client.get(f"/conversations/{conversation}", **request)
    assert response.status_code == http.HTTPStatus.OK, response.text
    return response.json()


def _wait_for(
    client: testclient.TestClient,
    conversation: str,
    states: tuple[str, ...] = _ENDED,
    **request: object,
) -> dict:
    """Waits until a conversation's run is in one of `states`."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        fetched = _get(client, conversation, **request)
        if fetched["state"] in states and (
            fetched["state"] not in _ENDED or conversation not in main._runs
        ):
            return fetched
        time.sleep(0.01)
    raise AssertionError(f"Still {fetched['state']}, not one of {states}.")


def _ask(
    client: testclient.TestClient, conversation: str, content: str = "Hi"
) -> dict:
    """Sends a message and waits for the run it starts to end."""
    _send(client, conversation, content)
    return _wait_for(client, conversation)


def _stream(  # noqa: PLR0913 (a request's every part, by keyword)
    client: testclient.TestClient,
    conversation: str,
    until: Callable[[Entries], bool],
    *,
    after: int | None = None,
    headers: dict[str, str] | None = None,
    during: Callable[[], None] | None = None,
) -> Entries:
    """Reads a conversation's event stream until `until` holds.

    The stream never ends on its own, so it is called as a server would,
    and the client leaves once it has what it waits for.

    Args:
        client: The test client, in its context.
        conversation: The conversation.
        until: Whether the entries read so far are enough.
        after: The `after` query parameter.
        headers: Its headers; the user's if None.
        during: Called, from another thread, once the stream has started.

    Returns:
        The entries read, each with its SSE id as `_id` (None for partial
        pieces).
    """
    query = "" if after is None else f"after={after}"
    sent = {
        key.lower(): value
        for key, value in [*client.headers.items(), *(headers or {}).items()]
    }

    async def read() -> Entries:
        entries: Entries = []
        buffer = ""
        left = asyncio.Event()
        started = asyncio.Event()

        async def receive() -> dict:
            await left.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict) -> None:
            nonlocal buffer
            if message["type"] == "http.response.start":
                assert message["status"] == http.HTTPStatus.OK, message
                started.set()
                return
            buffer += message.get("body", b"").decode()
            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                fields = dict(
                    line.split(": ", 1)
                    for line in block.splitlines()
                    if ": " in line and not line.startswith(":")
                )
                if "data" in fields:
                    entry = json.loads(fields["data"])
                    entries.append(entry | {"_id": fields.get("id")})
            if until(entries):
                left.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": f"/conversations/{conversation}/events",
            "raw_path": f"/conversations/{conversation}/events".encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": [
                (key.encode(), value.encode()) for key, value in sent.items()
            ],
            "client": ("test", 1),
            "server": ("test", 80),
        }
        served = asyncio.create_task(main.app(scope, receive, send))
        if during is not None:
            await started.wait()
            await asyncio.to_thread(during)
        await asyncio.wait_for(served, 5)
        return entries

    return client.portal.call(read)


def _ended(entries: Entries) -> bool:
    return any(
        not e["partial"]
        and e["event"]["type"] == "state"
        and e["event"]["state"] in _ENDED
        for e in entries
    )


def _replay(
    client: testclient.TestClient, conversation: str, **request: object
) -> Entries:
    """The whole log of a conversation as it is now."""
    last = _get(client, conversation, **request)["last_seq"]
    return _stream(
        client,
        conversation,
        lambda entries: any(e["seq"] >= last for e in entries),
        **request,
    )


def _types(entries: Entries) -> list[str]:
    return [e["event"]["type"] for e in entries if not e["partial"]]


def _of(entries: Entries, kind: str) -> list[dict]:
    return [
        e["event"]
        for e in entries
        if not e["partial"] and e["event"]["type"] == kind
    ]


def _text(entries: Entries, kind: str = "delta") -> str:
    """An answer's text (or reasoning) as a client shows it.

    Saved text, then the pieces written after it.
    """
    saved: dict[int, str] = {}
    pieces: dict[int, str] = {}
    for e in entries:
        if e["event"]["type"] != kind:
            continue
        if e["partial"]:
            pieces[e["seq"]] = pieces.get(e["seq"], "") + e["event"]["text"]
        else:
            saved[e["seq"]] = e["event"]["text"]
            pieces.pop(e["seq"], None)
    shown = saved | pieces
    return "".join(shown[seq] for seq in sorted(shown))


def _chats(core: testing.FakeCore) -> list[dict]:
    """The bodies of the module's streamed requests to the model, in order."""
    return [
        body
        for r in core.requests
        if r.url.path.endswith(_CHAT)
        and (body := json.loads(r.content)).get("stream")
    ]


def _listed(client: testclient.TestClient, **request: object) -> list[dict]:
    """The conversations the dashboard lists for the user."""
    response = client.get("/_bloom/items", **request)
    assert response.status_code == http.HTTPStatus.OK, response.text
    return response.json()["items"]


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
            f"/_bloom/items/{first}", json={"title": "  Plans  "}
        )
        listed = _listed(client)
        deleted = client.delete(f"/_bloom/items/{second}")
        after = _listed(client)
        gone = client.get(f"/conversations/{second}")

    assert renamed.status_code == http.HTTPStatus.NO_CONTENT
    assert {c["id"] for c in listed} == {first, second}
    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert gone.status_code == http.HTTPStatus.NOT_FOUND
    assert [(c["id"], c["title"], c["path"]) for c in after] == [
        (first, "Plans", f"/c/{first}")
    ]


def test_a_reply_is_logged_and_names_the_conversation(
    core: testing.FakeCore,
) -> None:
    core.settings = {"system_prompt": "Be brief."}
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        sent = _send(client, conversation, "How do I sort a list?")
        ended = _wait_for(client, conversation)
        entries = _stream(client, conversation, lambda e: bool(_of(e, "title")))
        listed = _listed(client)

    assert sent.json() == {
        "message_id": sent.json()["message_id"],
        "seq": 1,
        "queued": False,
    }
    assert _types(entries) == [
        "message",
        "state",
        "delta",
        "done",
        "state",
        "title",
    ]
    assert [e["seq"] for e in entries] == [1, 2, 3, 4, 5, 6]
    assert [e["_id"] for e in entries] == ["1", "2", "3", "4", "5", "6"]
    assert _of(entries, "message")[0]["text"] == "How do I sort a list?"
    assert [s["state"] for s in _of(entries, "state")] == ["working", "done"]
    assert _text(entries) == "Use `sorted`."
    assert _of(entries, "done")[0]["message"] == "Use `sorted`."
    assert _of(entries, "title")[0]["title"] == "Sorting in Python"
    assert listed[0]["title"] == "Sorting in Python"
    assert (ended["state"], ended["read_seq"]) == ("done", 0)
    stream, title = (
        json.loads(r.content)
        for r in core.requests
        if r.url.path.endswith(_CHAT)
    )
    assert stream["model"] == "assistant"
    assert stream["messages"][0] == {"role": "system", "content": "Be brief."}
    assert stream["thinking"] is False
    assert title["thinking"] is False


def test_a_model_that_loads_again_says_why_in_the_log(
    core: testing.FakeCore,
) -> None:
    loading = {
        "model": "Qwen4",
        "notes": [
            {
                "code": "reloaded",
                "message": "Loading again, because FLUX.2 klein needed the "
                "memory it was using.",
            }
        ],
    }

    def model(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            return testing.chat_stream_reply(["Hi."], loading=loading)
        return testing.chat_reply("Hello")

    core.on("POST", _CHAT, model)
    with core.client() as client:
        conversation = _start(client)
        _ask(client, conversation)
        _ask(client, conversation, "Again?")
        entries = _stream(
            client, conversation, lambda e: _of(e, "done")[1:] != []
        )

    assert _of(entries, "loading") == [{"type": "loading", **loading}] * 2
    # What the model is told of the conversation leaves it out.
    assert [m["content"] for m in _chats(core)[-1]["messages"][1:]] == [
        "Hi",
        "Hi.",
        "Again?",
    ]


def test_later_messages_carry_the_conversation(
    core: testing.FakeCore,
) -> None:
    core.settings = {"thinking": True}
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        for question in ("First?", "Second?"):
            _ask(client, conversation, question)

    last = _chats(core)[-1]
    assert [m["content"] for m in last["messages"][1:]] == [
        "First?",
        "Use `sorted`.",
        "Second?",
    ]
    assert last["thinking"] is True


def test_replay_from_the_start_or_the_middle_matches_the_live_stream(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    pieces = ["Once ", "upon ", "a ", "time, ", "the ", "end."]
    thought = ("A ", "story.")
    core.on("POST", _CHAT, _held(gate, pieces, reasoning=thought))
    with (
        core.client() as client,
        mock.patch.object(eventlog, "SAVE_SECONDS", 0),
    ):
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        # Joins while the first piece is being written.
        live = _stream(client, conversation, _ended, during=gate.opened.set)
        replay = _replay(client, conversation)
        middle = replay[len(replay) // 2]["seq"]
        resumed = _stream(client, conversation, _ended, after=middle)
        by_header = _stream(
            client,
            conversation,
            _ended,
            headers={"Last-Event-ID": str(middle)},
        )

    saved = [e for e in live if not e["partial"]]
    assert any(e["partial"] for e in live)
    assert _text(live) == _text(replay) == "Once upon a time, the end."
    assert _text(live, "reasoning") == _text(replay, "reasoning") == "A story."
    assert len(_of(replay, "delta")) > 1
    assert [e["seq"] for e in replay] == list(range(1, len(replay) + 1))
    # A live reader gets every saved event the replay has, after it joined.
    assert saved == replay[-len(saved) :]
    assert resumed == by_header == [e for e in replay if e["seq"] > middle]


def test_a_message_sent_twice_with_its_key_is_saved_once(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        headers = {"Idempotency-Key": "k-1"}
        first = _send(client, conversation, headers=headers)
        again = _send(client, conversation, headers=headers)
        _wait_for(client, conversation)
        later = _send(client, conversation, headers=headers)
        entries = _replay(client, conversation)
        bad = client.post(
            f"/conversations/{conversation}/messages",
            json={"content": "Hi"},
            headers={"Idempotency-Key": "no spaces"},
        )

    assert first.json() == again.json() == later.json()
    assert first.json() == {"message_id": "k-1", "seq": 1, "queued": False}
    assert len(_of(entries, "message")) == 1
    assert len(_chats(core)) == 1
    assert bad.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT


def test_a_message_sent_while_working_is_read_after_the_step(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate, ["Looking", " it up."]))
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "First?")
        assert gate.reached.wait(5)
        steered = _send(client, conversation, "Also this.")
        before = _stream(client, conversation, lambda e: bool(_of(e, "queued")))
        gate.opened.set()
        _wait_for(client, conversation)
        entries = _replay(client, conversation)

    assert steered.json()["queued"] is True
    assert _of(before, "queued")[0] == {
        "type": "queued",
        "id": steered.json()["message_id"],
        "text": "Also this.",
        "thinking": None,
    }
    assert _types(entries)[:9] == [
        "message",
        "state",
        "delta",
        "queued",
        "delta",
        "message",
        "delta",
        "done",
        "state",
    ]
    read = _of(entries, "message")[1]
    assert (read["id"], read["text"]) == (
        steered.json()["message_id"],
        "Also this.",
    )
    # One run answered both: the second request carries the steering.
    first, second = _chats(core)
    assert [m["content"] for m in second["messages"][1:]] == [
        "First?",
        "Looking it up.",
        "Also this.",
    ]
    assert first["messages"][-1]["content"] == "First?"
    assert _of(entries, "done")[0]["message"] == "Later."


def test_stopping_keeps_what_was_written_and_continue_goes_on(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        stopped = client.post(f"/conversations/{conversation}/stop")
        ended = _wait_for(client, conversation)
        listed = _listed(client)
        resumed = client.post(f"/conversations/{conversation}/continue")
        _wait_for(client, conversation)
        entries = _replay(client, conversation)
        gate.opened.set()

    assert stopped.status_code == http.HTTPStatus.NO_CONTENT
    assert (ended["state"], ended["reason"]) == ("stopped", "person")
    # Stopped by its user: nothing for them to do.
    assert listed[0]["state"] == "unread"
    assert resumed.status_code == http.HTTPStatus.ACCEPTED
    assert [(s["state"], s.get("reason")) for s in _of(entries, "state")] == [
        ("working", None),
        ("stopped", "person"),
        ("working", None),
        ("done", None),
    ]
    assert _text(entries) == "Once uponLater."
    assert [m["content"] for m in _chats(core)[-1]["messages"][1:]] == [
        "A story?",
        "Once upon",
        main._CONTINUE,
    ]
    assert not main._runs


def test_stopping_takes_back_a_call_waiting_for_approval(
    core: testing.FakeCore,
) -> None:
    core.tool("core.list_modules", None, risk="write", approval="pending")
    core.on("POST", _CHAT, _agent_model)
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "Disable it.")
        waiting = _wait_for(client, conversation, ("waiting",))
        listed = _listed(client)
        client.post(f"/conversations/{conversation}/stop")
        ended = _wait_for(client, conversation)
        entries = _replay(client, conversation)

    assert listed[0]["state"] == "needs_you"
    assert waiting["state"] == "waiting"
    assert ended["state"] == "stopped"
    call = _of(entries, "tool_call")[0]
    assert core.withdrawn == [call["id"]]
    assert _of(entries, "tool_result")[0]["id"] == call["id"]
    assert _types(entries)[-1] == "state"


def test_a_message_sent_after_stop_starts_a_new_run(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        client.post(f"/conversations/{conversation}/stop")
        sent = _send(client, conversation, "A shorter one.")
        _wait_for(client, conversation)
        entries = _replay(client, conversation)
        gate.opened.set()

    assert sent.json()["queued"] is False
    assert [s["state"] for s in _of(entries, "state")] == [
        "working",
        "stopped",
        "working",
        "done",
    ]
    assert _chats(core)[-1]["messages"][-1]["content"] == "A shorter one."


def test_a_run_the_module_left_is_marked_interrupted_and_can_go_on(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        _ask(client, conversation, "First?")
        _send(client, conversation, "Second?")
        _wait_for(client, conversation)
    # As if the module died while it worked, in a tool call.
    with sqlite3.connect(core.app.data_dir / "module.sqlite3") as db:
        db.execute(
            "DELETE FROM events WHERE conversation_id = ? AND seq > 7",
            (conversation,),
        )
        call = {
            "type": "tool_call",
            "id": "c-1",
            "name": "core.list_modules",
            "title": "List modules",
            "args": {},
            "risk": "read",
        }
        db.execute(
            "INSERT INTO events VALUES (?, 8, 'tool_call', ?, ?)",
            (conversation, json.dumps(call), "2026-01-01T00:00:00Z"),
        )
        db.execute(
            "UPDATE conversations SET state = 'working' WHERE id = ?",
            (conversation,),
        )
    with core.client() as client:
        interrupted = _get(client, conversation)
        listed = _listed(client)
        client.post(f"/conversations/{conversation}/continue")
        _wait_for(client, conversation)
        entries = _replay(client, conversation)

    assert (interrupted["state"], interrupted["reason"]) == (
        "stopped",
        "interrupted",
    )
    assert listed[0]["state"] == "needs_you"
    result = _of(entries, "tool_result")[0]
    assert (result["id"], result["status"]) == ("c-1", "stopped")
    assert _of(entries, "state")[-1]["state"] == "done"
    history = _chats(core)[-1]["messages"]
    assert history[-1] == {
        "role": "tool",
        "tool_call_id": "c-1",
        "content": thread.UNFINISHED,
    }


def test_a_module_that_stops_interrupts_its_runs(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
    with core.client() as client:
        fetched = _get(client, conversation)
        entries = _replay(client, conversation)
    gate.opened.set()

    assert (fetched["state"], fetched["reason"]) == ("stopped", "interrupted")
    assert _text(entries) == "Once upon"


def test_runs_take_turns_per_person_and_on_the_machine(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()

    def model(request: httpx.Request) -> httpx.Response:
        if not json.loads(request.content).get("stream"):
            return testing.chat_reply("Turns")
        return _streamed(["Wait", " for it."], gate)

    third = bloom_sdk.UserInfo(
        "u-3", "Ada", "ada@example.com", "member", delegation="d-3"
    )
    core.on("POST", _CHAT, model)
    with core.client() as client:
        mine = [_start(client) for _ in range(5)]
        grace = _start(client, headers=_OTHER)
        ada = _start(client, headers=testing.headers(third))
        _send(client, mine[0])
        _wait_for(client, mine[0], ("working",))
        _send(client, mine[1])
        _send(client, grace, headers=_OTHER)
        _wait_for(client, grace, ("working",), headers=_OTHER)
        _send(client, ada, headers=testing.headers(third))
        queued = [
            _wait_for(client, mine[1], ("queued",)),
            _wait_for(client, ada, ("queued",), headers=testing.headers(third)),
        ]
        _send(client, mine[2])
        _send(client, mine[3])
        refused = client.post(
            f"/conversations/{mine[4]}/messages", json={"content": "Hi"}
        )
        gate.opened.set()
        ended = [_wait_for(client, c) for c in mine[:4]]

    assert [(q["state"], q["reason"]) for q in queued] == [
        ("queued", "yours"),
        ("queued", "busy"),
    ]
    assert refused.status_code == http.HTTPStatus.TOO_MANY_REQUESTS
    assert refused.json()["code"] == "too_many_waiting"
    assert "3 of your chats" in refused.json()["detail"]
    assert [e["state"] for e in ended] == ["done"] * 4


def test_people_only_reach_their_own_conversations(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        mine = _start(client)
        _ask(client, mine)
        theirs = _start(client, headers=_OTHER)
        _send(client, theirs, headers=_OTHER)
        _wait_for(client, theirs, headers=_OTHER)
        core.requests.clear()
        calls = [
            client.get(f"/conversations/{mine}/events", headers=_OTHER),
            client.get(f"/conversations/{mine}", headers=_OTHER),
            client.patch(
                f"/_bloom/items/{mine}", json={"title": "x"}, headers=_OTHER
            ),
            client.post(
                f"/conversations/{mine}/messages",
                json={"content": "Hi"},
                headers=_OTHER,
            ),
            client.post(f"/conversations/{mine}/continue", headers=_OTHER),
            client.post(f"/conversations/{mine}/stop", headers=_OTHER),
            client.post(
                f"/conversations/{mine}/read", json={"seq": 1}, headers=_OTHER
            ),
            client.delete(f"/_bloom/items/{mine}", headers=_OTHER),
        ]
        grace_sees = _listed(client, headers=_OTHER)
        still_mine = _listed(client)

    for response in calls:
        assert response.status_code == http.HTTPStatus.NOT_FOUND
        assert response.json()["code"] == "conversation_not_found"
    assert [c["id"] for c in grace_sees] == [theirs]
    assert [c["id"] for c in still_mine] == [mine]
    assert not core.requests


def test_their_own_events_stream_to_each_person(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        theirs = _start(client, headers=_OTHER)
        _send(client, theirs, "Grace's question", headers=_OTHER)
        _wait_for(client, theirs, headers=_OTHER)
        entries = _stream(client, theirs, _ended, headers=_OTHER)

    assert _of(entries, "message")[0]["text"] == "Grace's question"


def test_a_chat_is_unread_until_its_user_has_seen_it(
    core: testing.FakeCore,
) -> None:
    changed: list[str] = []

    async def told(user_id: str) -> None:
        changed.append(user_id)

    core.on("POST", _CHAT, _model)
    with (
        core.client() as client,
        mock.patch.object(main.app.items, "changed", told),
    ):
        conversation = _start(client)
        ended = _ask(client, conversation)
        unread = _listed(client)[0]["state"]
        told_before = len(changed)
        read = client.post(
            f"/conversations/{conversation}/read",
            json={"seq": ended["last_seq"] + 10},
        )
        seen = _get(client, conversation)
        after = _listed(client)[0]["state"]

    assert unread == "unread"
    assert read.status_code == http.HTTPStatus.NO_CONTENT
    assert seen["read_seq"] == seen["last_seq"]
    assert after is None
    assert len(changed) == told_before + 1


def test_model_error_before_a_word_fails_the_run(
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
        ended = _ask(client, conversation)
        entries = _replay(client, conversation)
        listed = _listed(client)

    assert ended["state"] == "failed"
    assert _of(entries, "error") == [
        {
            "type": "error",
            "code": "model_not_downloaded",
            "detail": "Qwen3.5 0.8B is not downloaded yet.",
        }
    ]
    assert listed[0]["state"] == "failed"


def test_a_failed_question_marks_the_chat_until_the_next(
    core: testing.FakeCore,
) -> None:
    replies = iter(
        [
            testing.chat_stream_reply(["Hello."]),
            testing.chat_reply("Greeting"),
            testing.problem(http.HTTPStatus.CONFLICT, "model_busy", "Busy."),
            testing.chat_stream_reply(["Fine."]),
        ]
    )
    core.on("POST", _CHAT, lambda request: next(replies))
    with core.client() as client:
        conversation = _start(client)
        states = []
        for _ in range(3):
            ended = _ask(client, conversation)
            client.post(
                f"/conversations/{conversation}/read",
                json={"seq": ended["last_seq"]},
            )
            states.append(_listed(client)[0]["state"])

    assert states == [None, "failed", None]


def test_an_empty_answer_says_so(core: testing.FakeCore) -> None:
    core.on("POST", _CHAT, lambda request: testing.chat_stream_reply([" "]))
    with core.client() as client:
        conversation = _start(client)
        ended = _ask(client, conversation)
        entries = _replay(client, conversation)

    assert ended["state"] == "failed"
    assert _of(entries, "error") == [
        {
            "type": "error",
            "code": "empty_answer",
            "detail": "The model returned an empty answer. Try again.",
        }
    ]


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
        client.portal.call(
            main.app.db.execute,
            "UPDATE conversations SET created_at = ?",
            (old,),
        )
        fresh = _start(client)
        gone = client.get(f"/conversations/{empty}")
        kept = client.get(f"/conversations/{asked}")
        new = client.get(f"/conversations/{fresh}")

    assert gone.status_code == http.HTTPStatus.NOT_FOUND
    assert kept.status_code == http.HTTPStatus.OK
    assert new.status_code == http.HTTPStatus.OK


def test_editing_while_working_and_empty_messages_are_refused(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation)
        assert gate.reached.wait(5)
        edited = client.post(
            f"/conversations/{conversation}/messages",
            json={"content": "Hello", "replace_last": True},
        )
        empty = client.post(
            f"/conversations/{conversation}/messages", json={"content": " "}
        )
        nothing = client.post(f"/conversations/{_start(client)}/continue")
        gate.opened.set()
        _wait_for(client, conversation)

    assert edited.status_code == http.HTTPStatus.CONFLICT
    assert edited.json()["code"] == "already_answering"
    assert empty.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT
    assert nothing.status_code == http.HTTPStatus.CONFLICT
    assert nothing.json()["code"] == "nothing_to_continue"


def _titled(core: testing.FakeCore, title: str) -> str:
    """Asks a question whose title the model answers with `title`."""

    def model(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            return testing.chat_stream_reply(["Use `sorted`", "."])
        return testing.chat_reply(title)

    core.on("POST", _CHAT, model)
    with core.client() as client:
        conversation = _start(client)
        _ask(client, conversation, "How do I sort a list in Python, quickly?")
        return _listed(client)[0]["title"]


def test_title_is_asked_from_the_question_alone(
    core: testing.FakeCore,
) -> None:
    title = _titled(core, "**Sorting lists in Python with the sorted builtin**")

    request = json.loads(
        next(
            r.content
            for r in reversed(core.requests)
            if r.url.path.endswith(_CHAT)
        )
    )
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
    title = _titled(core, "In three to six words.")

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


def test_the_assistant_calls_tools_and_logs_them(
    core: testing.FakeCore,
) -> None:
    preview = {"image": "data:image/webp;base64,UklGRg==", "href": "/m/a/g/1"}
    core.tool(
        "core.list_modules",
        {"id": "chat", "preview": preview},
        title="List modules",
        description="Lists the installed modules.",
    )
    core.on("POST", _CHAT, _agent_model)
    with core.client() as client:
        conversation = _start(client)
        _ask(client, conversation, "Which modules are installed?")
        _ask(client, conversation, "Again?")
        entries = _replay(client, conversation)

    assert _types(entries)[:7] == [
        "message",
        "state",
        "tool_call",
        "tool_result",
        "delta",
        "done",
        "state",
    ]
    call, result = _of(entries, "tool_call")[0], _of(entries, "tool_result")[0]
    assert (call["name"], call["title"], call["args"], call["risk"]) == (
        "core.list_modules",
        "List modules",
        {},
        "read",
    )
    assert (result["status"], result["summary"], result["preview"]) == (
        "ok",
        '{"id": "chat"}',
        preview,
    )
    # The next question carries the call and what the model was told.
    history = _chats(core)[-2]["messages"]
    assert history[2]["tool_calls"][0]["id"] == call["id"]
    assert history[3] == {
        "role": "tool",
        "tool_call_id": call["id"],
        "content": result["content"],
    }
    assert core.tool_calls[0]["run_id"] == conversation


def test_a_call_waiting_for_approval_is_logged_and_goes_on(
    core: testing.FakeCore,
) -> None:
    core.tool("core.list_modules", None, risk="write", approval="denied")
    core.on("POST", _CHAT, _agent_model)
    with core.client() as client:
        conversation = _start(client)
        _ask(client, conversation, "Disable it.")
        entries = _replay(client, conversation)

    assert _types(entries)[:6] == [
        "message",
        "state",
        "tool_call",
        "approval_required",
        "state",
        "tool_result",
    ]
    assert [s["state"] for s in _of(entries, "state")] == [
        "working",
        "waiting",
        "working",
        "done",
    ]
    assert _of(entries, "tool_result")[0]["status"] == "denied"


def test_an_expired_delegation_stops_the_run_for_its_user(
    core: testing.FakeCore,
) -> None:
    core.tool(
        "core.list_modules", [], refuse=bloom_sdk.agent.DELEGATION_INVALID
    )
    core.on("POST", _CHAT, _agent_model)
    with core.client() as client:
        conversation = _start(client)
        ended = _ask(client, conversation, "Which modules?")
        listed = _listed(client)

    assert (ended["state"], ended["reason"]) == ("stopped", "authority")
    assert listed[0]["state"] == "needs_you"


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
        ended = _ask(client, conversation)
        entries = _replay(client, conversation)

    assert ended["state"] == "done"
    assert _of(entries, "error")[0]["code"] == "tools_unavailable"
    assert _text(entries) == "Hello."


def test_chats_that_need_the_person_are_counted_whatever_is_listed(
    core: testing.FakeCore,
) -> None:
    core.tool("core.list_modules", None, risk="write", approval="pending")
    core.on("POST", _CHAT, _agent_model)
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "Disable it.")
        _wait_for(client, conversation, ("waiting",))
        searched = client.get("/_bloom/items", params={"q": "tomatoes"})
        client.post(f"/conversations/{conversation}/stop")
        _wait_for(client, conversation)
        stopped = client.get("/_bloom/items")

    assert searched.json()["items"] == []
    assert searched.json()["needs_you"] == 1
    assert stopped.json()["needs_you"] == 0


def test_search_finds_titles_and_messages_titles_first(
    core: testing.FakeCore,
) -> None:
    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        question = body["messages"][-1]["content"]
        if body.get("stream"):
            return testing.chat_stream_reply(
                ["## Pumps\n\nLook into **heat-pumps**."]
            )
        return testing.chat_reply(question.removesuffix("?"))

    core.on("POST", _CHAT, model)
    with core.client() as client:
        ids = {}
        for question in ("Heat pumps?", "Gardening tips?", "Insulation?"):
            ids[question] = _start(client)
            _ask(client, ids[question], question)
        found = _listed(client, params={"q": "heat PUMPS"})
        none = _listed(client, params={"q": "tomatoes"})
        first = client.get("/_bloom/items", params={"limit": 2}).json()
        rest = client.get(
            "/_bloom/items", params={"limit": 2, "cursor": first["next_cursor"]}
        ).json()

    assert [c["id"] for c in found][0] == ids["Heat pumps?"]
    assert {c["id"] for c in found} == set(ids.values())
    assert found[1]["snippet"] == "Look into heat-pumps."
    assert none == []
    assert [c["title"] for c in first["items"] + rest["items"]] == [
        "Insulation",
        "Gardening tips",
        "Heat pumps",
    ]
    assert rest["next_cursor"] is None
    assert first["actions"] == ["rename", "delete"]


def test_a_chat_is_listed_as_working_while_it_works(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)
        _send(
            client, conversation, "Turn on voice, please, it is quiet in here"
        )
        assert gate.reached.wait(5)
        working = _listed(client)
        gate.opened.set()
        _wait_for(client, conversation)

    assert working == [
        {
            "id": conversation,
            "title": "Turn on voice, please, it is quiet in h…",
            "path": f"/c/{conversation}",
            "updated_at": working[0]["updated_at"],
            "snippet": None,
            "state": "working",
            "group": None,
        }
    ]


def test_the_last_question_can_be_asked_again_or_edited(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        for content in ("First?", "Second?"):
            _ask(client, conversation, content)
        _send(
            client,
            conversation,
            "Second, edited?",
            body={"replace_last": True},
        )
        _wait_for(client, conversation)
        entries = _replay(client, conversation)

    rewind = _of(entries, "rewind")[0]
    second = next(e for e in entries if e["event"].get("text") == "Second?")
    assert rewind["to"] == second["seq"]
    assert [m["content"] for m in _chats(core)[-1]["messages"][1:]] == [
        "First?",
        "Use `sorted`.",
        "Second, edited?",
    ]


def test_thinking_is_chosen_per_message_and_logged(
    core: testing.FakeCore,
) -> None:
    def model(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            return testing.chat_stream_reply(["Two."], reasoning=["1+1", "=2"])
        return testing.chat_reply("Sums")

    core.on("POST", _CHAT, model)
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "1+1?", body={"thinking": True})
        _wait_for(client, conversation)
        entries = _replay(client, conversation)

    assert _chats(core)[0]["thinking"] is True
    assert _of(entries, "message")[0]["thinking"] is True
    assert _of(entries, "reasoning")[0]["text"] == "1+1=2"
    assert _types(entries)[2:4] == ["reasoning", "delta"]


def test_a_renamed_chat_keeps_its_name(core: testing.FakeCore) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        client.patch(f"/_bloom/items/{conversation}", json={"title": "Mine"})
        _ask(client, conversation)
        fetched = _get(client, conversation)

    assert fetched["title"] == "Mine"


def test_saved_conversations_become_event_logs(
    core: testing.FakeCore, tmp_path: pathlib.Path
) -> None:
    before = tmp_path / "before"
    before.mkdir()
    for path in sorted(pathlib.Path("migrations").glob("000[1-4]_*.sql")):
        shutil.copy(path, before)
    core.app.db.migrate(before)
    with sqlite3.connect(core.app.data_dir / "module.sqlite3") as db:
        db.executescript(
            """
            INSERT INTO conversations VALUES
              ('c1', 'u-1', 'Sorting', '2026-01-01T00:00:00Z',
               '2026-01-01T00:01:00Z', 1);
            INSERT INTO messages VALUES
              (1, 'c1', 'user', 'How do I sort?', 0,
               '2026-01-01T00:00:00Z', '', NULL),
              (2, 'c1', 'assistant', 'Use sorted.', 0,
               '2026-01-01T00:00:10Z', 'Hmm.', 3),
              (3, 'c1', 'user', 'And reverse?', 0,
               '2026-01-01T00:01:00Z', '', NULL),
              (4, 'c1', 'assistant', 'Pass rev', 1,
               '2026-01-01T00:01:05Z', '', NULL);
            INSERT INTO tool_steps VALUES
              (1, 2, 'call-1', 'core.list_modules', 'List modules', '{}',
               'read', 'ok', '[]', NULL);
            """
        )
    core.on("POST", _CHAT, _model)
    user = bloom_sdk.UserInfo(
        "u-1", "Ada", "ada@example.com", "member", delegation="d"
    )
    with core.client(user) as client:
        fetched = _get(client, "c1")
        entries = _replay(client, "c1")
        listed = _listed(client)
        _ask(client, "c1", "And in place?")

    assert (fetched["state"], fetched["reason"]) == ("stopped", "person")
    assert fetched["read_seq"] == fetched["last_seq"]
    assert listed[0]["state"] is None
    assert fetched["last_seq"] == entries[-1]["seq"]
    assert [(e["seq"], e["event"]["type"]) for e in entries] == [
        (100, "message"),
        (201, "reasoning"),
        (202, "tool_call"),
        (203, "tool_result"),
        (295, "delta"),
        (296, "done"),
        (297, "state"),
        (300, "message"),
        (495, "delta"),
        (497, "state"),
    ]
    assert entries[1]["at"].startswith("2026-01-01T00:00:07")
    assert [m["content"] for m in _chats(core)[-1]["messages"][1:]] == [
        "How do I sort?",
        None,
        "[]",
        "Use sorted.",
        "And reverse?",
        "Pass rev",
        "And in place?",
    ]


def test_messages_sent_at_once_start_one_run(core: testing.FakeCore) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)

        async def both() -> list[dict]:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="http://chat.test",
                headers=client.headers,
            ) as direct:
                sent = await asyncio.gather(
                    *(
                        direct.post(
                            f"/conversations/{conversation}/messages",
                            json={"content": "One"},
                        )
                        for _ in range(2)
                    )
                )
            return [response.json() for response in sent]

        sent = client.portal.call(both)
        assert gate.reached.wait(5)
        client.post(f"/conversations/{conversation}/stop")
        ended = _wait_for(client, conversation)
        gate.opened.set()

    assert sorted(s["queued"] for s in sent) == [False, True]
    assert (ended["state"], ended["reason"]) == ("stopped", "person")
    assert len(_chats(core)) == 1
    assert not main._runs


def test_a_dashboard_that_cannot_be_told_does_not_change_a_run(
    core: testing.FakeCore,
) -> None:
    async def unreachable(user_id: str) -> None:
        raise RuntimeError(f"Core is gone ({user_id}).")

    core.on("POST", _CHAT, _model)
    with (
        core.client() as client,
        mock.patch.object(main.app.items, "changed", unreachable),
    ):
        conversation = _start(client)
        ended = _ask(client, conversation)
        entries = _replay(client, conversation)

    assert ended["state"] == "done"
    assert _text(entries) == "Use `sorted`."


def test_a_title_found_inside_the_answer_is_kept(
    core: testing.FakeCore,
) -> None:
    def model(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            return testing.chat_stream_reply(
                ["The capital of France is Paris."]
            )
        return testing.chat_reply("Capital of France")

    core.on("POST", _CHAT, model)
    with core.client() as client:
        conversation = _start(client)
        _ask(client, conversation, "What is the capital of France?")
        _stream(client, conversation, lambda e: bool(_of(e, "title")))
        title = _listed(client)[0]["title"]

    assert title == "Capital of France"


def test_an_approved_call_is_told_to_the_model_with_its_result(
    core: testing.FakeCore,
) -> None:
    core.tool(
        "core.list_modules", {"id": "chat"}, risk="write", approval="approved"
    )
    core.on("POST", _CHAT, _agent_model)
    with core.client() as client:
        conversation = _start(client)
        _ask(client, conversation, "Disable it.")
        _ask(client, conversation, "Again?")
        entries = _replay(client, conversation)

    result = _of(entries, "tool_result")[0]
    # The next question carries what the call returned, not that it may
    # not have finished.
    history = _chats(core)[-2]["messages"]
    told = [m["content"] for m in history if m["role"] == "tool"]
    assert result["status"] == "ok"
    assert told == [result["content"]]


def test_a_conversation_keeps_its_log_once_its_readers_leave(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        log = client.portal.call(main._log, conversation)
        _ask(client, conversation)
        _replay(client, conversation)
        kept = client.portal.call(main._log, conversation)

    # A request or run holding the log never writes to one readers lost.
    assert kept is log


def test_deleting_a_chat_while_its_run_stops_ends_the_run(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    cleaning = threading.Event()

    async def slow(user_id: str) -> None:
        cleaning.set()
        await asyncio.sleep(0.2)

    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        with mock.patch.object(main.app.items, "changed", slow):
            client.post(f"/conversations/{conversation}/stop")
            # The run is saying it stopped when its chat is deleted.
            assert cleaning.wait(5)
            deleted = client.delete(f"/_bloom/items/{conversation}")
        gate.opened.set()
        others = [_start(client) for _ in range(_WAITING + 1)]
        sent = [
            client.post(
                f"/conversations/{other}/messages", json={"content": "Hi"}
            )
            for other in others
        ]

    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert conversation not in main._runs
    # Its run neither holds a turn nor counts as one waiting.
    assert [s.status_code for s in sent] == [http.HTTPStatus.ACCEPTED] * len(
        sent
    )


def test_deleting_a_chat_while_it_works_stops_its_run(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        deleted = client.delete(f"/_bloom/items/{conversation}")
        gate.opened.set()
        other = _start(client)
        ended = _ask(client, other)

    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert conversation not in main._runs
    assert ended["state"] == "done"


class _Watched(asyncio.Lock):
    """A lock that says how often it was asked for."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0
        self.changed = asyncio.Event()

    async def acquire(self) -> bool:
        self.asked += 1
        self.changed.set()
        return await super().acquire()

    async def asked_for(self, times: int) -> None:
        while self.asked < times:
            self.changed.clear()
            await asyncio.wait_for(self.changed.wait(), 5)


def test_a_message_sent_as_its_chat_is_deleted_finds_no_chat(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)

        async def race() -> tuple[httpx.Response, httpx.Response]:
            log = await main._log(conversation)
            log.sending = lock = _Watched()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="http://chat.test",
                headers=client.headers,
            ) as direct:
                async with lock:
                    deleting = asyncio.create_task(
                        direct.delete(f"/_bloom/items/{conversation}")
                    )
                    await lock.asked_for(2)
                    sending = asyncio.create_task(
                        direct.post(
                            f"/conversations/{conversation}/messages",
                            json={"content": "Hi"},
                        )
                    )
                    await lock.asked_for(3)
                return await deleting, await sending

        deleted, sent = client.portal.call(race)

    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert sent.status_code == http.HTTPStatus.NOT_FOUND
    assert sent.json()["code"] == "conversation_not_found"


def test_a_stop_while_it_says_it_waits_takes_back_the_call(
    core: testing.FakeCore,
) -> None:
    core.tool("core.list_modules", None, risk="write", approval="pending")
    core.on("POST", _CHAT, _agent_model)
    told: list[str] = []
    saying = threading.Event()

    async def slow(user_id: str) -> None:
        told.append(user_id)
        if told == [user_id] * 2:  # `working`, then `waiting`
            saying.set()
            await asyncio.sleep(0.2)

    with (
        core.client() as client,
        mock.patch.object(main.app.items, "changed", slow),
    ):
        conversation = _start(client)
        _send(client, conversation, "Disable it.")
        assert saying.wait(5)
        client.post(f"/conversations/{conversation}/stop")
        ended = _wait_for(client, conversation)
        entries = _replay(client, conversation)

    call = _of(entries, "tool_call")[0]
    assert ended["state"] == "stopped"
    assert core.withdrawn == [call["id"]]
    assert _of(entries, "tool_result")[0]["status"] == "stopped"


def test_a_run_waiting_for_approval_lets_others_have_a_turn(
    core: testing.FakeCore,
) -> None:
    core.tool("core.list_modules", None, risk="write", approval="pending")
    core.on("POST", _CHAT, _agent_model)
    with (
        core.client() as client,
        mock.patch.object(main, "_RUNNING", 1),
    ):
        mine = _start(client)
        _send(client, mine, "Disable it.")
        _wait_for(client, mine, ("waiting",))
        theirs = _start(client, headers=_OTHER)
        _send(client, theirs, "Disable it.", headers=_OTHER)
        # Its run got a turn: it went on to ask Grace too.
        other = _wait_for(client, theirs, ("waiting",), headers=_OTHER)
        second = _start(client)
        _send(client, second, "Disable it.")
        mine_again = _wait_for(client, second, ("queued",))
        for conversation, headers in [
            (mine, {}),
            (theirs, _OTHER),
            (second, {}),
        ]:
            client.post(f"/conversations/{conversation}/stop", headers=headers)
            _wait_for(client, conversation, headers=headers)

    assert other["state"] == "waiting"
    # Waiting, it is still its user's one run.
    assert (mine_again["state"], mine_again["reason"]) == ("queued", "yours")


def test_text_without_word_ends_is_saved_as_it_is_written(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate, ["很长", "的回答", "。"], held=2))
    with (
        core.client() as client,
        mock.patch.object(eventlog, "SAVE_SECONDS", 0),
    ):
        conversation = _start(client)
        _send(client, conversation, "讲个故事")
        assert gate.reached.wait(5)
        saved = _get(client, conversation)["last_seq"]
        entries = _stream(
            client,
            conversation,
            lambda e: any(x["seq"] >= saved for x in e),
            after=0,
        )
        gate.opened.set()
        _wait_for(client, conversation)

    assert _of(entries, "delta") == [{"type": "delta", "text": "很长"}]


def test_a_reader_far_behind_is_cut_off_and_resumes(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with (
        core.client() as client,
        mock.patch.object(main, "_READER_BACKLOG", 2),
    ):
        conversation = _start(client)
        _ask(client, conversation)
        last = _get(client, conversation)["last_seq"]
        flooded = 5

        async def flood() -> None:
            log = await main._log(conversation)
            for i in range(flooded):
                await log.write(bloom_sdk.agent.Delta(text=f"{i} "))
            await log.flush()

        cut = _stream(
            client,
            conversation,
            lambda entries: False,
            after=last,
            during=lambda: client.portal.call(flood),
        )
        resumed = _stream(
            client,
            conversation,
            lambda entries: any(not e["partial"] for e in entries),
            after=max([last, *(e["seq"] for e in cut if not e["partial"])]),
        )

    # Its stream ended before it had everything; resuming gets the rest.
    assert len(cut) < flooded
    assert _text(cut + resumed) == "0 1 2 3 4 "


def test_a_newer_delegation_reaches_a_working_run(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    newer = dataclasses.replace(testing.USER, delegation="newer")
    newest = dataclasses.replace(testing.USER, delegation="newest")
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        _stream(
            client,
            conversation,
            lambda entries: True,
            headers=testing.headers(newer),
        )
        watched = main._runs[conversation].user.delegation
        _send(client, conversation, "Shorter.", headers=testing.headers(newest))
        steered = main._runs[conversation].user.delegation
        gate.opened.set()
        _wait_for(client, conversation)

    # Reading the chat, or steering it, renews what its tool calls use.
    assert (watched, steered) == ("newer", "newest")


def test_a_run_left_waiting_for_approval_is_interrupted(
    core: testing.FakeCore,
) -> None:
    core.tool("core.list_modules", None, risk="write", approval="pending")
    core.on("POST", _CHAT, _agent_model)
    saved = core.app.data_dir / "module.sqlite3"
    crashed = sqlite3.connect(":memory:")
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "Disable it.")
        _wait_for(client, conversation, ("waiting",))
        # As if the module died here, before it could take the call back.
        with sqlite3.connect(saved) as db:
            db.backup(crashed)
    with sqlite3.connect(saved) as db:
        crashed.backup(db)
    withdrawn = list(core.withdrawn)
    with core.client() as client:
        fetched = _get(client, conversation)
        listed = _listed(client)
        entries = _replay(client, conversation)

    assert (fetched["state"], fetched["reason"]) == ("stopped", "interrupted")
    assert listed[0]["state"] == "needs_you"
    assert _of(entries, "tool_result")[0]["status"] == "stopped"
    # With no one to act for, it cannot take the call back: core denies it
    # when the module's process stops.
    assert core.withdrawn == withdrawn


def test_stopping_a_waiting_chat_lets_another_be_sent(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        working = _start(client)
        _send(client, working, "A story?")
        assert gate.reached.wait(5)
        waiting = [_start(client) for _ in range(_WAITING)]
        for conversation in waiting:
            _send(client, conversation)
        refused = client.post(
            f"/conversations/{_start(client)}/messages", json={"content": "Hi"}
        )
        client.post(f"/conversations/{waiting[0]}/stop")
        _wait_for(client, waiting[0])
        later = client.post(
            f"/conversations/{_start(client)}/messages", json={"content": "Hi"}
        )
        for conversation in [working, *waiting[1:]]:
            client.post(f"/conversations/{conversation}/stop")
        gate.opened.set()

    assert refused.json()["code"] == "too_many_waiting"
    assert later.status_code == http.HTTPStatus.ACCEPTED


def test_messages_left_unread_by_a_restart_are_read_on_continue(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        _send(client, conversation, "About a cat.", {"thinking": True})
    gate.opened.set()
    with core.client() as client:
        client.post(f"/conversations/{conversation}/continue")
        _wait_for(client, conversation)
        entries = _replay(client, conversation)

    assert [m["text"] for m in _of(entries, "message")] == [
        "A story?",
        "About a cat.",
    ]
    assert _of(entries, "queued")[0]["thinking"] is True
    assert _of(entries, "message")[-1]["thinking"] is True
    assert _chats(core)[-1].get("thinking") is True
    # Read after the "Continue." the run starts with, and joined to it.
    assert _chats(core)[-1]["messages"][-1]["content"] == (
        "Continue.\n\nAbout a cat."
    )


def test_an_edit_sent_twice_with_its_key_is_saved_once(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _CHAT, _model)
    with core.client() as client:
        conversation = _start(client)
        _ask(client, conversation, "First?")
        headers = {"Idempotency-Key": "edit-1"}
        body = {"replace_last": True}
        first = _send(client, conversation, "Second?", body, headers=headers)
        _wait_for(client, conversation)
        again = _send(client, conversation, "Second?", body, headers=headers)
        entries = _replay(client, conversation)

    assert first.json() == again.json()
    assert len(_of(entries, "rewind")) == 1
    assert [m["text"] for m in _of(entries, "message")] == [
        "First?",
        "Second?",
    ]


def test_an_edit_after_a_stop_keeps_the_messages_sent_meanwhile(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))
    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        _send(client, conversation, "About a cat.", {"thinking": True})
        client.post(f"/conversations/{conversation}/stop")
        _wait_for(client, conversation)
        gate.opened.set()
        edit = {"replace_last": True, "thinking": False}
        _send(client, conversation, "A poem?", edit)
        _wait_for(client, conversation)
        entries = _replay(client, conversation)

    visible = [m["text"] for m in _of(entries, "message")]
    assert visible[-2:] == ["A poem?", "About a cat."]
    # The edit is answered as it asks, though an older message comes after.
    assert _chats(core)[-1]["thinking"] is False


def test_a_run_ends_even_if_recording_its_end_fails(
    core: testing.FakeCore,
) -> None:
    gate = _Gate()
    core.on("POST", _CHAT, _held(gate))

    async def broken(*args: object) -> None:
        raise RuntimeError("The disk is full.")

    with core.client() as client:
        conversation = _start(client)
        _send(client, conversation, "A story?")
        assert gate.reached.wait(5)
        with mock.patch.object(main, "_end_calls", broken):
            client.post(f"/conversations/{conversation}/stop")
            deadline = time.monotonic() + 5
            while conversation in main._runs:
                assert time.monotonic() < deadline, "The run never ended."
                time.sleep(0.01)
        gate.opened.set()
        ended = _ask(client, _start(client))

    # It neither holds a turn nor makes a later message wait.
    assert ended["state"] == "done"
