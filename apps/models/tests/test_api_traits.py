"""Tests of a llama.cpp variant's declared traits, through the API.

`seer-q4` is split in two shards, has a vision projector, a fixed window,
a quantized KV cache, experts that may run from RAM and sampling defaults.
"""

import json
import pathlib

from fastapi import testclient
import pytest

from app import hardware
from tests import conftest

_CHAT = {"messages": [{"role": "user", "content": "Hi"}]}


def _bind(client: testclient.TestClient, role: str = "notes.seer") -> None:
    assert conftest.download(client, "seer-q4")["status"] == "completed"
    assert client.put(f"/roles/{role}", json={"variant": "seer-q4"}).is_success


def test_shards_and_projector_download_once_for_every_window(
    client: testclient.TestClient, data_dir: pathlib.Path
) -> None:
    result = conftest.download(client, "seer-q4")
    blobs = data_dir / "blobs" / "sha256"

    assert result["status"] == "completed"
    assert result["bytes_total"] == sum(
        len(content) for content in conftest.FILES["org/seer"].values()
    )
    assert len(list(blobs.iterdir())) == 4
    for path in conftest.FILES["org/seer"]:
        assert (data_dir / "models" / "seer-q4" / path).is_symlink()

    # The smaller window uses the same files: deleting one variant frees
    # nothing while the other is complete, and storage says so.
    stored = {
        v["variant"]: v for v in client.get("/storage").json()["variants"]
    }
    assert stored["seer-q4"]["bytes"] == result["bytes_total"]
    assert stored["seer-q4"]["frees_bytes"] == 0
    assert stored["seer-q4-1k"]["frees_bytes"] == 0
    assert client.delete("/storage/seer-q4").json()["freed_bytes"] == 0
    assert len(list(blobs.iterdir())) == 4
    # Reclaiming deletes what no role uses.
    assert client.post("/storage/reclaim").is_success
    assert list(blobs.iterdir()) == []


def test_llama_server_gets_the_first_shard_the_projector_and_the_traits(
    client: testclient.TestClient,
) -> None:
    _bind(client)
    rt = client.app.state.runtime

    spec = rt.spec(rt.state.binding("notes.seer"))

    engine_config = spec.config
    assert engine_config.model_path.name == "seer-00001-of-00002.gguf"
    assert engine_config.projector.name == "mmproj.gguf"
    # Its own window, not Bloom's setting.
    assert engine_config.context == 2048
    assert engine_config.one_window
    assert engine_config.kv_cache == "q4_0"
    assert engine_config.experts.layers == 4


@pytest.mark.parametrize(
    ("thinking", "expected"),
    [
        (None, {"temperature": 1.0, "top_k": 20}),
        (True, {"temperature": 1.0, "top_k": 20}),
        (False, {"temperature": 0.2, "presence_penalty": 1.5}),
    ],
)
def test_sampling_defaults_fill_in_what_a_request_does_not_set(
    client: testclient.TestClient,
    network: conftest.FakeNetwork,
    thinking: bool | None,
    expected: dict[str, float],
) -> None:
    _bind(client)
    body = {**_CHAT, "model": "notes.seer"}
    if thinking is not None:
        body["thinking"] = thinking
    if thinking is False:
        body["temperature"] = 0.2

    assert client.post("/v1/chat/completions", json=body).is_success

    sent = json.loads(network.requests[-1].content)
    assert {name: sent.get(name) for name in expected} == expected
    other = {"presence_penalty"} if thinking is not False else {"top_k"}
    assert not other & sent.keys()


def test_a_model_without_sampling_defaults_gets_none(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    assert conftest.download(client, "tiny-q4")["status"] == "completed"
    client.put("/roles/notes.tiny", json={"variant": "tiny-q4"})

    client.post("/v1/chat/completions", json={**_CHAT, "model": "notes.tiny"})

    assert "temperature" not in json.loads(network.requests[-1].content)


def test_a_window_no_device_can_hold_is_refused_saying_so(
    client: testclient.TestClient,
) -> None:
    _bind(client)
    rt = client.app.state.runtime
    rt.hardware = conftest.make_hardware(gpu_budget_mb=1000)

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.seer"}
    )

    assert response.status_code == 503
    assert (
        "with its fixed 2,048-token context window"
        in (response.json()["detail"])
    )


def test_a_window_no_device_can_hold_names_a_smaller_one(
    client: testclient.TestClient,
) -> None:
    _bind(client)
    rt = client.app.state.runtime
    # Room for the 1,024-token window (7,024 MiB), not the 2,048 (8,048).
    rt.hardware = conftest.make_hardware(gpu_budget_mb=7500)

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.seer"}
    )

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Seer does not fit on any device of this machine with its fixed "
        "2,048-token context window. Bind its 1,024-token variant "
        "(seer-q4-1k) or a smaller model to the role."
    )


def test_a_window_the_gpu_cannot_hold_now_is_refused_saying_so(
    client: testclient.TestClient,
) -> None:
    _bind(client)
    rt = client.app.state.runtime

    def crowded(device: str, pids: object) -> hardware.Usage:
        del pids  # Unused.
        if device == "cpu":
            return hardware.Usage(total_mb=20_000, used_mb=0, held_mb={})
        return hardware.Usage(total_mb=9512, used_mb=8000, held_mb={})

    rt.scheduler._read_usage = crowded

    response = client.post(
        "/v1/chat/completions", json={**_CHAT, "model": "notes.seer"}
    )

    assert response.status_code == 503
    assert response.json()["detail"].startswith(
        "Seer cannot load with its fixed 2,048-token context window: it "
        "needs 7.9 GB on the GPU, where other programs use 7.8 GB"
    )


def test_a_role_says_the_window_its_model_runs_with(
    client: testclient.TestClient,
) -> None:
    _bind(client)

    roles = {role["role"]: role for role in client.get("/roles").json()}

    assert roles["notes.seer"]["plan"]["context"] == 2048
    # Bloom's setting, capped at the model's maximum.
    assert roles["chat.default"]["plan"]["context"] == 4096
