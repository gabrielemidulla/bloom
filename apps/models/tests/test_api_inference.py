"""Tests of the OpenAI-compatible inference endpoints."""

import json
import pathlib

from fastapi import testclient
import pytest

from tests import conftest

_TOOLS = [{"type": "function", "function": {"name": "f"}}]
_CHAT = {
    "model": "chat.default",
    "messages": [{"role": "user", "content": "Hi"}],
}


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


def test_speech_proxies_audio(client: testclient.TestClient) -> None:
    client.put(
        "/roles/notes.voice",
        json={
            "external": {
                "base_url": "http://engine/whisper-ct2/v1",
                "model": "kokoro",
            },
            "capability": "tts",
        },
    )

    response = client.post(
        "/v1/audio/speech", json={"model": "notes.voice", "input": "hi"}
    )

    assert response.headers["content-type"] == "audio/wav"
    assert response.content.startswith(b"RIFF")


def test_external_role_forwards_model_and_key(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    client.put(
        "/roles/notes.cloud",
        json={
            "external": {
                "base_url": "https://upstream.test/v1",
                "model": "gpt-x",
                "api_key": "up-key",
            },
            "capability": "chat",
        },
    )

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.json() == {"upstream_model": "gpt-x"}
    assert network.requests[-1].headers["authorization"] == "Bearer up-key"


def test_external_role_gets_no_thinking_field(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    client.put(
        "/roles/notes.cloud",
        json={
            "external": {
                "base_url": "https://upstream.test/v1",
                "model": "gpt-x",
                "api_key": "up-key",
            },
            "capability": "chat",
        },
    )

    client.post(
        "/v1/chat/completions",
        json={**_CHAT, "model": "notes.cloud", "thinking": True},
    )

    sent = json.loads(network.requests[-1].content)
    assert "thinking" not in sent
    assert "chat_template_kwargs" not in sent


def test_external_role_with_bad_key_fails_fast(
    client: testclient.TestClient,
) -> None:
    client.put(
        "/roles/notes.cloud",
        json={
            "external": {"base_url": "https://upstream.test/v1", "model": "m"},
            "capability": "chat",
        },
    )

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.cloud"}
    )

    assert response.status_code == 503
    assert "refused the API key" in response.json()["detail"]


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
