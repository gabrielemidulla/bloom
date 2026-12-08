"""Shared fixtures: a small catalog, fake hardware, engines and network.

The API runs for real; only the edges are fake: Hugging Face and the engine
servers are an `httpx.MockTransport`, and engines spawn nothing.
"""

import asyncio
import base64
from collections.abc import AsyncIterator, Callable, Iterator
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
from app import ledger
from app import main
from app import runtime
from app import scheduler
from app.engines import sdcpp

TOKEN = "test-token"
# A whole PNG, one grey pixel: what a worker answers is read as one.
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x00\x00\x00\x00:~\x9bU\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00\x02"
    b"\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)
PICTURE = base64.b64encode(PNG).decode()
HF = "https://huggingface.test"
REVISION = "0123456789abcdef0123456789abcdef01234567"

# Repository files served by the fake Hugging Face.
FILES = {
    "org/tiny-chat": {
        "tiny-q4.gguf": b"q4 weights " * 300,
        "tiny-q8.gguf": b"q8 weights " * 600,
    },
    "org/big-chat": {"big.gguf": b"big weights " * 100},
    # A model split in two shards, with a vision projector.
    "org/seer": {
        "seer-00001-of-00002.gguf": b"seer one " * 100,
        "seer-00002-of-00002.gguf": b"seer two " * 100,
        "mmproj.gguf": b"projector " * 100,
        "chat_template.jinja": b"{{ messages }}",
    },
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


def _model(
    model_id: str, capability: str, variants: list, **extra: object
) -> dict:
    return {
        "id": model_id,
        "name": model_id.replace("-", " ").title(),
        "capability": capability,
        "license": {"spdx": "Apache-2.0", "commercial": True},
        "description": "A test model.",
        "variants": variants,
        **extra,
    }


# A mixture of experts with vision, split in two shards.
_SEER = {
    **_variant("seer-q4", "org/seer", [], 6000, ["cuda"]),
    "source": {
        "hf_repo": "org/seer",
        "revision": REVISION,
        "files": [
            _file("org/seer", "seer-00002-of-00002.gguf"),
            _file("org/seer", "seer-00001-of-00002.gguf"),
            _file("org/seer", "mmproj.gguf", component="mmproj"),
            # A sidecar llama-server must never be given as the model.
            _file("org/seer", "chat_template.jinja"),
        ],
    },
    "memory": {
        "weights_mb": 6000,
        "per_1k_ctx_mb": 1000,
        "experts": {"layers": 4, "layer_mb": 1000},
        "ram_mb": 500,
    },
    "context": 2048,
    "kv_cache": "q4_0",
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
                    "memory": {
                        "weights_mb": 6500,
                        "min_mb": 2000,
                        "one_piece": True,
                        "ref_first_mb": 500,
                        "ref_mb": 1500,
                    },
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
            # Every feature, so the endpoint's checks can be reached.
            image={
                "size": 512,
                "steps": 4,
                "max_steps": 8,
                "max_cfg_scale": 5,
                "negative_prompt": True,
                "samplers": ["euler", "euler_a"],
                "schedulers": ["discrete", "karras"],
                "scheduler": "discrete",
                "init_image": True,
                "strength": 0.75,
                "mask": True,
                "ref_images": 2,
                "clip_skip": 12,
                "model_sampling": "sd3",
            },
        ),
        _model(
            "seer",
            "chat",
            [
                _SEER,
                # The same files with a smaller window.
                {**_SEER, "id": "seer-q4-1k", "context": 1024, "quality": 0},
            ],
            features=["tools", "vision"],
            context_max=4096,
            sampling={
                "thinking": {"temperature": 1.0, "top_k": 20},
                "non_thinking": {"temperature": 0.7, "presence_penalty": 1.5},
            },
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
) -> hardware.Hardware:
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
    pid: int = 0
    exited: bool = False


def quiet_usage(
    machine: hardware.Hardware,
) -> scheduler.ReadUsage:
    """Returns device readings with nothing else running: budgets apply."""
    reserves = {"cpu": hardware.RAM_RESERVE_MB}

    def usage(device: str, pids: object) -> hardware.Usage | None:
        del pids  # Unused.
        for each in machine.devices:
            if each.id == device:
                reserve = reserves.get(device, hardware.GPU_RESERVE_MB)
                return hardware.Usage(
                    total_mb=each.budget_mb + reserve, used_mb=0, held_mb={}
                )
        return None

    return usage


class FakeEngine:
    """Pretends to start servers at `http://engine/<key>/v1`.

    Attributes:
        ram_mb: RAM an instance on a GPU holds; none.
        spawned: Key and device of every start.
        grants: Memory granted to every start.
        stopped: Key of every stop.
        generations: Arguments of every `generate`.
        failure: When set, `generate` fails with it.
        gate: When set, `generate` waits for it before finishing.
        loading: When set, a load lasts until it is set.
        fail_load: Whether a load fails once `loading` is set.
    """

    ram_mb = 0

    def __init__(self) -> None:
        self.spawned: list[tuple[str, str]] = []
        self.grants: list[int] = []
        self.stopped: list[str] = []
        self.generations: list[dict] = []
        self.failure: str | None = None
        self.gate: threading.Event | None = None
        self.loading: threading.Event | None = None
        self.fail_load = False

    def need(
        self,
        variant: catalog.Variant,
        kind: str,
        context: int,
        learned_mb: int | None = None,
    ) -> ledger.Need:
        want = learned_mb or variant.memory.estimate_mb(context)
        least = want if kind == "cpu" else variant.memory.min_mb or want
        return ledger.Need(
            want, min(least, want), 0 if kind == "cpu" else self.ram_mb
        )

    def learns(self, instance: ledger.Instance) -> bool:
        """Learns as the engine it stands in for would: only llama-server."""
        return instance.spec.engine == "llamacpp"

    async def spawn(
        self, spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> FakeHandle:
        self.spawned.append((spec.key, device))
        self.grants.append(grant_mb)
        return FakeHandle(f"http://engine/{spec.key}/v1")

    async def health(self, handle: FakeHandle) -> bool:
        del handle
        while self.loading is not None and not self.loading.is_set():
            await asyncio.sleep(0.01)
        if self.fail_load:
            raise RuntimeError("out of memory")
        return True

    async def stop(self, handle: FakeHandle, keep: bool) -> None:
        del keep  # Unused.
        self.stopped.append(handle.base_url.split("/")[3])

    async def generate(
        self, handle: FakeHandle, **request: object
    ) -> AsyncIterator[dict]:
        """Draws `n` tiny pictures after two progress events.

        With `previews`, a preview of the latent comes with the second.
        """
        del handle
        self.generations.append(request)
        yield {"progress": 0.0, "stage": "preparing"}
        while self.gate is not None and not self.gate.is_set():
            await asyncio.sleep(0.01)
        yield {"progress": 0.5, "stage": "sampling"}
        if request.get("previews"):
            yield {
                "preview": {
                    "index": 0,
                    "pass": 1,
                    "step": 1,
                    "total_steps": 2,
                    "b64_json": PICTURE,
                }
            }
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
        self.cloud = FakeCloud()
        # The library's sources, where a test serves them.
        self.sources: Callable[[httpx.Request], httpx.Response | None] = (
            lambda request: None
        )

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if (answer := self.sources(request)) is not None:
            return answer
        if request.url.host == "huggingface.test":
            return await self._hf(request)
        self.requests.append(request)
        if request.url.host == "upstream.test":
            return self._upstream(request)
        if request.url.host == "down.test":
            raise httpx.ConnectError("no route to host")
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
        return self.cloud(request)


UPSTREAM_KEY = "sk-up-key-0123456789"


class _Stream(httpx.AsyncByteStream):
    """A response body sent in pieces, which may fail or be dropped."""

    def __init__(self, pieces: list[bytes], fail: Exception | None) -> None:
        self._pieces = pieces
        self._fail = fail
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self._pieces:
            yield piece
        if self._fail is not None:
            raise self._fail

    async def aclose(self) -> None:
        self.closed = True


class FakeCloud:
    """An OpenAI-compatible provider at `upstream.test`, not always kind.

    Attributes:
        models: The model ids it lists, as chat models.
        others: More entries its model list has, as they are.
        not_chat: Model ids it refuses chat completions for, as OpenAI
            refuses a model that is not a chat model.
        key: The key it wants; None takes requests without one.
        failure: A status every chat completion answers with, if set.
        headers: Headers of that failure.
        redirect: Where every request is redirected to (307), if set.
        down: Whether it cannot be reached at all.
        slow: Whether it takes too long to answer.
        cut: Stream chunks sent before the connection drops, if set.
        error_event: An `error` event it sends midway through a stream.
        streams: The streamed bodies it sent, to see which were closed.
    """

    def __init__(self) -> None:
        self.models = ["gpt-x", "models/gem-y"]
        self.others: list[dict] = []
        self.not_chat: list[str] = []
        self.key: str | None = UPSTREAM_KEY
        self.failure: int | None = None
        self.headers: dict[str, str] = {}
        self.redirect: str | None = None
        self.down = False
        self.slow = False
        self.cut: int | None = None
        self.error_event: dict | None = None
        self.streams: list[_Stream] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused")
        if self.slow:
            raise httpx.ReadTimeout("no answer")
        if self.redirect:
            return httpx.Response(307, headers={"location": self.redirect})
        native = "pageSize" in request.url.params  # Gemini's own API.
        sent = request.headers.get("authorization")
        if native:
            sent = request.headers.get("x-goog-api-key")
        wanted = self.key if native else f"Bearer {self.key}"
        if self.key is not None and sent != wanted:
            # Some providers quote the key they refuse.
            return httpx.Response(
                401,
                json={"error": {"message": f"Incorrect API key: {sent}"}},
            )
        path = request.url.path
        if path.endswith("/models") and native:
            entries = [
                {
                    "name": model,
                    "supportedGenerationMethods": ["generateContent"],
                }
                for model in self.models
            ]
            return httpx.Response(200, json={"models": entries + self.others})
        if path.endswith("/models"):
            entries = [{"id": model} for model in self.models]
            return httpx.Response(200, json={"data": entries + self.others})
        if path.endswith("/key"):
            return httpx.Response(200, json={"data": {"label": "test"}})
        return self._chat(request)

    def _chat(self, request: httpx.Request) -> httpx.Response:
        if self.failure:
            return httpx.Response(
                self.failure,
                json={"error": {"message": f"No ({UPSTREAM_KEY})"}},
                headers=self.headers,
            )
        body = json.loads(request.content)
        if body["model"] in self.not_chat:
            # OpenAI's answer, word for word; its `code` is null.
            error = {
                "message": "This is not a chat model and thus not "
                "supported in the v1/chat/completions endpoint. Did you "
                "mean to use v1/completions?",
                "type": "invalid_request_error",
                "param": "model",
                "code": None,
            }
            return httpx.Response(404, json={"error": error})
        if body["model"] not in [
            m.removeprefix("models/") for m in self.models
        ]:
            return httpx.Response(
                404, json={"error": {"message": "The model does not exist"}}
            )
        usage = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
        if not body.get("stream"):
            message: dict = {"role": "assistant", "content": "Hello"}
            message["reasoning"] = "Thought."
            if body.get("tools"):
                message["tool_calls"] = [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "f", "arguments": "{}"},
                    }
                ]
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "choices": [{"index": 0, "message": message}],
                    "usage": usage,
                },
            )
        return self._stream(body, usage)

    def _stream(self, body: dict, usage: dict) -> httpx.Response:
        chunks: list[dict] = [
            {"choices": [{"index": 0, "delta": {"reasoning": "Thought."}}]},
            {"choices": [{"index": 0, "delta": {"content": "Hel"}}]},
            {"choices": [{"index": 0, "delta": {"content": "lo"}}]},
        ]
        if self.error_event is not None:
            chunks.insert(2, self.error_event)
        if (body.get("stream_options") or {}).get("include_usage"):
            chunks.append({"choices": [], "usage": usage})
        events = [f"data: {json.dumps(c)}\n\n".encode() for c in chunks]
        fail = None
        if self.cut is not None:
            events, fail = events[: self.cut], httpx.ReadError("reset")
        else:
            events.append(b"data: [DONE]\n\n")
        # Pieces that split events, and lines, anywhere.
        whole = b"".join(events)
        pieces = [whole[i : i + 7] for i in range(0, len(whole), 7)]
        stream = _Stream(pieces, fail)
        self.streams.append(stream)
        return httpx.Response(
            200, stream=stream, headers={"content-type": "text/event-stream"}
        )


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
    monkeypatch.setenv("BLOOM_MODELS_SECRET_KEY", "test-secret")
    config.get_settings.cache_clear()

    def make_runtime(settings: config.Settings) -> runtime.Runtime:
        return runtime.Runtime(
            settings,
            catalog.load([settings.catalog_dir]),
            machine,
            engines={"llamacpp": engine, "speech": engine, "sdcpp": engine},
            transport=httpx.MockTransport(network),
            usage=quiet_usage(machine),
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
