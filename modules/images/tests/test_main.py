"""Tests of the Images module's API and tool."""

import asyncio
import base64
from collections.abc import AsyncIterator
import http
import io
import json
import threading
import time

import bloom_sdk
from bloom_sdk import testing
from fastapi import testclient
import httpx
from PIL import Image

_GENERATE = "/inference/v1/images/generations"
_PART = 0.4
_PREVIEW_SIDE = 384
_OTHER = testing.headers(
    bloom_sdk.UserInfo("u-2", "Grace Hopper", "grace@example.com", "member")
)


def _png(width: int = 768, height: int = 512) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "teal").save(out, format="PNG")
    return out.getvalue()


def _painter(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    return testing.image_reply(
        _png(), seed=body.get("seed", 42), size="768x512", steps=4
    )


def _create(client: testclient.TestClient, **fields: object) -> dict:
    response = client.post(
        "/generations", json={"prompt": "A fox in snow", **fields}
    )
    assert response.status_code == http.HTTPStatus.ACCEPTED, response.text
    return response.json()


def _settled(client: testclient.TestClient, generation_id: str) -> dict:
    """Polls a generation until the module is done drawing it."""
    for _ in range(200):
        generation = client.get(f"/generations/{generation_id}").json()
        if generation["status"] != "generating":
            return generation
        time.sleep(0.01)
    raise AssertionError(f"{generation_id} is still generating.")


def test_a_prompt_becomes_a_picture(core: testing.FakeCore) -> None:
    core.on("POST", _GENERATE, _painter)
    with core.client() as client:
        created = _create(client, aspect="landscape", seed=7)
        generation = _settled(client, created["id"])
        listed = client.get("/generations").json()
        image = client.get(f"/generations/{created['id']}/image")
        thumbnail = client.get(f"/generations/{created['id']}/thumbnail")

    assert (created["status"], created["progress"]) == ("generating", 0)
    assert generation["status"] == "ready"
    assert generation["progress"] == 1
    assert (generation["width"], generation["height"]) == (768, 512)
    assert (generation["seed"], generation["steps"]) == (7, 4)
    assert generation["model"] == "sdxs-512"
    assert generation["error"] is None
    assert [g["id"] for g in listed] == [created["id"]]
    assert image.content == _png()
    assert image.headers["content-type"] == "image/png"
    assert "a-fox-in-snow-7.png" in image.headers["content-disposition"]
    assert thumbnail.headers["content-type"] == "image/webp"
    assert json.loads(core.requests[0].content) == {
        "model": "painter",
        "prompt": "A fox in snow",
        "size": "2048x1536",
        "seed": 7,
        "stream": True,
    }


def test_progress_is_reported_while_drawing(core: testing.FakeCore) -> None:
    release = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        progress = {"type": "image_generation.progress", "progress": _PART}

        async def chunks() -> AsyncIterator[bytes]:
            yield f"data: {json.dumps(progress)}\n\n".encode()
            await asyncio.to_thread(release.wait, 5)
            yield _painter(request).content

        return httpx.Response(
            200,
            content=chunks(),
            headers={"content-type": "text/event-stream"},
        )

    core.on("POST", _GENERATE, slow)
    with core.client() as client:
        created = _create(client)
        for _ in range(200):
            seen = client.get(f"/generations/{created['id']}").json()
            if seen["progress"]:
                break
            time.sleep(0.01)
        release.set()
        _settled(client, created["id"])

    assert seen["status"] == "generating"
    assert seen["progress"] == _PART


def test_a_model_problem_is_kept_with_the_generation(
    core: testing.FakeCore,
) -> None:
    core.on(
        "POST",
        _GENERATE,
        lambda _: testing.problem(
            409, "model_not_downloaded", "SDXS 512 is not downloaded yet."
        ),
    )
    with core.client() as client:
        generation = _settled(client, _create(client)["id"])
        image = client.get(f"/generations/{generation['id']}/image")

    assert generation["status"] == "failed"
    assert generation["error"] == {
        "code": "model_not_downloaded",
        "detail": "SDXS 512 is not downloaded yet.",
    }
    assert image.status_code == http.HTTPStatus.CONFLICT
    assert image.json()["code"] == "generation_not_ready"


def test_a_prompt_is_required(core: testing.FakeCore) -> None:
    with core.client() as client:
        response = client.post("/generations", json={"prompt": "  "})

    assert response.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT


def test_pictures_are_private_to_their_user(core: testing.FakeCore) -> None:
    core.on("POST", _GENERATE, _painter)
    with core.client() as client:
        generation = _settled(client, _create(client)["id"])
        path = f"/generations/{generation['id']}"
        theirs = client.get("/generations", headers=_OTHER).json()
        seen = client.get(path, headers=_OTHER)
        image = client.get(f"{path}/image", headers=_OTHER)
        deleted = client.delete(path, headers=_OTHER)
        still = client.get(path)

    assert theirs == []
    assert seen.status_code == http.HTTPStatus.NOT_FOUND
    assert seen.json()["code"] == "generation_not_found"
    assert image.status_code == http.HTTPStatus.NOT_FOUND
    assert deleted.status_code == http.HTTPStatus.NOT_FOUND
    assert still.json()["status"] == "ready"


def test_deleting_removes_the_picture_and_its_files(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GENERATE, _painter)
    with core.client() as client:
        generation = _settled(client, _create(client)["id"])
        deleted = client.delete(f"/generations/{generation['id']}")
        gone = client.get(f"/generations/{generation['id']}")

    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert gone.status_code == http.HTTPStatus.NOT_FOUND
    assert list((core.app.data_dir / "pictures").iterdir()) == []


def test_the_tool_draws_and_returns_a_preview(core: testing.FakeCore) -> None:
    core.on("POST", _GENERATE, _painter)
    with core.client() as client:
        response = client.post(
            "/_bloom/tools/generate_image",
            json={"prompt": "A fox in snow", "aspect": "wide"},
        )
        listed = client.get("/generations").json()

    result = response.json()
    preview = result.pop("preview")
    assert result == {
        "id": listed[0]["id"],
        "prompt": "A fox in snow",
        "seed": 42,
        "size": "768x512",
        "model": "sdxs-512",
    }
    assert preview["href"] == f"/m/images/g/{listed[0]['id']}"
    head, data = preview["image"].split(",")
    assert head == "data:image/webp;base64"
    assert len(preview["image"]) < 256 * 1024
    with Image.open(io.BytesIO(base64.b64decode(data))) as picture:
        assert max(picture.size) == _PREVIEW_SIDE
    assert json.loads(core.requests[0].content)["size"] == "2048x1152"


def test_the_tool_fails_with_the_models_problem(
    core: testing.FakeCore,
) -> None:
    core.on(
        "POST",
        _GENERATE,
        lambda _: testing.problem(429, "queue_full", "Busy. Retry in 5 s."),
    )
    with core.client() as client:
        response = client.post(
            "/_bloom/tools/generate_image", json={"prompt": "A fox"}
        )

    assert response.status_code == http.HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json()["code"] == "queue_full"
    assert response.json()["detail"] == "Busy. Retry in 5 s."
