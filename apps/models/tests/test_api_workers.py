"""Tests of Bloom workers: another model manager that draws for this one.

The worker is a second model manager running in this process, with its own
data directory, engine and network; this one reaches it at `worker.test`
through the fake network, so every request takes the real path both ways.
"""

import asyncio
import base64
from collections.abc import AsyncIterator, Callable, Iterator
import io
import json
import logging
import pathlib
import random
import struct
import zlib

from fastapi import testclient
import httpx
from PIL import Image
import pytest

from app import catalog
from app import config
from app import main
from app import providers
from app import runtime
from app import state
from tests import conftest

_URL = "https://worker.test"
_ROLE = "images.painter"
_VARIANT = "worker:painter-q4"
_IMAGE = {"model": _ROLE, "prompt": "a fox", "seed": 3}
# What a request to the worker carries that it reads.
_PASSED = (
    "authorization",
    "content-type",
    "x-bloom-variant",
    "x-bloom-api",
    "x-bloom-unnamed",
)
_PROGRESS = b'data: {"type": "image_generation.progress", "progress": 0.5}\n\n'


class _Worker:
    """A second model manager, with what a test sees of it.

    Attributes:
        client: Its API, without core's token.
        engine: Its engine, which draws.
        sent: Every request this Bloom sent it.
        down: Whether it cannot be reached.
        rotated: Whether its token changed since it was added.
        older: Whether it is of the release before previews: its catalog
            says nothing of them, and it refuses a request that asks.
    """

    def __init__(self, client: testclient.TestClient, engine: object) -> None:
        self.client = client
        self.engine = engine
        self.sent: list[httpx.Request] = []
        self.down = False
        self.rotated = False
        self.older = False

    def __call__(self, request: httpx.Request) -> httpx.Response | None:
        if request.url.host != "worker.test":
            return None
        if self.down:
            raise httpx.ConnectError("connection refused")
        self.sent.append(request)
        headers = {
            key: value
            for key, value in request.headers.items()
            if key in _PASSED
        }
        if self.rotated:
            headers["authorization"] = "Bearer the-old-token"
        if self.older and "previews" in json.loads(request.content or "{}"):
            return httpx.Response(422, json={"detail": "extra_forbidden"})
        reply = self.client.request(
            request.method,
            request.url.path,
            params=request.url.params,
            headers=headers,
            content=request.content,
        )
        content = reply.content
        if self.older and request.url.path == "/catalog":
            said = json.loads(content)
            del said["previews"]
            content = json.dumps(said).encode()
        kept = ("content-type", "retry-after")
        return httpx.Response(
            reply.status_code,
            headers={k: v for k, v in reply.headers.items() if k in kept},
            content=content,
        )


@pytest.fixture
def worker(
    client: testclient.TestClient,
    catalog_dir: pathlib.Path,
    tmp_path: pathlib.Path,
    machine: object,
    network: conftest.FakeNetwork,
) -> Iterator[_Worker]:
    """A worker with the painter downloaded, at `worker.test`."""
    del client  # This Bloom runs first: the worker shares its settings.
    engine = conftest.FakeEngine()

    def make_runtime(settings: config.Settings) -> runtime.Runtime:
        own = settings.model_copy(update={"data_dir": tmp_path / "worker"})
        return runtime.Runtime(
            own,
            catalog.load([catalog_dir]),
            machine,
            engines={"llamacpp": engine, "speech": engine, "sdcpp": engine},
            transport=httpx.MockTransport(conftest.FakeNetwork()),
            usage=conftest.quiet_usage(machine),
        )

    app = main.create_app(make_runtime)
    with testclient.TestClient(app) as worker_client:
        found = _Worker(worker_client, engine)
        auth = {"Authorization": f"Bearer {conftest.TOKEN}"}
        worker_client.headers.update(auth)
        assert conftest.download(worker_client, "painter-q4")["status"] == (
            "completed"
        )
        worker_client.headers.pop("Authorization")
        network.sources = found
        yield found


def _add(client: testclient.TestClient, **extra: object) -> dict:
    return client.post(
        "/providers",
        json={
            "kind": "bloom",
            "name": "Worker",
            "base_url": _URL,
            "api_key": conftest.TOKEN,
            **extra,
        },
    )


def _bound(client: testclient.TestClient) -> None:
    assert _add(client).status_code == 201
    response = client.put(
        "/providers/worker/models", json={"models": [{"model": "painter-q4"}]}
    )
    assert response.status_code == 200, response.text
    response = client.put(f"/roles/{_ROLE}", json={"variant": _VARIANT})
    assert response.status_code == 200, response.text


def _events(response: httpx.Response) -> list[dict]:
    return [
        json.loads(line.removeprefix("data: "))
        for line in response.iter_lines()
        if line
    ]


def test_a_worker_offers_its_downloaded_image_models(
    client: testclient.TestClient, worker: _Worker
) -> None:
    response = _add(client)

    body = response.json()
    assert response.status_code == 201, response.text
    assert body["provider"]["kind"] == "bloom"
    assert body["provider"]["has_key"] is True
    [offered] = body["available"]
    assert offered["variant"] == _VARIANT
    assert offered["capability"] == "image"
    assert offered["name"] == "Painter"
    assert offered["image"]["max_steps"] == 8
    assert offered["image"]["model_sampling"] == "sd3"
    assert conftest.TOKEN not in client.get("/providers").text
    assert worker.sent[0].url.path == "/catalog"


def test_a_worker_with_nothing_downloaded_offers_nothing(
    client: testclient.TestClient, worker: _Worker
) -> None:
    worker.client.headers["Authorization"] = f"Bearer {conftest.TOKEN}"
    worker.client.delete("/storage/painter-q4")

    assert _add(client).json()["available"] == []


def test_a_wrong_token_saves_nothing(
    client: testclient.TestClient, worker: _Worker
) -> None:
    response = _add(client, api_key="not-the-token")

    assert response.status_code == 502
    assert response.json()["code"] == "provider_key_rejected"
    assert "not-the-token" not in response.text
    assert client.get("/providers").json() == []


def _answering(body: object) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        del request  # Unused.
        return httpx.Response(200, json=body)

    return answer


def test_a_server_that_is_not_bloom_is_refused(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    network.sources = _answering({"data": []})

    response = _add(client)

    assert response.status_code == 502
    assert response.json()["code"] == "not_a_worker"
    assert client.get("/providers").json() == []


def test_an_address_without_a_catalog_is_not_a_worker(
    client: testclient.TestClient,
) -> None:
    # The worker's own OpenAI address answers /v1/catalog with a 404.
    response = _add(client, base_url=f"{_URL}/v1")

    assert response.status_code == 502
    assert response.json()["code"] == "not_a_worker"


@pytest.mark.parametrize(
    ("api", "update"),
    [
        (None, "Update the worker"),
        (providers.API_VERSION - 1, "Update the worker"),
        (providers.API_VERSION + 1, "Update this Bloom"),
    ],
)
def test_a_worker_of_another_version_says_which_to_update(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    api: int | None,
    update: str,
) -> None:
    network.sources = _answering({"api": api, "models": [], "roles": {}})

    response = _add(client)

    assert response.status_code == 409
    assert response.json()["code"] == "worker_incompatible"
    assert update in response.json()["detail"]
    assert client.get("/providers").json() == []


def test_only_models_the_worker_has_are_offered(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _add(client)

    response = client.put(
        "/providers/worker/models", json={"models": [{"model": "tiny-q4"}]}
    )

    assert response.status_code == 404
    assert response.json()["code"] == "provider_model_not_found"


def test_a_bound_role_plans_the_workers_model(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)

    [role] = [r for r in client.get("/roles").json() if r["role"] == _ROLE]

    plan = role["plan"]
    assert role["capability"] == "image"
    assert plan["variant"] == _VARIANT
    assert plan["remote"]["capability"] == "image"
    assert plan["remote"]["family"] is None
    assert plan["remote"]["image"]["clip_skip"] == 12
    assert plan["device"] is None


def test_a_chat_role_takes_no_image_model_of_a_worker(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)

    response = client.put("/roles/chat.default", json={"variant": _VARIANT})

    assert response.status_code == 400
    assert response.json()["code"] == "capability_mismatch"


def test_the_worker_draws_for_a_bound_role(
    client: testclient.TestClient,
    worker: _Worker,
    engine: conftest.FakeEngine,
) -> None:
    _bound(client)

    response = client.post(
        "/v1/images/generations", json={**_IMAGE, "steps": 2}
    )

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["variant"] == _VARIANT
    assert body["model"] == "painter"
    assert body["steps"] == 2
    assert [d["seed"] for d in body["data"]] == [3]
    assert worker.engine.generations[0]["prompt"] == "a fox"
    assert worker.sent[-1].headers["x-bloom-variant"] == "painter-q4"
    assert engine.generations == []
    assert client.get("/loaded").json() == []


def test_the_workers_events_come_one_for_one(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)

    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as response:
        events = _events(response)

    assert response.headers["content-type"].startswith("text/event-stream")
    assert [e["type"] for e in events] == [
        "image_generation.progress",
        "image_generation.progress",
        "image_generation.completed",
    ]
    assert events[1]["stage"] == "sampling"
    assert events[2]["variant"] == _VARIANT
    assert events[2]["seed"] == 3


def test_the_workers_previews_come_through(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)
    body = {**_IMAGE, "stream": True, "previews": True}

    with client.stream("POST", "/v1/images/generations", json=body) as answer:
        events = _events(answer)

    assert [e["type"] for e in events] == [
        "image_generation.progress",
        "image_generation.progress",
        "image_generation.preview",
        "image_generation.completed",
    ]
    assert events[2]["pass"] == 1
    assert events[2]["output_format"] == "webp"
    assert json.loads(worker.sent[-1].content)["previews"] is True


@pytest.mark.parametrize("path", ["/v1/images/generations", "/v1/images/graph"])
def test_a_worker_of_the_release_before_draws_without_previews(
    client: testclient.TestClient, worker: _Worker, path: str
) -> None:
    worker.older = True
    _bound(client)
    body = (
        {**_IMAGE, "stream": True, "previews": True}
        if path.endswith("generations")
        else {**_graph(steps=2), "stream": True, "previews": True}
    )

    with client.stream("POST", path, json=body) as answer:
        events = _events(answer)

    assert events[-1]["type"] == "image_generation.completed"
    assert "image_generation.preview" not in {e["type"] for e in events}
    assert "previews" not in json.loads(worker.sent[-1].content)


def test_the_worker_draws_a_graph(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)
    graph = _graph(steps=2)

    response = client.post("/v1/images/graph", json=graph)

    assert response.status_code == 200, response.text
    assert response.json()["variant"] == _VARIANT
    assert worker.sent[-1].url.path == "/v1/images/graph"
    assert worker.engine.generations[0]["steps"] == 2


def test_the_workers_refusal_comes_in_its_own_words(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)

    response = client.post("/v1/images/graph", json=_graph(steps=50))

    problem = response.json()
    assert response.status_code == 400
    assert problem["code"] == "parameter_out_of_range"
    assert problem["node"] == "sampler"
    assert "Painter takes steps up to 8" in problem["detail"]
    assert worker.engine.generations == []


def test_a_request_the_schema_refuses_never_leaves(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)
    sent = len(worker.sent)

    response = client.post(
        "/v1/images/generations", json={**_IMAGE, "n": 9, "unknown": 1}
    )

    assert response.status_code == 422
    assert len(worker.sent) == sent


def test_a_local_only_role_is_never_sent_to_a_worker(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)
    sent = len(worker.sent)

    response = client.post(
        "/v1/images/generations",
        json=_IMAGE,
        headers={"X-Bloom-Local-Only": _ROLE},
    )

    assert response.status_code == 409
    assert response.json()["code"] == "slot_local_only"
    assert len(worker.sent) == sent


def test_an_unreachable_worker_is_marked(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)
    worker.down = True

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 502
    assert response.json()["code"] == "provider_unreachable"
    found = client.get("/providers/worker").json()
    assert found["status"] == "unreachable"
    assert "Check that the worker is running" in found["status_detail"]


@pytest.mark.parametrize(
    ("kind", "private", "check"),
    [
        (
            state.Kind.BLOOM,
            True,
            "Check that the worker is running and that this is still its "
            "address.",
        ),
        (
            state.Kind.BLOOM,
            False,
            "Check that the worker is running, that this is still its "
            "address, and this machine's internet connection.",
        ),
        (
            state.Kind.OPENAI_COMPATIBLE,
            True,
            "Check the base URL and this machine's internet connection; a "
            "server that starts from zero may need a minute.",
        ),
    ],
)
def test_an_unreachable_worker_is_told_as_a_worker(
    kind: state.Kind, private: bool, check: str
) -> None:
    provider = state.Provider(
        id="box",
        kind=kind,
        name="Box",
        base_url="https://box.test",
        private=private,
    )

    problem = providers.unreachable(provider, httpx.ConnectError("refused"))

    assert problem.problem.detail == (
        f"Box (box.test) could not be reached. {check}"
    )


def test_a_token_the_worker_no_longer_takes_is_marked(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)
    worker.rotated = True

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 502
    assert response.json()["code"] == "provider_key_rejected"
    assert client.get("/providers/worker").json()["status"] == "key_rejected"


def test_the_worker_draws_only_image_variants_of_its_catalog(
    worker: _Worker,
) -> None:
    auth = {"Authorization": f"Bearer {conftest.TOKEN}"}

    for variant in ("tiny-q4", "worker:painter-q4", "nowhere"):
        response = worker.client.post(
            "/v1/images/generations",
            json=_IMAGE,
            headers=auth
            | {
                "X-Bloom-Variant": variant,
                "X-Bloom-Api": str(providers.API_VERSION),
            },
        )
        assert response.status_code == 404, variant
        assert response.json()["code"] == "variant_not_found"


def test_a_workers_library_is_listed_through_it(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)

    response = client.get("/providers/worker/library/entries")

    assert response.status_code == 200, response.text
    assert response.json() == []
    assert worker.sent[-1].url.path == "/library/entries"


def test_only_a_worker_has_a_library(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    client.post(
        "/providers",
        json={
            "kind": "openai_compatible",
            "base_url": "https://upstream.test/v1",
            "api_key": conftest.UPSTREAM_KEY,
        },
    )

    response = client.get("/providers/your-server/library/entries")

    assert response.status_code == 400
    assert response.json()["code"] == "provider_has_no_library"


def test_a_request_of_another_version_is_refused_by_the_worker(
    worker: _Worker,
) -> None:
    auth = {"Authorization": f"Bearer {conftest.TOKEN}"}

    for api in (None, str(providers.API_VERSION + 1)):
        sent = auth | {"X-Bloom-Variant": "painter-q4"}
        if api:
            sent["X-Bloom-Api"] = api
        response = worker.client.post(
            "/v1/images/generations", json=_IMAGE, headers=sent
        )
        assert response.status_code == 409, api
        assert response.json()["code"] == "worker_incompatible"
    assert worker.engine.generations == []


class _Stream(httpx.AsyncByteStream):
    """A worker's streamed answer, which may break off."""

    def __init__(self, pieces: list[bytes], fail: bool = False) -> None:
        self._pieces = pieces
        self._fail = fail
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self._pieces:
            yield piece
            await asyncio.sleep(0)
        if self._fail:
            raise httpx.ReadError("connection reset")

    async def aclose(self) -> None:
        self.closed = True


def _drawing(
    worker: _Worker, answer: Callable[[], httpx.Response]
) -> Callable[[httpx.Request], httpx.Response | None]:
    """The worker, with `answer` for what it draws."""

    def source(request: httpx.Request) -> httpx.Response | None:
        if request.url.host == "worker.test" and request.url.path.startswith(
            "/v1/"
        ):
            worker.sent.append(request)
            return answer()
        return worker(request)

    return source


def _events_of(stream: _Stream) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=stream
    )


def test_a_stream_broken_midway_ends_with_an_error(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    stream = _Stream([_PROGRESS], fail=True)
    network.sources = _drawing(worker, _events_of(stream))

    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as response:
        events = _events(response)

    assert [e["type"] for e in events] == [
        "image_generation.progress",
        "error",
    ]
    assert events[1]["code"] == "provider_unreachable"
    assert "stopped answering midway" in events[1]["detail"]
    assert stream.closed


def test_an_event_bloom_does_not_know_ends_the_stream(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    stream = _Stream([_PROGRESS, b'data: {"type": "script"}\n\n', _PROGRESS])
    network.sources = _drawing(worker, _events_of(stream))

    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as response:
        events = _events(response)

    assert [e["type"] for e in events] == [
        "image_generation.progress",
        "error",
    ]
    assert events[1]["code"] == "provider_error"


def test_a_client_that_leaves_closes_the_workers_stream(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    stream = _Stream([_PROGRESS] * 1000)
    network.sources = _drawing(worker, _events_of(stream))
    body = json.dumps({**_IMAGE, "stream": True}).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/images/generations",
        "raw_path": b"/v1/images/generations",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"authorization", f"Bearer {conftest.TOKEN}".encode()),
            (b"content-type", b"application/json"),
        ],
        "client": ("test", 1),
        "server": ("test", 80),
    }

    async def leave_after_the_first_event() -> None:
        started = asyncio.Event()
        asked = 0

        async def receive() -> dict:
            nonlocal asked
            asked += 1
            if asked == 1:
                return {"type": "http.request", "body": body}
            await started.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict) -> None:
            if message["type"] == "http.response.body" and message["body"]:
                started.set()
                await asyncio.sleep(1)

        await client.app(scope, receive, send)

    client.portal.call(leave_after_the_first_event)

    assert stream.closed


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (
            lambda: httpx.Response(200, text="<html>", headers={}),
            "something other than pictures",
        ),
        (
            lambda: httpx.Response(
                200, json={"data": [{"b64_json": "aGVsbG8="}]}
            ),
            "something other than pictures",
        ),
        (
            lambda: httpx.Response(
                200,
                content=b" " * 200 * 2**20,
                headers={"content-type": "application/json"},
            ),
            "larger than",
        ),
        (
            lambda: httpx.Response(503, text="Bad gateway"),
            "Bad gateway",
        ),
        (
            lambda: httpx.Response(
                307, headers={"location": "https://elsewhere.test/v1"}
            ),
            "elsewhere.test",
        ),
    ],
    ids=["html", "not-images", "too-large", "5xx", "redirect"],
)
def test_an_answer_bloom_cannot_use_is_a_provider_error(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
    answer: Callable[[], httpx.Response],
    said: str,
) -> None:
    _bound(client)
    network.sources = _drawing(worker, answer)
    sent = len(worker.sent)

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 502, response.text
    assert response.json()["code"] == "provider_error"
    assert said in response.json()["detail"]
    assert len(worker.sent) == sent + 1


def _chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data)
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def _large_png() -> bytes:
    """A PNG larger than the painter draws (512 × 512)."""
    out = io.BytesIO()
    Image.new("L", (600, 600)).save(out, format="PNG")
    return out.getvalue()


# A PNG's header: width, height, bit depth, colour type and the rest.
_SMALL_HEADER = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize(
    ("picture", "said"),
    [
        (b"<script>alert(1)</script>", "no PNG"),
        (_large_png(), "600 × 600"),
        # A size where a header reader looks, in a chunk of another kind.
        (
            _SIGNATURE
            + _chunk(b"prVt", struct.pack(">II", 1, 1) + bytes(5))
            + _large_png()[8:],
            "600 × 600",
        ),
        # A small header, then the real one, which the decoder keeps.
        (_SIGNATURE + _SMALL_HEADER + _large_png()[8:], "600 × 600"),
    ],
    ids=["script", "large", "private-chunk", "second-header"],
)
def test_a_picture_bloom_could_not_have_drawn_is_refused(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
    picture: bytes,
    said: str,
) -> None:
    _bound(client)
    drawn = client.post("/v1/images/generations", json=_IMAGE).json()
    drawn["data"][0]["b64_json"] = base64.b64encode(picture).decode()
    network.sources = _drawing(worker, lambda: httpx.Response(200, json=drawn))

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 502
    assert response.json()["code"] == "provider_error"
    assert said in response.json()["detail"]


def _completed_with(client: testclient.TestClient, change: dict) -> list[bytes]:
    """The worker's stream of one picture, its completed event changed."""
    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as response:
        done = _events(response)[-1]
    return [f"data: {json.dumps({**done, **change})}\n\n".encode()]


@pytest.mark.parametrize(
    "change", [{"size": "big"}, {"seed": 2**63}], ids=["size", "seed"]
)
def test_a_completed_event_out_of_range_ends_the_stream(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
    change: dict,
) -> None:
    _bound(client)
    stream = _Stream(_completed_with(client, change))
    network.sources = _drawing(worker, _events_of(stream))

    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as response:
        events = _events(response)

    assert [e["code"] for e in events] == ["provider_error"]


def _webp(
    width: int, height: int, noise: bool = False, quality: int = 60
) -> str:
    if noise:
        pixels = random.Random(0).randbytes(width * height * 3)
        picture = Image.frombytes("RGB", (width, height), pixels)
    else:
        picture = Image.new("RGB", (width, height), "teal")
    out = io.BytesIO()
    picture.save(out, format="WEBP", quality=quality)
    return base64.b64encode(out.getvalue()).decode()


def _preview_event(sent: str, **change: object) -> bytes:
    event = {
        "type": "image_generation.preview",
        "index": 0,
        "pass": 1,
        "step": 1,
        "total_steps": 4,
        "b64_json": sent,
        "output_format": "webp",
    } | change
    return f"data: {json.dumps(event)}\n\n".encode()


def _truncated_webp() -> str:
    whole = base64.b64decode(_webp(64, 64, noise=True))
    # Its header and size whole, its pixels cut short.
    return base64.b64encode(whole[: len(whole) // 2]).decode()


@pytest.mark.parametrize(
    "change",
    [
        {"index": 1},
        {"pass": 3},
        {"step": 0},
        {"step": 5},
        {"total_steps": 10_001, "step": 1},
        {"b64_json": _truncated_webp()},
    ],
    ids=["index", "pass", "step0", "past", "schedule", "truncated"],
)
def test_a_preview_out_of_what_bloom_sends_ends_the_stream(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
    change: dict,
) -> None:
    _bound(client)
    stream = _Stream(
        [_preview_event(_webp(64, 64)), _preview_event(_webp(64, 64), **change)]
    )
    network.sources = _drawing(worker, _events_of(stream))
    body = {**_IMAGE, "stream": True, "previews": True}

    with client.stream("POST", "/v1/images/generations", json=body) as answer:
        events = _events(answer)

    assert [e["type"] for e in events] == ["image_generation.preview", "error"]


def test_a_preview_not_asked_for_ends_the_stream(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    stream = _Stream([_preview_event(_webp(64, 64))])
    network.sources = _drawing(worker, _events_of(stream))
    body = {**_IMAGE, "stream": True}

    with client.stream("POST", "/v1/images/generations", json=body) as answer:
        events = _events(answer)

    assert [e["type"] for e in events] == ["error"]
    assert "did not ask" in events[0]["detail"]


@pytest.mark.parametrize(
    "b64_json",
    [
        base64.b64encode(conftest.PNG).decode(),
        _webp(512, 128),
        # Within its sides, past its bytes.
        _webp(256, 256, noise=True, quality=100),
    ],
    ids=["png", "large", "heavy"],
)
def test_a_preview_bloom_could_not_have_made_ends_the_stream(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
    b64_json: str,
) -> None:
    _bound(client)
    stream = _Stream([_preview_event(_webp(64, 64)), _preview_event(b64_json)])
    network.sources = _drawing(worker, _events_of(stream))
    body = {**_IMAGE, "stream": True, "previews": True}

    with client.stream("POST", "/v1/images/generations", json=body) as answer:
        events = _events(answer)

    assert [e["type"] for e in events] == ["image_generation.preview", "error"]
    assert events[1]["code"] == "provider_error"


@pytest.mark.parametrize("previews", [True, False])
def test_previews_asked_for_have_room_beyond_the_pictures(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
    previews: bool,
) -> None:
    _bound(client)
    done = _completed_with(client, {})
    # More than the picture's own bound, within that of its previews.
    shown = [_preview_event(_webp(256, 256, noise=True))] * 100
    network.sources = _drawing(worker, _events_of(_Stream([*shown, *done])))
    body = {**_IMAGE, "stream": True, "previews": previews}

    with client.stream("POST", "/v1/images/generations", json=body) as answer:
        events = _events(answer)

    assert (events[-1]["type"] == "image_generation.completed") is previews


def test_a_streamed_picture_keeps_its_loras(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    # As the worker answers a picture drawn with a LoRA of its library.
    loras = [{"id": "watercolour", "strength": 0.7}]
    stream = _Stream(_completed_with(client, {"loras": loras}))
    network.sources = _drawing(worker, _events_of(stream))

    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as response:
        [event] = _events(response)

    assert event["type"] == "image_generation.completed"
    assert event["loras"] == loras
    assert event["variant"] == _VARIANT


def test_a_line_larger_than_a_picture_ends_the_stream(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    # Within the bound of four pictures, beyond that of one, in one line.
    pieces = [b"data: " + b" " * 2**20] * 4
    network.sources = _drawing(worker, _events_of(_Stream(pieces)))

    with client.stream(
        "POST",
        "/v1/images/generations",
        json={**_IMAGE, "stream": True, "n": 4},
    ) as response:
        events = _events(response)

    assert [e["code"] for e in events] == ["provider_error"]
    assert "more than its pictures can weigh" in events[0]["detail"]


def test_a_model_gone_from_the_worker_says_where_to_fetch_it(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)
    worker.client.delete(
        "/storage/painter-q4",
        headers={"Authorization": f"Bearer {conftest.TOKEN}"},
    )

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 409
    assert response.json()["code"] == "worker_model_missing"
    assert "Worker no longer has Painter" in response.json()["detail"]


_NO_LORA = (
    "Worker does not have the LoRA 'ink': it draws with LoRAs from its own "
    "library, not this Bloom's. Choose one Worker has, or ask its admin to "
    "add it to Worker's library."
)


@pytest.mark.parametrize(
    ("detail", "node"),
    [
        (
            "The library has no LoRA 'ink'. Choose one it has, or ask an "
            "admin to add it in Models › Find.",
            None,
        ),
        (
            "Load LoRA “style” names 'ink', which is not in the library. "
            "Choose a LoRA it has.",
            "style",
        ),
    ],
)
def test_a_lora_the_worker_lacks_is_its_library_to_add_to(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
    detail: str,
    node: str | None,
) -> None:
    _bound(client)
    refusal = {
        "type": "about:blank",
        "title": "LoRA not found",
        "status": 400,
        "code": "lora_not_found",
        "detail": detail,
        "node": node,
    }
    network.sources = _drawing(
        worker, lambda: httpx.Response(400, json=refusal)
    )

    response = client.post("/v1/images/generations", json=_IMAGE)

    problem = response.json()
    assert response.status_code == 400
    assert problem["code"] == "lora_not_found"
    assert problem["detail"] == _NO_LORA
    assert problem.get("node") == node


def test_an_engine_failure_names_the_workers_log(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    refusal = {
        "type": "about:blank",
        "title": "Engine error",
        "status": 502,
        "code": "engine_error",
        "detail": "The engine serving Painter failed to answer: gone. It may "
        "have crashed; see its log in the data directory.",
    }
    network.sources = _drawing(
        worker, lambda: httpx.Response(502, json=refusal)
    )

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.json()["code"] == "engine_error"
    assert response.json()["detail"].endswith(
        "see its log in Worker's data directory."
    )


def test_a_streamed_failure_is_told_as_the_workers(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    failed = {
        "type": "error",
        "code": "lora_not_found",
        "detail": "The library has no LoRA 'ink'. Choose one it has, or ask "
        "an admin to add it in Models › Find.",
    }
    stream = _Stream([_PROGRESS, f"data: {json.dumps(failed)}\n\n".encode()])
    network.sources = _drawing(worker, _events_of(stream))

    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as response:
        events = _events(response)

    assert events[-1] == {**failed, "detail": _NO_LORA}


def test_the_workers_token_is_cut_from_what_it_says(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)
    echo = {
        "type": "about:blank",
        "title": "Odd",
        "status": 400,
        "code": "odd",
        "detail": f"Your token {conftest.TOKEN} is odd.",
        "errors": [{"loc": ["body"], "message": conftest.TOKEN}],
    }
    network.sources = _drawing(worker, lambda: httpx.Response(400, json=echo))

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.json()["code"] == "odd"
    assert conftest.TOKEN not in response.text
    assert "[token]" in response.json()["detail"]


def test_a_worker_of_another_version_now_is_marked(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)

    def older(request: httpx.Request) -> httpx.Response | None:
        if request.url.host != "worker.test" or request.method != "POST":
            return worker(request)
        # A newer Bloom's request, with a setting this worker lacks.
        sent = {
            key: value
            for key, value in request.headers.items()
            if key != "content-length"
        }
        sent["x-bloom-api"] = str(providers.API_VERSION + 1)
        body = {**json.loads(request.content), "newer_setting": 1}
        return worker(
            httpx.Request("POST", request.url, headers=sent, json=body)
        )

    network.sources = older

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "worker_incompatible"
    assert "Update the worker" in response.json()["detail"]
    assert client.get("/providers/worker").json()["status"] == "incompatible"
    assert worker.sent[-1].headers["x-bloom-api"] == str(
        providers.API_VERSION + 1
    )


def test_a_refused_token_says_token(
    client: testclient.TestClient, worker: _Worker
) -> None:
    response = _add(client, api_key="not-the-token")

    assert response.json()["title"] == "Token refused"
    assert "BLOOM_MODELS_TOKEN" in response.json()["detail"]


def test_a_new_address_asks_for_the_token(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _add(client)

    response = client.patch(
        "/providers/worker", json={"base_url": "https://gpu.test"}
    )

    assert response.json()["code"] == "provider_key_required"
    assert response.json()["title"] == "Token required"
    assert "Worker's token again" in response.json()["detail"]


def test_removing_the_worker_unbinds_its_roles(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)

    assert client.delete("/providers/worker").status_code == 204

    roles = client.get("/roles").json()
    assert [r for r in roles if r["role"] == _ROLE] == []


def _catalog_changed(
    worker: _Worker, change: Callable[[dict], None]
) -> Callable[[httpx.Request], httpx.Response | None]:
    """The worker, its catalog changed by `change`."""

    def source(request: httpx.Request) -> httpx.Response | None:
        answer = worker(request)
        if answer is None or request.url.path != "/catalog":
            return answer
        body = answer.json()
        change(body)
        return httpx.Response(200, json=body)

    return source


def _painter_of(body: dict) -> dict:
    return next(m for m in body["models"] if m["id"] == "painter")


def test_a_test_takes_what_the_worker_says_now_and_keeps_the_rest(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)

    def update(body: dict) -> None:
        _painter_of(body)["family"] = "sdxl"
        _painter_of(body)["image"]["max_steps"] = 30

    network.sources = _catalog_changed(worker, update)

    assert client.post("/providers/worker/test").status_code == 200
    [model] = client.get("/providers/worker").json()["models"]
    assert model["family"] == "sdxl"
    assert model["image"]["max_steps"] == 30
    assert not model["missing"]

    worker.client.delete(
        "/storage/painter-q4",
        headers={"Authorization": f"Bearer {conftest.TOKEN}"},
    )
    response = client.post("/providers/worker/test")

    assert response.status_code == 200
    assert response.json()["available"] == []
    [kept] = client.get("/providers/worker").json()["models"]
    assert kept["model"] == "painter-q4"
    assert kept["missing"]

    worker.client.headers["Authorization"] = f"Bearer {conftest.TOKEN}"
    assert conftest.download(worker.client, "painter-q4")["status"] == (
        "completed"
    )
    worker.client.headers.pop("Authorization")
    assert client.post("/providers/worker/test").status_code == 200
    [back] = client.get("/providers/worker").json()["models"]
    assert not back["missing"]


def test_models_save_in_one_step_while_a_bound_one_is_gone(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    _bound(client)

    def regrown(body: dict) -> None:
        painter = _painter_of(body)
        painter["variants"] = [{**painter["variants"][0], "id": "painter-q8"}]

    network.sources = _catalog_changed(worker, regrown)

    response = client.put(
        "/providers/worker/models",
        json={"models": [{"model": "painter-q4"}, {"model": "painter-q8"}]},
    )

    assert response.status_code == 200, response.text
    assert [(m["model"], m["missing"]) for m in response.json()["models"]] == [
        ("painter-q4", True),
        ("painter-q8", False),
    ]


def test_two_builds_of_a_model_are_told_apart(
    client: testclient.TestClient,
    worker: _Worker,
    network: conftest.FakeNetwork,
) -> None:
    def two(body: dict) -> None:
        painter = _painter_of(body)
        first = painter["variants"][0]
        painter["variants"] = [first, {**first, "id": "painter-q8_0"}]

    network.sources = _catalog_changed(worker, two)

    offered = _add(client).json()["available"]

    assert [m["name"] for m in offered] == ["Painter · q4", "Painter · q8_0"]


def test_a_module_slot_takes_no_model_of_another_capability(
    client: testclient.TestClient, worker: _Worker
) -> None:
    _bound(client)
    response = client.put(
        "/roles/assistant.chat",
        json={"variant": _VARIANT, "origin": "admin"},
    )
    assert response.status_code == 200, response.text

    plan = client.post(
        "/plan",
        json={
            "slots": [
                {"role": "assistant.chat", "capability": "chat", "tiers": []}
            ]
        },
    )

    assert plan.status_code == 200, plan.text
    [slot] = plan.json()["slots"]
    assert slot["status"] == "unsatisfied"
    assert "needs a chat model" in slot["reason"]


def test_the_catalog_says_its_version(client: testclient.TestClient) -> None:
    assert client.get("/catalog").json()["api"] == providers.API_VERSION


def _runtime(
    catalog_dir: pathlib.Path, data_dir: pathlib.Path, pull: str
) -> runtime.Runtime:
    settings = config.Settings(
        token="t",
        data_dir=data_dir,
        catalog_dir=catalog_dir,
        hf_endpoint=conftest.HF,
        _env_file=None,
        pull=pull,
    )
    machine = conftest.make_hardware()
    return runtime.Runtime(
        settings,
        catalog.load([catalog_dir]),
        machine,
        engines={"llamacpp": conftest.FakeEngine()},
        transport=httpx.MockTransport(conftest.FakeNetwork()),
        usage=conftest.quiet_usage(machine),
    )


def test_pull_downloads_the_variants_named_at_start(
    catalog_dir: pathlib.Path, data_dir: pathlib.Path
) -> None:
    async def start() -> tuple[list[str], int]:
        rt = _runtime(catalog_dir, data_dir, "painter-q4, tiny-q4")
        await rt.start()
        try:
            for _ in range(200):
                if all(d.status != "running" for d in rt.downloader.list()):
                    break
                await asyncio.sleep(0.01)
            fetched = sorted(
                d.variant
                for d in rt.downloader.list()
                if d.status == "completed"
            )
            pulled = [rt.catalog.variant(v) for v in ("painter-q4", "tiny-q4")]
            missing = sum(rt.store.missing_bytes(v[1]) for v in pulled if v)
            return fetched, missing
        finally:
            await rt.close()

    assert asyncio.run(start()) == (["painter-q4", "tiny-q4"], 0)
    # Again, with all present: nothing to fetch.
    assert asyncio.run(start()) == ([], 0)


def _start(monkeypatch: pytest.MonkeyPatch, rt: runtime.Runtime) -> None:
    """Starts and stops the service's lifespan, as uvicorn does, on `rt`."""
    monkeypatch.setenv("BLOOM_MODELS_TOKEN", "t")
    monkeypatch.setenv("BLOOM_MODELS_DATA_DIR", str(rt.settings.data_dir))
    config.get_settings.cache_clear()
    app = main.create_app(lambda settings: rt)

    async def run() -> None:
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(run())


def test_pull_of_an_unknown_variant_stops_the_start_in_words(
    catalog_dir: pathlib.Path,
    data_dir: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rt = _runtime(catalog_dir, data_dir, "painter-q4,nope")

    with pytest.raises(SystemExit):
        _start(monkeypatch, rt)

    [said] = [r for r in caplog.records if r.levelno == logging.CRITICAL]
    assert said.getMessage().startswith("BLOOM_MODELS_PULL names nope,")
    assert rt.downloader.list() == []


def test_another_failure_at_start_keeps_its_traceback(
    catalog_dir: pathlib.Path,
    data_dir: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = _runtime(catalog_dir, data_dir, "")

    async def broken() -> None:
        raise ValueError("a bug")

    monkeypatch.setattr(rt, "start", broken)

    with pytest.raises(ValueError, match="a bug"):
        _start(monkeypatch, rt)


def _graph(steps: int) -> dict:
    def link(node: str, output: str) -> dict[str, str]:
        return {"from": node, "output": output}

    return {
        "model": _ROLE,
        "nodes": {
            "checkpoint": {"type": "sd.load_checkpoint", "inputs": {}},
            "positive": {
                "type": "sd.encode_prompt",
                "inputs": {
                    "clip": link("checkpoint", "clip"),
                    "text": "a fox",
                },
            },
            "negative": {
                "type": "sd.encode_prompt",
                "inputs": {"clip": link("checkpoint", "clip"), "text": ""},
            },
            "start": {"type": "sd.empty_latent", "inputs": {}},
            "sampler": {
                "type": "sd.sampler",
                "inputs": {
                    "model": link("checkpoint", "model"),
                    "positive": link("positive", "conditioning"),
                    "negative": link("negative", "conditioning"),
                    "latent_image": link("start", "latent"),
                    "steps": steps,
                },
            },
            "decode": {
                "type": "sd.vae_decode",
                "inputs": {
                    "samples": link("sampler", "latent"),
                    "vae": link("checkpoint", "vae"),
                },
            },
        },
    }
