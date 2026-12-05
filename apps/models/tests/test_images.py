"""Tests of image models: catalog, download, scheduling and the endpoint."""

import asyncio
import base64
import json
import pathlib
import threading
import time
import types

from fastapi import testclient
import httpx
import pytest

from app import catalog
from app import config
from app import hardware
from app import resolve
from app import scheduler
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
            "only `sdcpp` files name a `component`",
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
    tmp_path: pathlib.Path, change, message: str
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
    assert base64.b64decode(body["data"][0]["b64_json"]) == b"\x89PNG"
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
        }
    ]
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
            gpu_total_mb=4096, gpu_budget_mb=3000, cpu_budget_mb=4000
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


def test_image_model_evicts_an_idle_chat_model(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client, "chat.default", "tiny-q8")
    _bind(client, "image.default", "painter-q4")
    client.post("/v1/chat/completions", json=_CHAT)

    response = client.post("/v1/images/generations", json=_IMAGE)

    assert response.status_code == 200
    assert engine.stopped == ["tiny-q8"]
    assert engine.spawned == [("tiny-q8", "cuda:0"), ("painter-q4", "cuda:0")]
    assert [i["id"] for i in client.get("/loaded").json()] == ["painter-q4"]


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
    return sdcpp.SdCpp("sd-server", None, pathlib.Path("."), client)


async def _collect(events) -> list[dict]:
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
        }
    ]


def test_sdcpp_failed_job_raises_with_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sdcpp, "_POLL", 0)
    server = _Server([{"status": "failed", "error": {"message": "bad size"}}])
    events = _engine(server).generate(
        _Handle(), prompt="x", width=64, height=64, seed=0, steps=1, n=1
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
            _Handle(), prompt="x", width=64, height=64, seed=0, steps=1, n=1
        )
        await anext(events)
        await events.aclose()

    asyncio.run(first_then_leave())

    assert server.cancelled == ["j1"]


def _spawn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, device: str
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
        "/opt/sd/sd-server", sdcpp.process.Ports(4300), tmp_path, None
    )
    spec = scheduler.LoadSpec(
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
        ),
    )
    started["handle"] = asyncio.run(
        engine.spawn(spec, scheduler.Placement(device, 2048))
    )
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
    assert started["env"]["LD_LIBRARY_PATH"].startswith("/opt/sd")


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
    asyncio.run(engine.stop(started["handle"]))

    assert not started["cwd"].exists()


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
    engine = sdcpp.SdCpp("sd-server", sdcpp.process.Ports(4300), tmp_path, None)
    spec = scheduler.LoadSpec(
        key="painter-q4",
        engine="sdcpp",
        placements=(),
        keep_alive=60,
        config=sdcpp.Config(
            model_dir=tmp_path, files={}, steps=4, cfg_scale=1.0
        ),
    )

    with pytest.raises(RuntimeError, match="BLOOM_MODELS_SD_SERVER"):
        asyncio.run(engine.spawn(spec, scheduler.Placement("cpu", 2048)))

    assert not directories[0].exists()


@pytest.mark.parametrize(
    ("machine", "variant", "device"),
    [
        (conftest.make_hardware(), "flux.2-klein-4b-q8_0", "cuda:0"),
        # The GPU is big enough but others use it: never klein on the CPU.
        (
            conftest.make_hardware(gpu_budget_mb=3000),
            "sdxs-512-dreamshaper",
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
        estimate=lambda v, kind, context: v.memory.estimate_mb(context),
        store=store.BlobStore(tmp_path),
    )
    slot = resolve.SlotIn(role="image.default", capability="image")

    plan = resolve.resolve(facts, slot)

    assert (plan.variant, plan.device) == (variant, device)


@pytest.mark.parametrize(
    "machine", [conftest.make_hardware(gpu_budget_mb=9000, cpu_budget_mb=2000)]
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
        "painter-q4 cannot load: it needs 6.3 GB on cuda:0, where pinned "
        "models hold 2.9 GB, leaving 5.9 GB. Unpin a model, or bind a "
        "smaller model."
    )
