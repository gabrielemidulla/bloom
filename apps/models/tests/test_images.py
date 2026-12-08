"""Tests of image models: catalog, download, scheduling and the endpoint."""

import asyncio
import base64
from collections.abc import AsyncIterator, Callable
import dataclasses
import io
import json
import math
import pathlib
import threading
import time
import types

from fastapi import testclient
import httpx
from PIL import Image
import pytest

from app import catalog
from app import config
from app import hardware
from app import ledger
from app import pictures
from app import resolve
from app import store
from app.engines import process
from app.engines import sdcpp
from tests import conftest

_IMAGE = {"model": "image.default", "prompt": "a fox"}
_CHAT = {
    "model": "chat.default",
    "messages": [{"role": "user", "content": "Hi"}],
}


def _bind(client: testclient.TestClient, role: str, variant: str) -> None:
    assert conftest.download(client, variant)["status"] == "completed"
    client.put(f"/roles/{role}", json={"variant": variant})


def _painter(data: dict) -> dict:
    return next(m for m in data["models"] if m["id"] == "painter")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda m: m.pop("image"), "`image` is required"),
        (
            lambda m: m["variants"][0].update(engine="llamacpp"),
            "only `sdcpp` takes `memory.min_mb`",
        ),
        (
            lambda m: m["variants"][0]["source"]["files"][1].update(
                component="vae"
            ),
            "different `component`",
        ),
        (
            lambda m: m["variants"][0]["source"]["files"][0].update(
                component="llm"
            ),
            "different `component`",
        ),
        (
            lambda m: m["variants"][0]["source"]["files"][1].pop("revision"),
            "`hf_repo` and `revision` together",
        ),
    ],
)
def test_catalog_checks_image_models(
    tmp_path: pathlib.Path, change: Callable[[dict], object], message: str
) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    change(_painter(broken))
    (tmp_path / "bad.yaml").write_text(json.dumps(broken))

    with pytest.raises(catalog.CatalogError, match=message):
        catalog.load([tmp_path])


@pytest.mark.parametrize(
    ("size", "native", "expected"),
    [
        ("auto", 1024, (1024, 1024)),
        ("512x768", 1024, (512, 768)),
        # Larger than the native area: scaled down, aspect kept.
        ("2048x1024", 1024, (1440, 720)),
        ("1024x1024", 512, (512, 512)),
        # Sides become multiples of 16.
        ("500x300", 1024, (496, 288)),
    ],
)
def test_fit_size(size: str, native: int, expected: tuple[int, int]) -> None:
    assert sdcpp.fit_size(size, native) == expected


@pytest.mark.parametrize(
    ("first", "references", "least"),
    [
        (0, 0, 2560),
        (0, 1, 2560),
        (0, 2, 3560),
        (0, 4, 5560),
        (512, 0, 2560),
        (512, 1, 3072),
        (512, 2, 4072),
        (512, 4, 6072),
    ],
)
def test_each_reference_raises_the_least_on_a_gpu(
    first: int, references: int, least: int
) -> None:
    memory = catalog.Memory(
        weights_mb=4888, overhead_mb=3600, ref_first_mb=first, ref_mb=1000
    )
    spec = ledger.LoadSpec(
        key="klein",
        engine="sdcpp",
        placements=(
            ledger.Placement("cuda:0", ledger.Need(8488, 2560)),
            ledger.Placement("cpu", ledger.Need(8488, 8488)),
        ),
        keep_alive=60,
    )

    raised = sdcpp.for_references(spec, memory, references)

    assert [p.need.min_mb for p in raised.placements] == [least, 8488]


def test_with_references_the_ram_at_the_least_stays_reserved() -> None:
    memory = catalog.Memory(
        weights_mb=4888,
        overhead_mb=3600,
        min_mb=2560,
        ref_mb=1000,
        ram_mb=2816,
        min_ram_mb=6144,
    )
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )
    need = engine.need(types.SimpleNamespace(memory=memory), "cuda", 0)
    spec = ledger.LoadSpec(
        "klein", "sdcpp", (ledger.Placement("cuda:0", need),), 60
    )

    [placement] = sdcpp.for_references(spec, memory, 4).placements

    # The larger grant holds sampling, not more of its weights; above it,
    # the budget references give up keeps more of them in RAM.
    assert placement.need.min_mb == 5560
    assert ledger.needs(placement, 5560)["cpu"] == 6144 + 192
    # At its want too, where the budget is as much less.
    assert ledger.needs(placement, need.want_mb)["cpu"] == 2816 + 192


def test_the_least_for_references_is_never_above_the_want() -> None:
    memory = catalog.Memory(weights_mb=1000, ref_mb=5000)
    spec = ledger.LoadSpec(
        key="small",
        engine="sdcpp",
        placements=(ledger.Placement("cuda:0", ledger.Need(3000, 2000)),),
        keep_alive=60,
    )

    [placement] = sdcpp.for_references(spec, memory, 4).placements

    assert placement.need.min_mb == 3000


@pytest.mark.parametrize(
    ("grant", "ram"), [(8488, 2816), (6000, 4213), (4000, 5336), (2560, 6144)]
)
def test_measured_ram_is_reserved_on_a_line_between_least_and_want(
    grant: int, ram: int
) -> None:
    memory = catalog.Memory(
        weights_mb=4888,
        overhead_mb=3600,
        min_mb=2560,
        ram_mb=2816,
        min_ram_mb=6144,
    )
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )
    need = engine.need(types.SimpleNamespace(memory=memory), "cuda", 0)
    placement = ledger.Placement("cuda:0", need)

    assert ledger.needs(placement, grant)["cpu"] == ram


def test_parts_download_from_their_own_repositories(
    client: testclient.TestClient,
) -> None:
    done = conftest.download(client, "painter-q4")

    assert done["status"] == "completed"
    plan = next(
        r["plan"]
        for r in client.get("/roles").json()
        if r["role"] == "image.default"
    )
    assert (plan["variant"], plan["downloaded"]) == ("painter-q4", True)
    assert plan["device"] == "cuda:0"


@pytest.mark.parametrize("machine", [conftest.make_hardware(gpu_total_mb=0)])
def test_image_model_runs_on_the_cpu_without_a_gpu(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "image.default", "painter-q4")

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 200
    assert engine.spawned == [("painter-q4", "cpu")]


def test_generation_returns_pictures_with_their_seeds(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "image.default", "painter-q4")

    response = client.post(
        "/v1/images/generations",
        json={**_IMAGE, "n": 2, "seed": 7, "size": "1024x512", "steps": 2},
    )

    body = response.json()
    assert response.status_code == 200
    assert [d["seed"] for d in body["data"]] == [7, 8]
    assert base64.b64decode(body["data"][0]["b64_json"]) == conftest.PNG
    assert (body["size"], body["steps"], body["model"]) == (
        "720x352",
        2,
        "painter",
    )
    assert engine.generations == [
        {
            "prompt": "a fox",
            "width": 720,
            "height": 352,
            "seed": 7,
            "steps": 2,
            "n": 2,
            "tiled": False,
            # The scheduler the catalog names, so the answer can say it.
            "inputs": sdcpp.Inputs(scheduler="discrete"),
            "previews": False,
        }
    ]
    assert body["notes"] == []
    assert client.get("/loaded").json()[0]["busy"] == 0


def test_generation_defaults_come_from_the_catalog(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "image.default", "painter-q4")

    body = client.post("/v1/images/generations", json=_IMAGE).json()

    request = engine.generations[0]
    assert (request["width"], request["height"], request["steps"]) == (
        512,
        512,
        4,
    )
    assert 0 <= request["seed"] < 2**31
    assert body["data"][0]["seed"] == request["seed"]


def test_generation_streams_progress_then_pictures(
    client: testclient.TestClient,
) -> None:
    _bind(client, "image.default", "painter-q4")

    with client.stream(
        "POST",
        "/v1/images/generations",
        json={**_IMAGE, "seed": 1, "stream": True},
    ) as response:
        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.iter_lines()
            if line
        ]

    assert response.headers["content-type"].startswith("text/event-stream")
    assert [e["type"] for e in events] == [
        "image_generation.progress",
        "image_generation.progress",
        "image_generation.completed",
    ]
    assert events[1] == {
        "type": "image_generation.progress",
        "progress": 0.5,
        "stage": "sampling",
    }
    assert events[2]["seed"] == 1
    assert events[2]["size"] == "512x512"
    assert client.get("/loaded").json()[0]["busy"] == 0


def _events(client: testclient.TestClient, body: dict) -> list[dict]:
    with client.stream("POST", "/v1/images/generations", json=body) as answer:
        return [
            json.loads(line.removeprefix("data: "))
            for line in answer.iter_lines()
            if line
        ]


def test_previews_come_while_it_samples_as_small_webps(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "image.default", "painter-q4")

    events = _events(client, {**_IMAGE, "stream": True, "previews": True})

    assert engine.generations[0]["previews"] is True
    assert [e["type"] for e in events] == [
        "image_generation.progress",
        "image_generation.progress",
        "image_generation.preview",
        "image_generation.completed",
    ]
    preview = events[2]
    assert {k: v for k, v in preview.items() if k != "b64_json"} == {
        "type": "image_generation.preview",
        "index": 0,
        "pass": 1,
        "step": 1,
        "total_steps": 2,
        "output_format": "webp",
    }
    with Image.open(io.BytesIO(base64.b64decode(preview["b64_json"]))) as shown:
        assert shown.format == "WEBP"


@pytest.mark.parametrize(
    "body",
    [
        {**_IMAGE, "stream": True},
        # Only a stream can carry them.
        {**_IMAGE, "previews": True},
    ],
)
def test_no_previews_unless_a_stream_asks_for_them(
    client: testclient.TestClient, engine: conftest.FakeEngine, body: dict
) -> None:
    _bind(client, "image.default", "painter-q4")

    if body.get("stream"):
        kinds = {event["type"] for event in _events(client, body)}
        assert "image_generation.preview" not in kinds
    else:
        assert client.post("/v1/images/generations", json=body).is_success

    assert engine.generations[0]["previews"] is False


def test_a_preview_is_made_at_most_256_pixels_a_side() -> None:
    out = io.BytesIO()
    Image.new("RGB", (1024, 512), "teal").save(out, format="PNG")

    made = pictures.preview(base64.b64encode(out.getvalue()).decode())

    assert made is not None
    with Image.open(io.BytesIO(base64.b64decode(made))) as shown:
        assert (shown.format, shown.size) == ("WEBP", (256, 128))


@pytest.mark.parametrize(
    "sent", ["not base64!", base64.b64encode(b"x").decode()]
)
def test_a_preview_that_cannot_be_read_is_dropped(sent: str) -> None:
    assert pictures.preview(sent) is None


def test_a_preview_over_the_pixels_bloom_draws_is_dropped_unread() -> None:
    side = math.isqrt(pictures.PIXELS) + 1
    out = io.BytesIO()
    # One bit a pixel compresses to almost nothing.
    Image.new("1", (side, side)).save(out, format="PNG")

    assert pictures.preview(base64.b64encode(out.getvalue()).decode()) is None


def test_failed_generation_is_a_problem(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "image.default", "painter-q4")
    engine.failure = "out of memory"

    response = client.post("/v1/images/generations", json=_IMAGE)
    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as streamed:
        last = [line for line in streamed.iter_lines() if line][-1]

    assert response.status_code == 502
    assert response.json()["code"] == "generation_failed"
    assert "out of memory" in response.json()["detail"]
    assert json.loads(last.removeprefix("data: ")) == {
        "type": "error",
        "code": "generation_failed",
        "detail": response.json()["detail"],
    }
    assert client.get("/loaded").json()[0]["busy"] == 0


def test_not_downloaded_image_model_is_409(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    client.put("/roles/image.default", json={"variant": "painter-q4"})

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 409
    assert response.json()["code"] == "model_not_downloaded"
    assert engine.spawned == []


@pytest.mark.parametrize(
    "machine",
    [
        conftest.make_hardware(
            gpu_total_mb=2048, gpu_budget_mb=1500, cpu_budget_mb=4000
        )
    ],
)
def test_image_model_too_big_for_the_machine_is_503(
    client: testclient.TestClient,
) -> None:
    _bind(client, "image.default", "painter-q4")

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 503
    assert response.json()["code"] == "insufficient_memory"


def test_chat_role_cannot_draw(client: testclient.TestClient) -> None:
    _bind(client, "chat.default", "tiny-q4")

    response = client.post(
        "/v1/images/generations", json={**_IMAGE, "model": "chat.default"}
    )

    assert response.json()["code"] == "capability_mismatch"


def test_unknown_fields_are_rejected(client: testclient.TestClient) -> None:
    response = client.post(
        "/v1/images/generations", json={**_IMAGE, "quality": "hd"}
    )

    assert response.status_code == 422


def test_image_model_evicts_a_chat_model_nobody_used_lately(
    monkeypatch: pytest.MonkeyPatch,
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
) -> None:
    monkeypatch.setattr(client.app.state.runtime.scheduler, "_warm_for", 0)
    _bind(client, "chat.default", "tiny-q8")
    _bind(client, "image.default", "painter-q4")
    client.post("/v1/chat/completions", json=_CHAT)

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 200
    assert engine.stopped == ["tiny-q8"]
    assert engine.spawned == [("tiny-q8", "cuda:0"), ("painter-q4", "cuda:0")]
    assert [i["id"] for i in client.get("/loaded").json()] == ["painter-q4"]
    # All it wants: decoded in one piece, nothing given up.
    assert engine.grants[-1] == 6500
    assert engine.generations[0]["tiled"] is False
    assert response.json()["notes"] == []


def test_image_model_runs_in_less_next_to_a_chat_model_in_use(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "chat.default", "tiny-q8")
    _bind(client, "image.default", "painter-q4")
    client.post("/v1/chat/completions", json=_CHAT)

    response = client.post("/v1/images/generations", json=_IMAGE)
    with client.stream(
        "POST", "/v1/images/generations", json={**_IMAGE, "stream": True}
    ) as streamed:
        last = [line for line in streamed.iter_lines() if line][-1]

    # The chat model keeps its place; the picture gets the 9000 - 3000 left.
    assert engine.stopped == []
    assert engine.grants == [3000, 6000]
    assert [g["tiled"] for g in engine.generations] == [True, True]
    notes = response.json()["notes"]
    assert [note["code"] for note in notes] == ["shared", "tiled"]
    assert notes[0]["message"] == (
        "Runs in 5.9 GB of the 6.3 GB it wants on the GPU, next to Tiny Chat, "
        "so it is slower."
    )
    assert json.loads(last.removeprefix("data: "))["notes"] == notes
    loaded = {i["id"]: i for i in client.get("/loaded").json()}
    assert loaded["painter-q4"]["reserved_mb"] == 6000
    assert loaded["painter-q4"]["estimate_mb"] == 6500
    assert loaded["painter-q4"]["notes"] == notes[:1]
    assert loaded["tiny-q8"]["notes"] == []


def test_a_shared_picture_names_no_model_to_those_who_may_not_see_it(
    client: testclient.TestClient,
) -> None:
    _bind(client, "chat.default", "tiny-q8")
    _bind(client, "image.default", "painter-q4")
    client.post("/v1/chat/completions", json=_CHAT)

    response = client.post(
        "/v1/images/generations",
        json=_IMAGE,
        headers={"X-Bloom-Unnamed": "true"},
    )

    assert response.json()["notes"][0]["message"] == (
        "Runs in 5.9 GB of the 6.3 GB it wants on the GPU, next to other "
        "models, so it is slower."
    )


@pytest.mark.parametrize(
    "machine", [conftest.make_hardware(cpu_budget_mb=2000)]
)
def test_chat_waiting_on_a_busy_image_model_is_429_when_queue_is_full(
    monkeypatch: pytest.MonkeyPatch,
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
) -> None:
    _bind(client, "chat.default", "tiny-q8")
    _bind(client, "image.default", "painter-q4")
    runtime = client.app.state.runtime
    monkeypatch.setattr(runtime.scheduler, "_queue_max", 0)
    engine.gate = threading.Event()
    drawing = threading.Thread(
        target=client.post,
        args=("/v1/images/generations",),
        kwargs={"json": _IMAGE},
    )
    drawing.start()
    for _ in range(200):
        if any(i["busy"] for i in client.get("/loaded").json()):
            break
        time.sleep(0.01)

    response = client.post("/v1/chat/completions", json=_CHAT)
    engine.gate.set()
    drawing.join()

    assert response.status_code == 429
    assert response.json()["code"] == "queue_full"
    assert "Retry-After" in response.headers


class _Server:
    """A fake `sd-server` job API, one job at a time."""

    def __init__(self, states: list[dict]) -> None:
        self.states = states
        self.submitted: list[dict] = []
        self.cancelled: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != "Bearer k":
            return httpx.Response(401, json={"error": "Invalid API Key"})
        path = request.url.path
        if path == "/sdcpp/v1/img_gen":
            self.submitted.append(json.loads(request.content))
            return httpx.Response(202, json={"id": "j1", "status": "queued"})
        if path.endswith("/cancel"):
            self.cancelled.append(path.split("/")[-2])
            return httpx.Response(200, json={})
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return httpx.Response(200, json={"id": "j1", **state})


class _Handle:
    base_url = "http://sd.test/v1"
    headers = {"Authorization": "Bearer k"}


def _engine(server: _Server) -> sdcpp.SdCpp:
    client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), client, pathlib.Path(".")
    )


async def _collect(events: AsyncIterator[dict]) -> list[dict]:
    return [event async for event in events]


def test_sdcpp_reports_progress_and_returns_pictures_in_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sdcpp, "_POLL", 0)
    server = _Server(
        [
            {"status": "generating", "progress": {"stage": "conditioning"}},
            {
                "status": "generating",
                "progress": {
                    "stage": "sampling",
                    "pass": 2,
                    "completed": 2,
                    "total": 4,
                },
            },
            {
                "status": "completed",
                "result": {
                    "images": [
                        {"index": 1, "b64_json": "b"},
                        {"index": 0, "b64_json": "a"},
                    ]
                },
            },
        ]
    )

    events = asyncio.run(
        _collect(
            _engine(server).generate(
                _Handle(),
                prompt="a fox",
                width=512,
                height=256,
                seed=3,
                steps=2,
                n=2,
                tiled=True,
            )
        )
    )

    assert events == [
        {"progress": 0.0, "stage": "conditioning"},
        {"progress": 0.75, "stage": "sampling"},
        {"images": ["a", "b"]},
    ]
    assert server.submitted == [
        {
            "prompt": "a fox",
            "width": 512,
            "height": 256,
            "seed": 3,
            "batch_count": 2,
            "output_format": "png",
            "sample_params": {"sample_steps": 2},
            "vae_tiling_params": {"enabled": True},
        }
    ]


def _preview(sampling: int, step: int) -> dict:
    return {
        "pass": sampling,
        "step": step,
        "total_steps": 4,
        "b64_json": f"{sampling}.{step}",
    }


def _generating(preview: object) -> dict:
    return {
        "status": "generating",
        "progress": {"stage": "sampling", "completed": 1, "total": 4},
        "preview": preview,
    }


def test_sdcpp_asks_for_previews_and_yields_each_step_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # What the pinned `sd-server` answered, two pictures with a hires fix:
    # its `pass` counts sampling passes through the job, picture by picture.
    seen = json.loads(
        (
            pathlib.Path(__file__).parent / "fixtures/sdcpp-hires-n2.json"
        ).read_text()
    )
    monkeypatch.setattr(sdcpp, "_POLL", 0)
    # Each poll twice: a poll often sees the last one's preview again.
    server = _Server([poll for poll in seen["polls"] for _ in (1, 2)])
    hires = sdcpp.Hires(
        width=768, height=768, steps=3, strength=0.5, upscaler="latent"
    )

    events = asyncio.run(
        _collect(
            _engine(server).generate(
                _Handle(),
                prompt="a lighthouse",
                width=512,
                height=512,
                seed=7,
                steps=3,
                n=2,
                tiled=False,
                inputs=sdcpp.Inputs(hires=hires),
                previews=True,
            )
        )
    )

    assert server.submitted[0]["preview"] == "proj"
    assert server.submitted[0]["preview_interval"] == 1
    previews = [e["preview"] for e in events if "preview" in e]
    assert [
        (p["index"], p["pass"], p["step"], p["total_steps"]) for p in previews
    ] == [
        (index, sampling, step, 3)
        for index in (0, 1)
        for sampling in (1, 2)
        for step in (1, 2, 3)
    ]
    # Its own pass, as `sd-server` counted it, is the base64 here.
    assert previews[3]["b64_json"] == "2.1"
    assert previews[6]["b64_json"] == "3.1"
    progress = [e["progress"] for e in events if "progress" in e]
    assert progress == sorted(progress)
    # Half way once the first picture's two passes are drawn.
    assert max(p for p in progress if p < 0.5) < 0.5 <= max(progress)
    assert events[-1] == {"images": ["picture 0", "picture 1"]}


@pytest.mark.parametrize(
    "sent",
    [
        None,
        "a preview",
        {**_preview(1, 1), "b64_json": 7},
        {**_preview(1, 1), "b64_json": ""},
        {**_preview(1, 1), "pass": 0},
        {**_preview(1, 1), "step": "1"},
        {**_preview(1, 1), "step": True},
        {**_preview(1, 1), "total_steps": None},
        {**_preview(1, 1), "step": 5},
    ],
)
def test_sdcpp_drops_a_preview_it_cannot_read(
    monkeypatch: pytest.MonkeyPatch, sent: object
) -> None:
    monkeypatch.setattr(sdcpp, "_POLL", 0)
    server = _Server(
        [
            _generating(sent),
            _generating(_preview(1, 2)),
            {"status": "completed", "result": {"images": []}},
        ]
    )

    events = asyncio.run(
        _collect(
            _engine(server).generate(
                _Handle(),
                prompt="a fox",
                width=64,
                height=64,
                seed=3,
                steps=4,
                n=1,
                tiled=False,
                previews=True,
            )
        )
    )

    assert [e["preview"]["step"] for e in events if "preview" in e] == [2]
    assert events[-1] == {"images": []}


def test_sdcpp_without_previews_asks_for_none_and_yields_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sdcpp, "_POLL", 0)
    server = _Server(
        [
            _generating(_preview(1, 1)),
            {"status": "completed", "result": {"images": []}},
        ]
    )

    events = asyncio.run(
        _collect(
            _engine(server).generate(
                _Handle(),
                prompt="a fox",
                width=64,
                height=64,
                seed=3,
                steps=4,
                n=1,
                tiled=False,
            )
        )
    )

    assert "preview" not in server.submitted[0]
    assert "preview_interval" not in server.submitted[0]
    assert not any("preview" in event for event in events)


@pytest.mark.parametrize(
    ("one_piece", "grant", "inputs", "tiled"),
    [
        (True, 6000, sdcpp.Inputs(), False),
        (True, 5999, sdcpp.Inputs(), True),
        (False, 6000, sdcpp.Inputs(), True),
        # A picture to start from adds little; references add tokens.
        (True, 6000, sdcpp.Inputs(init_image="i", mask_image="m"), False),
        (True, 6000, sdcpp.Inputs(ref_images=("r",)), True),
    ],
)
def test_sdcpp_decodes_in_one_piece_only_with_all_of_a_measured_want(
    one_piece: bool, grant: int, inputs: sdcpp.Inputs, tiled: bool
) -> None:
    config = sdcpp.Config(pathlib.Path("."), {}, 4, 1.0, one_piece=one_piece)
    placement = ledger.Placement("cuda:0", ledger.Need(6000, 2000))
    instance = ledger.Instance(
        spec=ledger.LoadSpec("m", "sdcpp", (placement,), 300, config),
        placement=placement,
        reserved_mb=grant,
    )

    assert sdcpp.tiles(instance, inputs) is tiled


def test_sdcpp_failed_job_raises_with_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sdcpp, "_POLL", 0)
    server = _Server([{"status": "failed", "error": {"message": "bad size"}}])
    events = _engine(server).generate(
        _Handle(),
        prompt="x",
        width=64,
        height=64,
        seed=0,
        steps=1,
        n=1,
        tiled=False,
    )

    with pytest.raises(sdcpp.GenerationError, match="bad size"):
        asyncio.run(_collect(events))


def test_sdcpp_cancels_a_job_nobody_waits_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sdcpp, "_POLL", 0)
    server = _Server([{"status": "generating", "progress": {}}])

    async def first_then_leave() -> None:
        events = _engine(server).generate(
            _Handle(),
            prompt="x",
            width=64,
            height=64,
            seed=0,
            steps=1,
            n=1,
            tiled=False,
        )
        await anext(events)
        await events.aclose()

    asyncio.run(first_then_leave())

    assert server.cancelled == ["j1"]


def _spawn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    device: str,
    grant: int = 2048,
    encoder_in_ram: bool = False,
) -> tuple[sdcpp.SdCpp, dict]:
    """Spawns `sd-server` with a fake `process.start`; returns its call."""
    started = {}

    async def start(command: list[str], **kwargs: object) -> object:
        started.update(command=command, **kwargs)
        return process.ProcessHandle(
            base_url="http://127.0.0.1:4300/v1",
            process=types.SimpleNamespace(pid=7),
            log_path=tmp_path / "log",
            device=device,
            headers=kwargs["headers"],
        )

    monkeypatch.setattr(sdcpp.process, "start", start)
    monkeypatch.setattr(sdcpp.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("BLOOM_MODELS_HF_TOKEN", "hf_secret")
    engine = sdcpp.SdCpp(
        "/opt/sd/sd-server",
        sdcpp.process.Ports(4300),
        tmp_path,
        None,
        tmp_path / "loras",
    )
    spec = ledger.LoadSpec(
        key="painter-q4",
        engine="sdcpp",
        placements=(),
        keep_alive=60,
        config=sdcpp.Config(
            model_dir=tmp_path,
            files={
                "diffusion_model": tmp_path / "d.gguf",
                "llm": tmp_path / "l.gguf",
            },
            steps=4,
            cfg_scale=1.0,
            encoder_in_ram=encoder_in_ram,
        ),
    )
    started["handle"] = asyncio.run(engine.spawn(spec, device, grant))
    return engine, started


@pytest.mark.parametrize(
    ("device", "flags"),
    [("cpu", ["--backend", "cpu"]), ("cuda:0", ["--max-vram", "1.50"])],
)
def test_sdcpp_command_names_components_and_device_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    device: str,
    flags: list[str],
) -> None:
    _, started = _spawn(monkeypatch, tmp_path, device)

    command = started["command"]
    assert command[0] == "/opt/sd/sd-server"
    assert command[command.index("--diffusion-model") + 1] == str(
        tmp_path / "d.gguf"
    )
    assert command[command.index("--llm") + 1] == str(tmp_path / "l.gguf")
    assert command[-2:] == flags
    # Tiles are a request's choice, from the grant.
    assert "--vae-tiling" not in command
    assert started["env"]["LD_LIBRARY_PATH"].startswith("/opt/sd")


@pytest.mark.parametrize(
    ("grant", "budget"),
    [(10_043, "9.31"), (5000, "4.38"), (2560, "2.00"), (700, "0.50")],
)
def test_sdcpp_budget_is_its_grant_less_the_cuda_context(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    grant: int,
    budget: str,
) -> None:
    _, started = _spawn(monkeypatch, tmp_path, "cuda:0", grant)

    assert started["command"][-2:] == ["--max-vram", budget]


@pytest.mark.parametrize(
    ("encoder_in_ram", "device", "kept"),
    [(True, "cuda:0", True), (True, "cpu", False), (False, "cuda:0", False)],
)
def test_sdcpp_keeps_text_encoders_in_ram_on_a_gpu_where_measured(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    encoder_in_ram: bool,
    device: str,
    kept: bool,
) -> None:
    _, started = _spawn(
        monkeypatch, tmp_path, device, encoder_in_ram=encoder_in_ram
    )
    command = started["command"]

    assert ("--params-backend" in command) is kept
    if kept:
        assert command[command.index("--params-backend") + 1] == "te=cpu"
        assert command[-2:] == ["--max-vram", "1.50"]


def test_sdcpp_runs_keyed_on_loopback_in_a_private_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    _, started = _spawn(monkeypatch, tmp_path, "cpu")

    command = started["command"]
    directory = started["cwd"]
    assert directory.is_dir()
    assert directory != tmp_path
    assert directory.stat().st_mode & 0o077 == 0
    assert command[command.index("--listen-ip") + 1] == "127.0.0.1"
    assert command[command.index("--dgl-dir") + 1] == str(directory / "dgl")
    assert command[command.index("--output-dir") + 1] == str(
        directory / "output"
    )
    key_file = pathlib.Path(command[command.index("--api-key-file") + 1])
    assert key_file.parent == directory
    key = key_file.read_text().strip()
    assert len(key) >= 32
    assert key not in command
    assert started["headers"] == {"Authorization": f"Bearer {key}"}
    assert "--no-media-view" in command
    for flag in ("--autodl", "--allow-download-dir", "--serve-html-path"):
        assert flag not in command
    assert not any(name.startswith("BLOOM_") for name in started["env"])


def test_sdcpp_instances_get_their_own_directory_and_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    _, first = _spawn(monkeypatch, tmp_path, "cpu")
    _, second = _spawn(monkeypatch, tmp_path, "cpu")

    assert first["cwd"] != second["cwd"]
    assert first["headers"] != second["headers"]


def test_sdcpp_stop_removes_the_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    engine, started = _spawn(monkeypatch, tmp_path, "cpu")
    (started["cwd"] / "output").mkdir()
    (started["cwd"] / "output" / "x.png").write_bytes(b"x")

    async def stop(handle: object) -> None:
        del handle  # Unused.

    monkeypatch.setattr(sdcpp.process, "stop", stop)
    asyncio.run(engine.stop(started["handle"], keep=True))

    assert not started["cwd"].exists()


def test_sdcpp_gives_each_instance_a_lora_directory_it_removes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    engine, started = _spawn(monkeypatch, tmp_path, "cpu")
    command = started["command"]
    loras = pathlib.Path(command[command.index("--lora-model-dir") + 1])

    async def stop(handle: object) -> None:
        del handle  # Unused.

    monkeypatch.setattr(sdcpp.process, "stop", stop)
    exists = loras.is_dir()
    asyncio.run(engine.stop(started["handle"], keep=True))

    assert exists and loras.parent == tmp_path / "loras"
    assert not loras.exists()


def test_sdcpp_links_a_jobs_loras_for_it_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(sdcpp, "_POLL", 0)
    engine, started = _spawn(monkeypatch, tmp_path, "cpu")
    command = started["command"]
    directory = pathlib.Path(command[command.index("--lora-model-dir") + 1])
    blob = tmp_path / "blob"
    blob.write_bytes(b"lora")
    seen: list[list[str]] = []
    server = _Server([{"status": "completed", "result": {"images": []}}])

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(sorted(p.name for p in directory.iterdir()))
        return server(request)

    engine._client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    started["handle"].headers["Authorization"] = "Bearer k"
    lora = sdcpp.Lora("civitai-1.safetensors", blob, 0.8)

    asyncio.run(
        _collect(
            engine.generate(
                started["handle"],
                prompt="x",
                width=64,
                height=64,
                seed=0,
                steps=1,
                n=1,
                tiled=False,
                inputs=sdcpp.Inputs(loras=(lora,)),
            )
        )
    )

    assert server.submitted[0]["lora"] == [
        {"path": "civitai-1.safetensors", "multiplier": 0.8}
    ]
    assert seen[0] == ["civitai-1.safetensors"]
    # A hard link: `sd-server` skips a symbolic link out of its directory.
    assert not list(directory.iterdir())
    assert blob.stat().st_nlink == 1


def test_a_lora_link_stays_until_the_last_job_drawing_with_it_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    engine, started = _spawn(monkeypatch, tmp_path, "cpu")
    blob = tmp_path / "blob"
    blob.write_bytes(b"lora")
    lora = sdcpp.Lora("civitai-1.safetensors", blob, 0.8)
    handle = started["handle"]

    first = engine._link(handle, (lora,))
    second = engine._link(handle, (lora,))
    engine._release(first)
    kept = second[0].exists()
    engine._release(second)

    assert kept
    assert not second[0].exists()
    assert blob.stat().st_nlink == 1


def _painter_spec() -> ledger.LoadSpec:
    return ledger.LoadSpec(
        key="painter",
        engine="sdcpp",
        placements=(
            ledger.Placement("cuda:0", ledger.Need(6000, 2000, 2500, 3000)),
            ledger.Placement("cpu", ledger.Need(7000, 7000)),
        ),
        keep_alive=60,
        config=sdcpp.Config(pathlib.Path("m"), {}, 4, 1.0),
    )


def _loras(merged: bool) -> tuple[sdcpp.Lora, ...]:
    return (
        sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0, merged),
        sdcpp.Lora("b.safetensors", pathlib.Path("b"), 0.5, merged),
    )


def test_loras_add_their_files_and_what_they_change_to_the_need() -> None:
    spec = _painter_spec()

    found = sdcpp.for_loras(spec, _loras(merged=False), 200, 900)

    gpu, cpu = (p.need for p in found.placements)
    # The want stays: the plan grows only an instance of the same want.
    assert gpu == ledger.Need(6000, 2200, 3600, 4100)
    # On the CPU, RAM beside the grant (`ledger.needs`).
    assert cpu == ledger.Need(7000, 7000, 1100)
    # Never on a slower kind of device than the model alone.
    assert found.plain is spec
    # Applied as the model samples, they run on any instance of it.
    assert found.merged == ()
    assert sdcpp.for_loras(spec, (), 0, 0) is spec


def test_merged_loras_are_priced_as_measured_and_name_their_engine() -> None:
    spec = _painter_spec()

    found = sdcpp.for_loras(spec, _loras(merged=True), 200, 900)

    gpu, cpu = (p.need for p in found.placements)
    # RAM: their files and 1.4 times what they change; on a GPU, 4.5
    # times their files past the model's want and least.
    assert gpu == ledger.Need(6900, 2900, 2500 + 1460, 3000 + 1460)
    assert cpu == ledger.Need(7000, 7000, 1460)
    assert found.merged == (("a.safetensors", 1.0), ("b.safetensors", 0.5))
    assert found.plain is spec


def test_merged_loras_leave_their_engine_the_budget_of_the_model_alone() -> (
    None
):
    spec = _painter_spec()
    merged = sdcpp.for_loras(spec, _loras(merged=True), 200, 900)
    applied = sdcpp.for_loras(spec, _loras(merged=False), 200, 900)

    # What they take past it is outside `--max-vram`.
    assert sdcpp.budget_mb(merged, "cuda:0", 6900) == 6000 - 512
    assert sdcpp.budget_mb(merged, "cuda:0", 4000) == 4000 - 900 - 512
    assert sdcpp.budget_mb(applied, "cuda:0", 6000) == 6000 - 512


@pytest.mark.parametrize("extra", [0, 100, 192, 300, 800])
def test_merged_loras_leave_a_model_with_references_its_budget_alone(
    extra: int,
) -> None:
    spec = dataclasses.replace(
        _painter_spec(),
        config=sdcpp.Config(pathlib.Path("m"), {}, 4, 1.0, references=True),
    )
    merged = sdcpp.for_loras(spec, _loras(merged=True), 200, 900)

    # Past its least by `extra`, with and without what the LoRAs take.
    assert sdcpp.budget_mb(merged, "cuda:0", 2900 + extra) == sdcpp.budget_mb(
        spec, "cuda:0", 2000 + extra
    )


def test_sdcpp_spawn_failure_removes_the_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    async def start(command: list[str], **kwargs: object) -> object:
        del command  # Unused.
        directories.append(kwargs["cwd"])
        raise FileNotFoundError(2, "No such file or directory")

    directories = []
    monkeypatch.setattr(sdcpp.process, "start", start)
    monkeypatch.setattr(sdcpp.tempfile, "tempdir", str(tmp_path))
    engine = sdcpp.SdCpp(
        "sd-server", sdcpp.process.Ports(4300), tmp_path, None, tmp_path
    )
    spec = ledger.LoadSpec(
        key="painter-q4",
        engine="sdcpp",
        placements=(),
        keep_alive=60,
        config=sdcpp.Config(
            model_dir=tmp_path, files={}, steps=4, cfg_scale=1.0
        ),
    )

    with pytest.raises(RuntimeError, match="BLOOM_MODELS_SD_SERVER"):
        asyncio.run(engine.spawn(spec, "cpu", 2048))

    assert not directories[0].exists()


@pytest.mark.parametrize(
    ("machine", "variant", "device"),
    [
        (
            conftest.make_hardware(gpu_budget_mb=11_776),
            "flux.2-klein-4b-q8_0",
            "cuda:0",
        ),
        # Where q8 would always run in less, q4 gets all it wants.
        (conftest.make_hardware(), "flux.2-klein-4b-q4_0", "cuda:0"),
        # Capped below what either wants: in less on the GPU, never the CPU.
        (
            conftest.make_hardware(gpu_budget_mb=3500),
            "flux.2-klein-4b-q8_0",
            "cuda:0",
        ),
        (
            conftest.make_hardware(gpu_total_mb=6144, gpu_budget_mb=5500),
            "sdxs-512-dreamshaper",
            "cuda:0",
        ),
        (conftest.make_hardware(gpu_total_mb=0), "sdxs-512-dreamshaper", "cpu"),
    ],
)
def test_shipped_image_default_runs_klein_only_on_a_gpu(
    tmp_path: pathlib.Path,
    machine: hardware.Hardware,
    variant: str,
    device: str,
) -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    facts = resolve.Facts(
        catalog=shipped,
        hardware=machine,
        bindings={},
        context=4096,
        embed_context=512,
        need=sdcpp.SdCpp("sd-server", None, tmp_path, None, tmp_path).need,
        store=store.BlobStore(tmp_path),
    )
    slot = resolve.SlotIn(role="image.default", capability="image")

    plan = resolve.resolve(facts, slot)

    assert (plan.variant, plan.device) == (variant, device)


@pytest.mark.parametrize(
    "machine", [conftest.make_hardware(gpu_budget_mb=4000, cpu_budget_mb=5000)]
)
def test_a_pinned_model_in_the_way_is_named_with_what_to_do(
    client: testclient.TestClient,
) -> None:
    conftest.download(client, "tiny-q8")
    client.put("/roles/chat.default", json={"variant": "tiny-q8"})
    hi = [{"role": "user", "content": "Hi"}]
    client.post(
        "/v1/chat/completions", json={"model": "chat.default", "messages": hi}
    )
    client.post("/loaded/tiny-q8/pin", json={"pinned": True})
    _bind(client, "image.default", "painter-q4")

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Painter cannot load: it needs at least 2.0 GB on the GPU, where "
        "pinned models hold 2.9 GB, leaving 1.0 GB. Unpin a model, or bind "
        "a smaller model."
    )


@pytest.mark.parametrize(
    "machine", [conftest.make_hardware(cpu_budget_mb=1000)]
)
def test_a_gpu_the_driver_cannot_read_is_named_with_what_to_do(
    monkeypatch: pytest.MonkeyPatch, client: testclient.TestClient
) -> None:
    rt = client.app.state.runtime
    reads = rt.scheduler._read_usage
    monkeypatch.setattr(
        rt.scheduler,
        "_read_usage",
        lambda device, pids: (
            None if device == "cuda:0" else reads(device, pids)
        ),
    )
    _bind(client, "image.default", "painter-q4")

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Painter cannot load: Bloom cannot read the GPU (the driver did not "
        "answer). Check the GPU driver with `nvidia-smi`, then try again."
    )
