"""Tests of the runtime endpoints: loaded instances, pin, unload."""

from fastapi import testclient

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
