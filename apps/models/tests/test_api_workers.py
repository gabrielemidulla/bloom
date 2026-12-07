"""Tests of Bloom workers: another model manager that draws for this one.

The worker is a second model manager running in this process, with its own
data directory, engine and network; this one reaches it at `worker.test`
through the fake network, so every request takes the real path both ways.
"""

import asyncio
from collections.abc import Callable, Iterator
import json
import pathlib

from fastapi import testclient
import httpx
import pytest

from app import catalog
from app import config
from app import main
from app import providers
from app import runtime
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
    "x-bloom-unnamed",
)


class _Worker:
    """A second model manager, with what a test sees of it.

    Attributes:
        client: Its API, without core's token.
        engine: Its engine, which draws.
        sent: Every request this Bloom sent it.
        down: Whether it cannot be reached.
        rotated: Whether its token changed since it was added.
    """

    def __init__(self, client: testclient.TestClient, engine: object) -> None:
        self.client = client
        self.engine = engine
        self.sent: list[httpx.Request] = []
        self.down = False
        self.rotated = False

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
        reply = self.client.request(
            request.method,
            request.url.path,
            params=request.url.params,
            headers=headers,
            content=request.content,
        )
        kept = ("content-type", "retry-after")
        return httpx.Response(
            reply.status_code,
            headers={k: v for k, v in reply.headers.items() if k in kept},
            content=reply.content,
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
    assert client.get("/providers/worker").json()["status"] == "unreachable"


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
            headers=auth | {"X-Bloom-Variant": variant},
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
    assert response.json()["code"] == "not_a_worker"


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


def test_pull_of_an_unknown_variant_stops_the_start(
    catalog_dir: pathlib.Path, data_dir: pathlib.Path
) -> None:
    rt = _runtime(catalog_dir, data_dir, "painter-q4,nope")

    with pytest.raises(ValueError, match="BLOOM_MODELS_PULL names nope"):
        asyncio.run(rt.start())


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
