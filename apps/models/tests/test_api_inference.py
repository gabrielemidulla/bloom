"""Tests of the OpenAI-compatible inference endpoints."""

import contextlib
import dataclasses
import json
import pathlib
import threading

from fastapi import testclient
import pytest

from app import ledger
from app import problems
from app.api import inference
from tests import conftest

_TOOLS = [{"type": "function", "function": {"name": "f"}}]
_CHAT = {
    "model": "chat.default",
    "messages": [{"role": "user", "content": "Hi"}],
}
_SAY_LOADING = {"stream": True, "stream_options": {"include_loading": True}}


def _bind(client: testclient.TestClient, role: str, variant: str) -> None:
    conftest.download(client, variant)
    client.put(f"/roles/{role}", json={"variant": variant})


def test_chat_completion_loads_on_demand(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "chat.default", "tiny-q4")

    response = client.post("/v1/chat/completions", json=_CHAT)

    assert response.status_code == 200
    assert response.json()["model"] == "tiny-q4"
    assert engine.spawned == [("tiny-q4", "cuda:0")]
    loaded = client.get("/loaded").json()
    assert [(i["id"], i["busy"], i["roles"]) for i in loaded] == [
        ("tiny-q4", 0, ["chat.default"])
    ]


def test_chat_completion_streams_server_sent_events(
    client: testclient.TestClient,
) -> None:
    _bind(client, "chat.default", "tiny-q4")

    with client.stream(
        "POST", "/v1/chat/completions", json={**_CHAT, "stream": True}
    ) as response:
        lines = [line for line in response.iter_lines() if line]

    assert response.headers["content-type"].startswith("text/event-stream")
    assert lines[-1] == "data: [DONE]"
    words = [
        json.loads(line.removeprefix("data: "))["choices"][0]["delta"][
            "content"
        ]
        for line in lines[:-1]
    ]
    assert words == ["Hel", "lo"]
    assert client.get("/loaded").json()[0]["busy"] == 0


def _stream_while_loading(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    role: str,
    headers: dict[str, str] | None = None,
) -> tuple[dict, list[str], list[dict]]:
    """Streams a chat whose model loads, asking to be told.

    Returns:
        Its first event, the rest of its lines, and `GET /loaded` while it
        loaded.
    """
    engine.loading = threading.Event()
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={**_CHAT, "model": role, **_SAY_LOADING},
        headers=headers,
    ) as response:
        assert response.status_code == 200
        lines = (line for line in response.iter_lines() if line)
        first = json.loads(next(lines).removeprefix("data: "))
        loading = client.get("/loaded").json()
        assert [i["state"] for i in loading] == ["loading"]
        engine.loading.set()
        return first, list(lines), loading


def test_a_stream_that_waits_for_a_load_says_so_first(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inference, "_SAY_LOADING_AFTER", 0)
    _bind(client, "chat.default", "tiny-q4")

    first, rest, _ = _stream_while_loading(client, engine, "chat.default")

    assert first["choices"] == []
    assert first["loading"] == {"model": "Tiny Chat", "notes": []}
    assert rest[-1] == "data: [DONE]"
    assert [
        json.loads(line.removeprefix("data: "))["choices"][0]["delta"]
        for line in rest[:-1]
    ] == [{"content": "Hel"}, {"content": "lo"}]
    assert client.get("/loaded").json()[0]["busy"] == 0


def _first_event(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    load_s: float,
    body: dict,
) -> dict:
    """Streams a chat whose model takes `load_s` to load: its first event."""
    engine.loading = threading.Event()
    threading.Timer(load_s, engine.loading.set).start()
    with client.stream(
        "POST", "/v1/chat/completions", json={**_CHAT, **body}
    ) as response:
        first = next(line for line in response.iter_lines() if line)
    return json.loads(first.removeprefix("data: "))


def test_a_load_shorter_than_a_second_is_not_said(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "chat.default", "tiny-q4")

    first = _first_event(client, engine, 0.6, _SAY_LOADING)

    assert first["choices"]


def test_a_load_longer_than_a_second_is_said(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "chat.default", "tiny-q4")

    first = _first_event(client, engine, 1.6, _SAY_LOADING)

    assert first["choices"] == []
    assert first["loading"]["model"] == "Tiny Chat"


def test_a_stream_that_does_not_ask_is_never_told_of_a_load(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    network: conftest.FakeNetwork,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inference, "_SAY_LOADING_AFTER", 0)
    _bind(client, "chat.default", "tiny-q4")
    body = {"stream": True, "stream_options": {"include_usage": True}}

    first = _first_event(client, engine, 0.5, body)

    # As any OpenAI client expects; Bloom's own option is never passed on.
    assert first["choices"]
    sent = json.loads(network.requests[-1].content)
    assert sent["stream_options"] == {"include_usage": True}


def test_include_loading_is_not_passed_to_the_engine(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bind(client, "chat.default", "tiny-q4")

    client.post("/v1/chat/completions", json={**_CHAT, **_SAY_LOADING})

    assert "stream_options" not in json.loads(network.requests[-1].content)


def test_a_load_that_fails_without_asking_is_a_problem(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inference, "_SAY_LOADING_AFTER", 0)
    _bind(client, "chat.default", "tiny-q4")
    engine.fail_load = True

    reply = client.post("/v1/chat/completions", json={**_CHAT, "stream": True})

    assert reply.status_code == 503
    assert reply.json()["code"] == "engine_failed"


def test_a_full_queue_after_the_stream_began_says_when_to_try_again(
    client: testclient.TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt = client.app.state.runtime
    _bind(client, "chat.default", "tiny-q4")

    @contextlib.asynccontextmanager
    async def busy(spec: object) -> object:
        del spec  # Unused.
        raise problems.ProblemError(
            429, "queue_full", "Busy", "Try again in 7 s.", {"Retry-After": "7"}
        )
        yield

    async def loads(*args: object) -> bool:
        del args  # Unused.
        return True

    monkeypatch.setattr(rt, "acquire", busy)
    monkeypatch.setattr(inference, "_loads", loads)

    with client.stream(
        "POST", "/v1/chat/completions", json={**_CHAT, **_SAY_LOADING}
    ) as response:
        lines = [line for line in response.iter_lines() if line]

    assert response.status_code == 200
    assert json.loads(lines[-1].removeprefix("data: "))["error"] == {
        "code": "queue_full",
        "message": "Try again in 7 s.",
        "retry_after": 7,
    }


def test_a_reloaded_model_says_what_it_was_unloaded_for(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inference, "_SAY_LOADING_AFTER", 0)
    # Cold at once: a picture evicts the chat rather than shrink beside it.
    rt = client.app.state.runtime
    monkeypatch.setattr(rt.scheduler, "_warm_for", 0)
    _bind(client, "chat.default", "seer-q4")
    _bind(client, "image.default", "painter-q4")
    client.post("/v1/chat/completions", json=_CHAT)
    client.post(
        "/v1/images/generations", json={"model": "image.default", "prompt": "x"}
    )
    assert [i["id"] for i in client.get("/loaded").json()] == ["painter-q4"]

    first, _, loading = _stream_while_loading(client, engine, "chat.default")

    reloaded = {
        "code": "reloaded",
        "message": "Loading again, because Painter needed the memory it "
        "was using.",
    }
    assert first["loading"]["notes"] == [reloaded]
    assert loading[0]["notes"] == [reloaded]
    loaded = client.get("/loaded").json()
    assert [(i["id"], i["notes"]) for i in loaded] == [("seer-q4", [])]


def test_who_may_not_see_the_models_is_not_told_which_one_needed_memory(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inference, "_SAY_LOADING_AFTER", 0)
    rt = client.app.state.runtime
    monkeypatch.setattr(rt.scheduler, "_warm_for", 0)
    _bind(client, "chat.default", "seer-q4")
    _bind(client, "image.default", "painter-q4")
    client.post("/v1/chat/completions", json=_CHAT)
    client.post(
        "/v1/images/generations", json={"model": "image.default", "prompt": "x"}
    )

    first, _, _ = _stream_while_loading(
        client, engine, "chat.default", {"X-Bloom-Unnamed": "true"}
    )

    assert first["loading"]["notes"] == [
        {
            "code": "reloaded",
            "message": "Loading again, because something else needed the "
            "memory it was using.",
        }
    ]


def test_who_may_not_see_the_models_hears_it_shares_with_other_models(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inference, "_SAY_LOADING_AFTER", 0)
    need = engine.need

    def runs_in_less(*args: object, **kwargs: object) -> ledger.Need:
        found = need(*args, **kwargs)
        return dataclasses.replace(found, min_mb=found.want_mb // 4)

    monkeypatch.setattr(engine, "need", runs_in_less)
    _bind(client, "image.default", "painter-q4")
    _bind(client, "chat.default", "seer-q4")
    client.post(
        "/v1/images/generations", json={"model": "image.default", "prompt": "x"}
    )
    client.post("/loaded/painter-q4/pin", json={"pinned": True})

    engine.loading = threading.Event()
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={**_CHAT, **_SAY_LOADING},
        headers={"X-Bloom-Unnamed": "true"},
    ) as response:
        lines = (line for line in response.iter_lines() if line)
        first = json.loads(next(lines).removeprefix("data: "))
        engine.loading.set()
        list(lines)

    [note] = first["loading"]["notes"]
    assert note["code"] == "shared"
    assert "next to other models" in note["message"]


def test_a_load_that_fails_after_the_stream_began_ends_it_with_an_error(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inference, "_SAY_LOADING_AFTER", 0)
    _bind(client, "chat.default", "tiny-q4")
    engine.fail_load = True

    first, rest, _ = _stream_while_loading(client, engine, "chat.default")

    assert first["choices"] == []
    error = json.loads(rest[-1].removeprefix("data: "))["error"]
    assert error["code"] == "engine_failed"
    assert "out of memory" in error["message"]
    assert "data: [DONE]" not in rest


def test_extra_fields_reach_the_engine(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bind(client, "chat.default", "tiny-q4")

    client.post("/v1/chat/completions", json={**_CHAT, "temperature": 0.2})

    assert json.loads(network.requests[-1].content)["temperature"] == 0.2


def test_thinking_becomes_llama_server_template_kwargs(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bind(client, "chat.default", "tiny-q4")

    client.post(
        "/v1/chat/completions",
        json={
            **_CHAT,
            "thinking": False,
            "chat_template_kwargs": {"tone": "dry", "enable_thinking": True},
        },
    )
    client.post("/v1/chat/completions", json=_CHAT)

    sent = [json.loads(r.content) for r in network.requests[-2:]]
    assert "thinking" not in sent[0]
    assert sent[0]["chat_template_kwargs"] == {
        "tone": "dry",
        "enable_thinking": False,
    }
    assert "thinking" not in sent[1]
    assert "chat_template_kwargs" not in sent[1]


def test_not_downloaded_model_is_a_problem_not_a_download(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    client.put("/roles/chat.default", json={"variant": "tiny-q4"})

    response = client.post("/v1/chat/completions", json=_CHAT)

    assert response.status_code == 409
    assert response.json()["code"] == "model_not_downloaded"
    assert "POST /downloads" in response.json()["detail"]
    assert client.get("/downloads").json() == []
    assert engine.spawned == []


def test_unbound_role_is_404(client: testclient.TestClient) -> None:
    response = client.post("/v1/chat/completions", json=_CHAT)

    assert response.status_code == 404
    assert response.json()["code"] == "role_not_bound"


def test_role_of_another_capability_is_400(
    client: testclient.TestClient,
) -> None:
    _bind(client, "chat.default", "tiny-q4")

    response = client.post(
        "/v1/embeddings", json={"model": "chat.default", "input": "x"}
    )

    assert response.json()["code"] == "capability_mismatch"


def test_too_large_model_is_503(client: testclient.TestClient) -> None:
    _bind(client, "notes.big", "big-q4")

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.big"}
    )

    assert response.status_code == 503
    assert response.json()["code"] == "insufficient_memory"


def test_embeddings(client: testclient.TestClient) -> None:
    _bind(client, "embed.default", "embedder-q8")

    response = client.post(
        "/v1/embeddings", json={"model": "embed.default", "input": ["a"]}
    )

    assert len(response.json()["data"][0]["embedding"]) == 8


def test_transcription_forwards_the_form(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bind(client, "stt.default", "whisper-ct2")

    response = client.post(
        "/v1/audio/transcriptions",
        data={"model": "stt.default", "language": "en"},
        files={"file": ("a.wav", b"RIFF", "audio/wav")},
    )

    assert response.json()["text"] == "hello"
    sent = network.requests[-1].content
    assert b'name="language"' in sent
    assert b"RIFF" in sent


def test_speech_needs_a_tts_role(client: testclient.TestClient) -> None:
    _bind(client, "notes.voice", "whisper-ct2")

    response = client.post(
        "/v1/audio/speech", json={"model": "notes.voice", "input": "hi"}
    )

    assert response.json()["code"] == "capability_mismatch"


def test_list_models_lists_bound_roles(client: testclient.TestClient) -> None:
    client.put("/roles/chat.default", json={"variant": "tiny-q4"})

    body = client.get("/v1/models").json()

    assert body["object"] == "list"
    assert body["data"] == [
        {
            "id": "chat.default",
            "object": "model",
            "owned_by": "bloom",
            "capability": "chat",
        }
    ]


@pytest.fixture
def toolless(catalog_dir: pathlib.Path) -> None:
    """Takes the `tools` feature from tiny-chat; ask for it before client."""
    models = [
        {**model, "features": []} if model["id"] == "tiny-chat" else model
        for model in conftest.CATALOG["models"]
    ]
    catalog = {**conftest.CATALOG, "models": models}
    (catalog_dir / "test.yaml").write_text(json.dumps(catalog))


def test_tools_need_a_model_with_the_tools_feature(
    toolless: None,
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
) -> None:
    _bind(client, "chat.default", "tiny-q4")
    refused = client.post(
        "/v1/chat/completions", json={**_CHAT, "tools": _TOOLS}
    )
    plain = client.post("/v1/chat/completions", json=_CHAT)

    assert refused.status_code == 400
    assert refused.json()["code"] == "tools_unsupported"
    assert plain.status_code == 200


def test_tools_reach_a_model_with_the_tools_feature(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    _bind(client, "chat.default", "tiny-q4")
    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "tools": _TOOLS}
    )

    assert response.status_code == 200
    assert json.loads(network.requests[-1].content)["tools"] == _TOOLS
