"""Tests of the runtime endpoints: loaded instances, pin, unload."""

import dataclasses

from fastapi import testclient
import pytest

from app import hardware
from app import resolve
from tests import conftest

_CHAT = {
    "model": "chat.default",
    "messages": [{"role": "user", "content": "Hi"}],
}


def _load_chat(client: testclient.TestClient) -> None:
    conftest.download(client, "tiny-q4")
    client.put("/roles/chat.default", json={"variant": "tiny-q4"})
    client.post("/v1/chat/completions", json=_CHAT)


def test_nothing_is_loaded_at_start(client: testclient.TestClient) -> None:
    assert client.get("/loaded").json() == []


def test_pin_and_unpin(client: testclient.TestClient) -> None:
    _load_chat(client)

    pinned = client.post("/loaded/tiny-q4/pin", json={"pinned": True})
    unpinned = client.post("/loaded/tiny-q4/pin", json={"pinned": False})

    assert pinned.json()["pinned"] is True
    assert pinned.json()["unloads_in"] is None
    assert unpinned.json()["pinned"] is False


def test_unload_stops_the_engine(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _load_chat(client)

    response = client.post("/loaded/tiny-q4/unload")

    assert response.status_code == 204
    assert engine.stopped == ["tiny-q4"]
    assert client.get("/loaded").json() == []


def test_unknown_instance_is_404(client: testclient.TestClient) -> None:
    unload = client.post("/loaded/nope/unload")
    pin = client.post("/loaded/nope/pin", json={"pinned": True})

    assert unload.status_code == pin.status_code == 404
    assert unload.json()["code"] == "instance_not_found"


def _measure_as(
    monkeypatch: pytest.MonkeyPatch,
    client: testclient.TestClient,
    mb: int,
    *,
    exactly: bool = True,
) -> None:
    """Has each loaded engine hold `mb`, attributed to it or not."""
    rt = client.app.state.runtime
    quiet = rt.scheduler._read_usage

    def usage(device: str, pids: object) -> hardware.Usage | None:
        reading = quiet(device, pids)
        if reading is None:
            return None
        if exactly:
            return dataclasses.replace(reading, held_mb=dict.fromkeys(pids, mb))
        loaded = [
            instance
            for instance in rt.scheduler.instances()
            if instance.handle and instance.placement.device == device
        ]
        return dataclasses.replace(
            reading, used_mb=mb * len(loaded), held_mb=None
        )

    monkeypatch.setattr(rt.scheduler, "_read_usage", usage)


def test_an_idle_picture_engine_never_shrinks_its_next_budget(
    monkeypatch: pytest.MonkeyPatch,
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
) -> None:
    conftest.download(client, "painter-q4")
    client.put("/roles/image.default", json={"variant": "painter-q4"})
    # After its 64-pixel warm-up sd-server holds little more than weights.
    _measure_as(monkeypatch, client, 4433)
    picture = {"model": "image.default", "prompt": "a fox"}

    client.post("/v1/images/generations", json=picture)
    loaded = client.get("/loaded").json()[0]
    client.post("/loaded/painter-q4/unload")
    client.post("/v1/images/generations", json=picture)

    assert (loaded["measured_mb"], loaded["reserved_mb"]) == (4433, 6500)
    assert engine.grants == [6500, 6500]


@pytest.mark.parametrize(
    ("measured", "exactly", "next_mb"),
    [
        (1200, True, 1200),
        (1200, False, 1200),
        # Above 1.5 times the prior: kept, at 1.5 times.
        (2000, True, 1500),
        # Below it only when the driver attributed it to the process.
        (800, True, 800),
        (800, False, 1000),
        # Below 0.6 times: more likely a broken measurement.
        (200, True, 1000),
    ],
)
def test_a_chat_model_learns_its_footprint_within_bounds(
    monkeypatch: pytest.MonkeyPatch,
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    measured: int,
    exactly: bool,
    next_mb: int,
) -> None:
    _measure_as(monkeypatch, client, measured, exactly=exactly)
    _load_chat(client)
    reserved = client.get("/loaded").json()[0]["reserved_mb"]

    client.post("/loaded/tiny-q4/unload")
    client.post("/v1/chat/completions", json=_CHAT)

    assert reserved == 1000
    assert engine.grants == [1000, next_mb]


def test_nothing_is_learned_from_a_load_granted_less_than_its_want(
    client: testclient.TestClient,
) -> None:
    _load_chat(client)
    rt = client.app.state.runtime
    loaded = rt.scheduler.get("tiny-q4")
    need = dataclasses.replace(loaded.placement.need, min_mb=500)
    short = dataclasses.replace(
        loaded,
        placement=dataclasses.replace(loaded.placement, need=need),
        reserved_mb=800,
        measured_mb=800,
        measured_exactly=True,
    )

    context = resolve.context_for(rt.facts(), rt.catalog.variant("tiny-q4")[0])

    # What it holds in less says nothing of what it wants.
    rt._learn(short)
    assert rt.state.footprint_mb("tiny-q4", "cuda", context) is None
    rt._learn(dataclasses.replace(short, reserved_mb=1000))
    assert rt.state.footprint_mb("tiny-q4", "cuda", context) == 800


def test_a_speech_model_never_learns_its_footprint(
    monkeypatch: pytest.MonkeyPatch,
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
) -> None:
    conftest.download(client, "whisper-ct2")
    client.put("/roles/stt.default", json={"variant": "whisper-ct2"})
    # Idle, the worker holds less than a long recording needs.
    _measure_as(monkeypatch, client, 150)
    form = {
        "data": {"model": "stt.default"},
        "files": {"file": ("a.wav", b"RIFF", "audio/wav")},
    }

    client.post("/v1/audio/transcriptions", **form)
    client.post("/loaded/whisper-ct2/unload")
    client.post("/v1/audio/transcriptions", **form)

    assert engine.grants == [200, 200]


def test_a_chat_model_on_a_gpu_reserves_ram_too(
    monkeypatch: pytest.MonkeyPatch,
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
) -> None:
    monkeypatch.setattr(engine, "ram_mb", 1324)
    _load_chat(client)

    rt = client.app.state.runtime
    assert engine.spawned == [("tiny-q4", "cuda:0")]
    assert rt.scheduler.used_mb("cpu") == 1324
