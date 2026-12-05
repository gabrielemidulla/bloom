"""Shared fixtures: a small catalog, fake hardware, engines and network.

The API runs for real; only the edges are fake: Hugging Face and the engine
servers are an `httpx.MockTransport`, and engines spawn nothing.
"""

import asyncio
import base64
from collections.abc import AsyncIterator, Iterator
import dataclasses
import hashlib
import json
import pathlib
import threading
import time

from fastapi import testclient
import httpx
import pytest

from app import catalog
from app import config
from app import hardware
from app import main
from app import runtime
from app import scheduler
from app.engines import sdcpp

TOKEN = "test-token"
PICTURE = base64.b64encode(b"\x89PNG").decode()
HF = "https://huggingface.test"
REVISION = "0123456789abcdef0123456789abcdef01234567"

# Repository files served by the fake Hugging Face.
FILES = {
    "org/tiny-chat": {
        "tiny-q4.gguf": b"q4 weights " * 300,
        "tiny-q8.gguf": b"q8 weights " * 600,
    },
    "org/big-chat": {"big.gguf": b"big weights " * 100},
    "org/embedder": {"embedder.gguf": b"embedder " * 100},
    "org/other-embedder": {"other.gguf": b"other " * 100},
    "org/whisper": {"model.bin": b"whisper " * 100, "config.json": b"{}"},
    # Shares `config.json` with org/whisper, as model sizes of a family do.
    "org/whisper-big": {
        "model.bin": b"big whisper " * 100,
        "config.json": b"{}",
    },
    # An image model's parts come from three repositories.
    "org/painter": {"painter.gguf": b"painter " * 100},
    "org/encoder": {"encoder.gguf": b"encoder " * 100},
    "org/vae": {"vae/model.safetensors": b"vae " * 100},
}


def _file(repo: str, path: str, **extra: str) -> dict:
    content = FILES[repo][path]
    return {
        "path": path,
        "bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        **extra,
    }


def _variant(
    variant_id: str,
    repo: str,
    paths: list[str],
    weights_mb: int,
    devices: list[str],
    quality: int = 1,
    engine: str = "llamacpp",
) -> dict:
    return {
        "id": variant_id,
        "engine": engine,
        "source": {
            "hf_repo": repo,
            "revision": REVISION,
            "files": [_file(repo, path) for path in paths],
        },
        "memory": {"weights_mb": weights_mb},
        "devices": devices,
        "quality": quality,
    }


def _model(model_id: str, capability: str, variants: list, **extra) -> dict:
    return {
        "id": model_id,
        "name": model_id.replace("-", " ").title(),
        "capability": capability,
        "license": {"spdx": "Apache-2.0", "commercial": True},
        "description": "A test model.",
        "variants": variants,
        **extra,
    }


CATALOG = {
    "models": [
        _model(
            "tiny-chat",
            "chat",
            [
                _variant(
                    "tiny-q4",
                    "org/tiny-chat",
                    ["tiny-q4.gguf"],
                    1000,
                    ["cuda", "cpu"],
                ),
                _variant(
                    "tiny-q8",
                    "org/tiny-chat",
                    ["tiny-q8.gguf"],
                    3000,
                    ["cuda", "cpu"],
                    quality=2,
                ),
            ],
            features=["tools"],
            context_max=4096,
        ),
        _model(
            "big-chat",
            "chat",
            [_variant("big-q4", "org/big-chat", ["big.gguf"], 20000, ["cuda"])],
            features=["tools", "json_schema"],
            context_max=4096,
        ),
        _model(
            "embedder",
            "embed",
            [
                _variant(
                    "embedder-q8",
                    "org/embedder",
                    ["embedder.gguf"],
                    500,
                    ["cuda", "cpu"],
                )
            ],
            context_max=512,
            dimensions=8,
        ),
        _model(
            "other-embedder",
            "embed",
            [
                _variant(
                    "other-q8",
                    "org/other-embedder",
                    ["other.gguf"],
                    500,
                    ["cpu"],
                )
            ],
            context_max=512,
            dimensions=8,
        ),
        _model(
            "whisper",
            "stt",
            [
                _variant(
                    "whisper-ct2",
                    "org/whisper",
                    ["model.bin", "config.json"],
                    200,
                    ["cpu"],
                    engine="speech",
                )
            ],
        ),
        _model(
            "whisper-big",
            "stt",
            [
                _variant(
                    "whisper-big-ct2",
                    "org/whisper-big",
                    ["model.bin", "config.json"],
                    400,
                    ["cpu"],
                    engine="speech",
                )
            ],
        ),
        _model(
            "painter",
            "image",
            [
                {
                    **_variant(
                        "painter-q4", "org/painter", [], 6500, ["cuda", "cpu"]
                    ),
                    "engine": "sdcpp",
                    "source": {
                        "hf_repo": "org/painter",
                        "revision": REVISION,
                        "files": [
                            _file(
                                "org/painter",
                                "painter.gguf",
                                component="diffusion_model",
                            ),
                            _file(
                                "org/encoder",
                                "encoder.gguf",
                                component="llm",
                                hf_repo="org/encoder",
                                revision=REVISION,
                            ),
                            _file(
                                "org/vae",
                                "vae/model.safetensors",
                                component="vae",
                                hf_repo="org/vae",
                                revision=REVISION,
                            ),
                        ],
                    },
                }
            ],
            image={"size": 512, "steps": 4},
        ),
    ],
    "roles": {
        "image.default": {
            "capability": "image",
            "tiers": [{"model": "painter"}],
        },
        "chat.default": {
            "capability": "chat",
            "tiers": [
                {"min_vram_gb": 24, "model": "big-chat"},
                {"min_vram_gb": 8, "model": "tiny-chat"},
                {"device": "cpu", "model": "tiny-chat"},
            ],
        },
        "embed.default": {
            "capability": "embed",
            "tiers": [{"model": "embedder"}],
        },
        "stt.default": {"capability": "stt", "tiers": [{"model": "whisper"}]},
    },
}


def make_hardware(
    gpu_total_mb: int = 12288,
    gpu_budget_mb: int = 9000,
    cpu_budget_mb: int = 20000,
):
    """Returns a machine with one GPU (none if `gpu_total_mb` is 0)."""
    devices = []
    gpus = []
    if gpu_total_mb:
        gpus.append(
            hardware.Gpu(
                index=0, name="Fake GPU", total_mb=gpu_total_mb, free_mb=10000
            )
        )
        devices.append(
            hardware.Device(
                id="cuda:0",
                kind="cuda",
                total_mb=gpu_total_mb,
                budget_mb=gpu_budget_mb,
            )
        )
    devices.append(
        hardware.Device(
            id="cpu", kind="cpu", total_mb=32000, budget_mb=cpu_budget_mb
        )
    )
    return hardware.Hardware(
        platform="linux-x86_64",
        cpu_name="Fake CPU",
        cpu_count=8,
        ram_total_mb=32000,
        ram_available_mb=24000,
        gpus=gpus,
        metal=False,
        overridden=False,
        devices=devices,
    )


@dataclasses.dataclass
class FakeHandle:
    base_url: str


class FakeEngine:
    """Pretends to start servers at `http://engine/<key>/v1`.

    Attributes:
        spawned: Key and device of every start.
        stopped: Key of every stop.
        generations: Arguments of every `generate`.
        failure: When set, `generate` fails with it.
        gate: When set, `generate` waits for it before finishing.
    """

    def __init__(self) -> None:
        self.spawned: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.generations: list[dict] = []
        self.failure: str | None = None
        self.gate: threading.Event | None = None

    def estimate(
        self, variant: catalog.Variant, kind: str, context: int
    ) -> int:
        del kind
        return variant.memory.estimate_mb(context)

    async def spawn(
        self, spec: scheduler.LoadSpec, placement: scheduler.Placement
    ) -> FakeHandle:
        self.spawned.append((spec.key, placement.device))
        return FakeHandle(f"http://engine/{spec.key}/v1")

    async def health(self, handle: FakeHandle) -> bool:
        del handle
        return True

    async def stop(self, handle: FakeHandle) -> None:
        self.stopped.append(handle.base_url.split("/")[3])

    async def generate(
        self, handle: FakeHandle, **request: object
    ) -> AsyncIterator[dict]:
        """Draws `n` one-byte "pictures" after two progress events."""
        del handle
        self.generations.append(request)
        yield {"progress": 0.0, "stage": "preparing"}
        while self.gate is not None and not self.gate.is_set():
            await asyncio.sleep(0.01)
        yield {"progress": 0.5, "stage": "sampling"}
        if self.failure:
            raise sdcpp.GenerationError(self.failure)
        yield {"images": [PICTURE] * int(request["n"])}


class FakeNetwork:
    """Serves Hugging Face files, engines and an external upstream.

    Attributes:
        ranges: Range headers seen per file.
        corrupt: Files served with wrong content.
        gated: Repositories answering 401.
        gate: When set, downloads wait for it before sending bytes.
        requests: Requests sent to engines and upstreams.
    """

    def __init__(self) -> None:
        self.ranges: dict[str, str | None] = {}
        self.corrupt: set[str] = set()
        self.gated: set[str] = set()
        self.gate: asyncio.Event | None = None
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "huggingface.test":
            return await self._hf(request)
        self.requests.append(request)
        if request.url.host == "upstream.test":
            return self._upstream(request)
        return self._engine(request)

    async def _hf(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.strip("/").split("/")
        repo, path = "/".join(parts[:2]), "/".join(parts[4:])
        if repo in self.gated:
            return httpx.Response(401)
        if self.gate is not None:
            await self.gate.wait()
        content = FILES[repo][path]
        if path in self.corrupt:
            content = b"x" * len(content)
        header = request.headers.get("range")
        self.ranges[path] = header
        if header:
            start = int(header.removeprefix("bytes=").rstrip("-"))
            return httpx.Response(206, content=content[start:])
        return httpx.Response(200, content=content)

    def _engine(self, request: httpx.Request) -> httpx.Response:
        key, endpoint = request.url.path.split("/v1/")
        key = key.strip("/")
        if endpoint == "chat/completions" and json.loads(request.content).get(
            "stream"
        ):
            chunks = [
                {"choices": [{"delta": {"content": word}}]}
                for word in ("Hel", "lo")
            ]
            stream = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
            return httpx.Response(
                200,
                content=stream + "data: [DONE]\n\n",
                headers={"content-type": "text/event-stream"},
            )
        if endpoint == "audio/speech":
            return httpx.Response(
                200, content=b"RIFF....", headers={"content-type": "audio/wav"}
            )
        replies = {
            "models": {"data": []},
            "chat/completions": {
                "model": key,
                "choices": [{"message": {"content": "Hello"}}],
            },
            "embeddings": {"data": [{"embedding": [0.0] * 8}], "model": key},
            "audio/transcriptions": {"text": "hello", "model": key},
        }
        if endpoint not in replies:
            return httpx.Response(404)
        return httpx.Response(200, json=replies[endpoint])

    def _upstream(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != "Bearer up-key":
            return httpx.Response(401)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        body = json.loads(request.content)
        return httpx.Response(200, json={"upstream_model": body["model"]})


@pytest.fixture
def network() -> FakeNetwork:
    return FakeNetwork()


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def catalog_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    directory = tmp_path / "catalog"
    directory.mkdir()
    # JSON is YAML, and keeps the hashes computed above.
    (directory / "test.yaml").write_text(json.dumps(CATALOG))
    return directory


@pytest.fixture
def data_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "data"


@pytest.fixture
def machine() -> hardware.Hardware:
    return make_hardware()


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch,
    catalog_dir: pathlib.Path,
    data_dir: pathlib.Path,
    machine: hardware.Hardware,
    engine: FakeEngine,
    network: FakeNetwork,
) -> Iterator[testclient.TestClient]:
    """Yields an authenticated client of a running service."""
    monkeypatch.setenv("BLOOM_MODELS_TOKEN", TOKEN)
    monkeypatch.setenv("BLOOM_MODELS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BLOOM_MODELS_CATALOG_DIR", str(catalog_dir))
    monkeypatch.setenv("BLOOM_MODELS_HF_ENDPOINT", HF)
    config.get_settings.cache_clear()

    def make_runtime(settings: config.Settings) -> runtime.Runtime:
        return runtime.Runtime(
            settings,
            catalog.load([settings.catalog_dir]),
            machine,
            engines={"llamacpp": engine, "speech": engine, "sdcpp": engine},
            transport=httpx.MockTransport(network),
        )

    app = main.create_app(make_runtime)
    with testclient.TestClient(
        app, headers={"Authorization": f"Bearer {TOKEN}"}
    ) as test_client:
        yield test_client
    config.get_settings.cache_clear()


def download(client: testclient.TestClient, variant: str) -> dict:
    """Downloads a variant through the API and waits for the end."""
    started = client.post("/downloads", json={"variant": variant}).json()
    for _ in range(200):
        downloads = client.get("/downloads").json()
        current = next(d for d in downloads if d["id"] == started["id"])
        if current["status"] != "running":
            return current
        time.sleep(0.01)
    raise AssertionError("download did not finish")
