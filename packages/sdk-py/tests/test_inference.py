"""Tests of model calls through core's inference gateway."""

import httpx
import pytest

import bloom_sdk
from tests import conftest


def _chat(request: httpx.Request) -> httpx.Response:
    body = conftest.json_body(request)
    if body.get("stream"):
        chunks = [
            'data: {"choices":[{"delta":{"role":"assistant"}}]}',
            'data: {"choices":[{"delta":{"content":"Hel"}}]}',
            'data: {"choices":[{"delta":{"content":"lo"}}]}',
            "data: [DONE]",
        ]
        return httpx.Response(
            200,
            content="\n\n".join(chunks).encode(),
            headers={"content-type": "text/event-stream"},
        )
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": f"to {body['model']}"}}]},
    )


async def test_chat_sends_slot_and_returns_text(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on("POST", "/inference/v1/chat/completions", _chat)

    answer = await module.models.chat("writer", "Hi", temperature=0.2)

    assert answer == "to writer"
    assert conftest.json_body(core.requests[0]) == {
        "model": "writer",
        "messages": [{"role": "user", "content": "Hi"}],
        "temperature": 0.2,
    }


async def test_chat_stream_yields_text(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on("POST", "/inference/v1/chat/completions", _chat)

    pieces = [
        piece
        async for piece in module.models.chat_stream(
            "writer", [{"role": "user", "content": "Hi"}]
        )
    ]

    assert pieces == ["Hel", "lo"]


async def test_chat_stream_raises_on_error(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: httpx.Response(
            400, json={"detail": "Unknown slot.", "code": "unknown_slot"}
        ),
    )

    with pytest.raises(bloom_sdk.BloomError) as error:
        async for _ in module.models.chat_stream("nope", "Hi"):
            pass

    assert error.value.status == httpx.codes.BAD_REQUEST
    assert error.value.code == "unknown_slot"


async def test_embed_returns_vectors_in_order(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/embeddings",
        lambda request: httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ]
            },
        ),
    )

    vectors = await module.models.embed("index", ["a", "b"])

    assert vectors == [[1.0, 0.0], [0.0, 1.0]]


async def test_transcribe_sends_multipart(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/audio/transcriptions",
        lambda request: httpx.Response(200, json={"text": "hello"}),
    )

    text = await module.models.transcribe("ears", b"RIFF", language="en")

    body = core.requests[0].content
    assert text == "hello"
    assert b'name="model"\r\n\r\nears' in body
    assert b'name="language"\r\n\r\nen' in body
    assert b'filename="audio.wav"' in body


async def test_speak_returns_audio(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/audio/speech",
        lambda request: httpx.Response(200, content=b"ID3"),
    )

    audio = await module.models.speak("voice", "Hi", voice="af")

    assert audio == b"ID3"
    assert conftest.json_body(core.requests[0]) == {
        "model": "voice",
        "input": "Hi",
        "voice": "af",
    }


def test_openai_client_settings(
    module: bloom_sdk.Module[conftest.Settings],
) -> None:
    assert module.models.base_url == "http://core/api/v1/inference/v1"
    assert module.models.api_key == "module-token"


async def test_thinking_switches_the_chat_template(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on("POST", "/inference/v1/chat/completions", _chat)

    await module.models.chat(
        "writer",
        "Hi",
        thinking=False,
        chat_template_kwargs={"tone": "dry"},
    )
    pieces = module.models.chat_stream("writer", "Hi", thinking=True)
    _ = [piece async for piece in pieces]
    await module.models.chat("writer", "Hi")

    bodies = [conftest.json_body(request) for request in core.requests]
    assert bodies[0]["chat_template_kwargs"] == {
        "tone": "dry",
        "enable_thinking": False,
    }
    assert bodies[1]["chat_template_kwargs"] == {"enable_thinking": True}
    assert "chat_template_kwargs" not in bodies[2]
