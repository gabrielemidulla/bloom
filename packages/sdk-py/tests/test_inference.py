"""Tests of model calls through core's inference gateway."""

import json

import httpx
import pytest

import bloom_sdk
from bloom_sdk import inference
from bloom_sdk import testing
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


async def test_chat_deltas_say_first_that_the_model_loads(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    loading = {
        "model": "Qwen4",
        "notes": [{"code": "reloaded", "message": "Loading again."}],
    }
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: testing.chat_stream_reply(["Hi"], loading=loading),
    )

    deltas = [d async for d in module.models.chat_deltas("writer", "Hi")]
    pieces = [p async for p in module.models.chat_stream("writer", "Hi")]

    assert deltas == [{"loading": loading}, {"content": "Hi"}]
    assert pieces == ["Hi"]


async def test_chat_deltas_ask_to_be_told_for_whom(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: testing.chat_stream_reply(["Hi"]),
    )
    user = bloom_sdk.UserInfo("u-1", "Bob", "b@x", "member", "token-1")

    options = {"stream_options": {"include_usage": True}}
    [_ async for _ in module.models.chat_deltas("writer", "Hi", **options)]
    [_ async for _ in module.models.chat_deltas("writer", "Hi", user=user)]

    sent = [json.loads(request.content) for request in core.requests]
    assert [body["stream_options"] for body in sent] == [
        {"include_usage": True, "include_loading": True},
        {"include_loading": True},
    ]
    # Core names the model that took the memory only to who may see it.
    assert "x-bloom-delegation" not in core.requests[0].headers
    assert core.requests[1].headers["x-bloom-delegation"] == "token-1"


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


def _broken(*chunks: str) -> httpx.Response:
    return httpx.Response(
        200,
        content="\n\n".join(chunks).encode(),
        headers={"content-type": "text/event-stream"},
    )


async def test_a_stream_that_fails_midway_raises_after_what_came(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: _broken(
            'data: {"choices":[{"delta":{"content":"Hel"}}]}',
            'data: {"error":{"code":"provider_unreachable",'
            '"message":"Cloud stopped answering midway."}}',
        ),
    )
    pieces = []

    with pytest.raises(bloom_sdk.BloomError) as error:
        async for piece in module.models.chat_stream("writer", "Hi"):
            pieces.append(piece)

    assert pieces == ["Hel"]
    assert error.value.code == "provider_unreachable"
    assert str(error.value) == "Cloud stopped answering midway."


async def test_a_stream_cut_without_done_is_not_an_answer(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: _broken(
            'data: {"choices":[{"delta":{"content":"Hel"}}]}'
        ),
    )

    with pytest.raises(bloom_sdk.BloomError) as error:
        async for _ in module.models.chat_stream("writer", "Hi"):
            pass

    assert error.value.code == "stream_incomplete"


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


async def test_thinking_is_sent_as_bloom_field(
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
    assert bodies[0]["thinking"] is False
    assert bodies[0]["chat_template_kwargs"] == {"tone": "dry"}
    assert bodies[1]["thinking"] is True
    assert "chat_template_kwargs" not in bodies[1]
    assert "thinking" not in bodies[2]


async def test_generate_image_streams_progress_and_returns_the_picture(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/images/generations",
        lambda request: testing.image_reply(b"PNG", seed=5, size="768x512"),
    )
    heard = []

    async def on_progress(fraction: float) -> None:
        heard.append(fraction)

    image = await module.models.generate_image(
        "painter", "a fox", size="768x512", seed=5, on_progress=on_progress
    )

    assert (image.data, image.seed, image.width, image.height) == (
        b"PNG",
        5,
        768,
        512,
    )
    assert (image.model, image.media_type) == ("sdxs-512", "image/png")
    assert heard == [0.5]
    assert conftest.json_body(core.requests[0]) == {
        "model": "painter",
        "prompt": "a fox",
        "size": "768x512",
        "seed": 5,
        "stream": True,
    }


async def test_generate_image_asks_for_previews_and_hands_them_on(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/images/generations",
        lambda request: testing.image_reply(previews=[(1, 3, 4), (2, 1, 2)]),
    )
    seen: list[inference.ImagePreview] = []

    async def on_preview(preview: inference.ImagePreview) -> None:
        seen.append(preview)

    await module.models.generate_image(
        "painter", "a fox", on_preview=on_preview
    )

    assert seen == [
        inference.ImagePreview(testing.PREVIEW, 1, 3, 4),
        inference.ImagePreview(testing.PREVIEW, 2, 1, 2),
    ]
    assert seen[0].media_type == "image/webp"
    assert conftest.json_body(core.requests[0])["previews"] is True


async def test_an_on_preview_that_raises_never_stops_the_picture(
    module: bloom_sdk.Module[conftest.Settings],
    core: conftest.FakeCore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    core.on(
        "POST",
        "/inference/v1/images/generations",
        lambda request: testing.image_reply(previews=[(1, 1, 2), (1, 2, 2)]),
    )
    calls: list[int] = []

    def on_preview(preview: inference.ImagePreview) -> None:
        calls.append(preview.step)
        raise RuntimeError("the page went away")

    image = await module.models.generate_image(
        "painter", "a fox", on_preview=on_preview
    )

    assert image.seed == 1
    # Called no more once it raised, and said once.
    assert calls == [1]
    assert [r.levelname for r in caplog.records] == ["ERROR"]


async def test_previews_sent_unasked_are_left_alone(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/images/graph",
        lambda request: testing.image_reply(previews=[(1, 1, 1)]),
    )

    image = await module.models.generate_image_graph("painter", {})

    assert image.seed == 1
    assert "previews" not in conftest.json_body(core.requests[0])


async def test_generate_image_sends_every_setting_and_says_what_was_used(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/images/generations",
        lambda request: testing.image_reply(
            variant="sdxs-512-q8", cfg_scale=2.5, sampler="euler", strength=0.5
        ),
    )

    image = await module.models.generate_image(
        "painter",
        "a fox",
        steps=3,
        cfg_scale=2.5,
        guidance=4,
        negative_prompt="blur",
        sampler="euler",
        scheduler="karras",
        init_image=b"start",
        strength=0.5,
        mask_image=b"mask",
        ref_images=[b"one", b"two"],
        loras={"paper-cut": 0.8},
    )

    assert (image.variant, image.cfg_scale, image.sampler) == (
        "sdxs-512-q8",
        2.5,
        "euler",
    )
    assert (image.guidance, image.scheduler, image.strength) == (
        None,
        None,
        0.5,
    )
    sent = conftest.json_body(core.requests[0])
    assert {k: v for k, v in sent.items() if k not in {"model", "prompt"}} == {
        "size": "auto",
        "stream": True,
        "steps": 3,
        "cfg_scale": 2.5,
        "guidance": 4,
        "negative_prompt": "blur",
        "sampler": "euler",
        "scheduler": "karras",
        "init_image": "c3RhcnQ=",
        "strength": 0.5,
        "mask_image": "bWFzaw==",
        "ref_images": ["b25l", "dHdv"],
        "loras": [{"id": "paper-cut", "strength": 0.8}],
    }


async def test_image_says_what_the_slot_model_can_do(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    image = {"size": 512, "steps": 4, "max_steps": 8}
    slot = {
        "slot": "painter",
        "model": "sdxs-512",
        "model_name": "SDXS",
        "variant": "sdxs-512-q8",
        "image": image,
    }
    # A worker draws the second; its model is told apart by the worker.
    worker = {
        **slot,
        "slot": "sketcher",
        "model": None,
        "variant": "gpu:sdxs-512-q8",
        "remote": {"provider_name": "GPU box"},
    }
    core.on(
        "GET",
        "/module/models",
        lambda _: httpx.Response(200, json={"slots": [slot, worker]}),
    )

    assert await module.models.image("painter") == {
        **image,
        "model": "sdxs-512",
        "model_name": "SDXS",
        "variant": "sdxs-512-q8",
        "provider": None,
    }
    assert (await module.models.image("sketcher"))["provider"] == "GPU box"
    assert await module.models.image("writer") is None


async def test_loras_lists_what_the_slot_model_can_take(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    found = {
        "family": "sdxl",
        "family_name": "SDXL",
        "supported": True,
        "why_not": None,
        "loras": [{"id": "paper-cut", "name": "Paper Cut"}],
    }
    core.on(
        "GET",
        "/module/models/painter/loras",
        lambda _: httpx.Response(200, json=found),
    )

    assert await module.models.loras("painter") == found


async def test_generate_image_raises_problems_and_stream_errors(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/images/generations",
        lambda request: testing.problem(409, "model_not_downloaded", "Get it."),
    )
    with pytest.raises(bloom_sdk.BloomError) as refused:
        await module.models.generate_image("painter", "a fox")

    core.on(
        "POST",
        "/inference/v1/images/generations",
        lambda request: httpx.Response(
            200,
            content=b'data: {"type": "error", "code": "generation_failed", '
            b'"detail": "Out of memory."}\n\n',
            headers={"content-type": "text/event-stream"},
        ),
    )
    with pytest.raises(bloom_sdk.BloomError) as failed:
        await module.models.generate_image("painter", "a fox")

    assert (refused.value.status, refused.value.code) == (
        409,
        "model_not_downloaded",
    )
    assert (failed.value.code, str(failed.value)) == (
        "generation_failed",
        "Out of memory.",
    )


async def test_generate_image_graph_sends_the_nodes_and_returns_the_picture(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/images/graph",
        lambda request: testing.image_reply(b"PNG", seed=9, size="512x512"),
    )
    heard = []
    nodes = {
        "start": {"type": "sd.vae_encode", "inputs": {"pixels": b"start"}},
        "decode": {
            "type": "sd.vae_decode",
            "inputs": {"samples": {"from": "sampler", "output": "latent"}},
        },
    }

    image = await module.models.generate_image_graph(
        "painter", nodes, on_progress=heard.append
    )

    assert (image.data, image.seed) == (b"PNG", 9)
    assert heard == [0.5]
    assert conftest.json_body(core.requests[0]) == {
        "model": "painter",
        "nodes": {
            "start": {
                "type": "sd.vae_encode",
                "inputs": {"pixels": "c3RhcnQ="},
            },
            "decode": nodes["decode"],
        },
        "stream": True,
    }


async def test_generate_image_graph_says_which_node_was_refused(
    module: bloom_sdk.Module[conftest.Settings], core: conftest.FakeCore
) -> None:
    core.on(
        "POST",
        "/inference/v1/images/graph",
        lambda request: testing.problem(
            400, "not_expressible", "Put a VAE Decode between them.", "again"
        ),
    )

    with pytest.raises(bloom_sdk.BloomError) as refused:
        await module.models.generate_image_graph("painter", {})

    assert (refused.value.code, refused.value.node) == (
        "not_expressible",
        "again",
    )
    assert str(refused.value) == "Put a VAE Decode between them."
