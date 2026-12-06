"""Tests of storage reporting and reclaiming."""

import asyncio
import hashlib
import pathlib

from fastapi import testclient

from tests import conftest


def test_storage_reports_variants_and_what_is_reclaimable(
    client: testclient.TestClient,
) -> None:
    conftest.download(client, "tiny-q4")
    conftest.download(client, "whisper-ct2")
    client.put("/roles/chat.default", json={"variant": "tiny-q4"})

    body = client.get("/storage").json()

    by_variant = {v["variant"]: v for v in body["variants"]}
    assert by_variant["tiny-q4"]["roles"] == ["chat.default"]
    assert by_variant["tiny-q4"]["reclaimable"] is False
    assert by_variant["whisper-ct2"]["reclaimable"] is True
    whisper = sum(len(c) for c in conftest.FILES["org/whisper"].values())
    assert body["reclaimable_bytes"] == whisper
    # Its files are its own: removing it frees them all.
    assert by_variant["whisper-ct2"]["frees_bytes"] == whisper
    assert body["disk_free_bytes"] > 0


def test_reclaim_keeps_bound_variants_and_frees_the_rest(
    client: testclient.TestClient, data_dir: pathlib.Path
) -> None:
    conftest.download(client, "tiny-q4")
    conftest.download(client, "whisper-ct2")
    client.put("/roles/chat.default", json={"variant": "tiny-q4"})
    partial = data_dir / "blobs" / "sha256" / f"{'0' * 64}.partial"
    partial.write_bytes(b"abc")

    freed = client.post("/storage/reclaim").json()

    whisper = sum(len(c) for c in conftest.FILES["org/whisper"].values())
    assert freed == {"freed_bytes": whisper + 3, "removed_files": 3}
    variants = [v["variant"] for v in client.get("/storage").json()["variants"]]
    assert variants == ["tiny-q4"]
    assert not (data_dir / "models" / "whisper-ct2").exists()


def test_storage_counts_unfinished_downloads_as_partial(
    client: testclient.TestClient,
    data_dir: pathlib.Path,
    network: conftest.FakeNetwork,
) -> None:
    files = conftest.FILES["org/whisper"]
    blobs = data_dir / "blobs" / "sha256"
    config = hashlib.sha256(files["config.json"]).hexdigest()
    model = hashlib.sha256(files["model.bin"]).hexdigest()
    (blobs / config).write_bytes(files["config.json"])
    (blobs / f"{model}.partial").write_bytes(files["model.bin"][:100])

    idle = client.get("/storage").json()
    network.gate = asyncio.Event()  # Never set: the download hangs.
    client.post("/downloads", json={"variant": "whisper-ct2"})
    downloading = client.get("/storage").json()

    whisper = idle["variants"][0]
    size = len(files["config.json"]) + 100
    assert (whisper["complete"], whisper["bytes"]) == (False, size)
    assert idle["partial_bytes"] == size
    assert whisper["reclaimable"] is True
    assert idle["reclaimable_bytes"] == size
    assert downloading["variants"][0]["reclaimable"] is False
    assert downloading["reclaimable_bytes"] == 0


def test_storage_lists_no_space_for_files_shared_with_complete_variants(
    client: testclient.TestClient,
) -> None:
    conftest.download(client, "whisper-ct2")

    body = client.get("/storage").json()

    assert [v["variant"] for v in body["variants"]] == ["whisper-ct2"]
    assert body["partial_bytes"] == 0


def test_delete_stored_variant_frees_its_files(
    client: testclient.TestClient, data_dir: pathlib.Path
) -> None:
    conftest.download(client, "whisper-ct2")

    response = client.delete("/storage/whisper-ct2")

    whisper = sum(len(c) for c in conftest.FILES["org/whisper"].values())
    assert response.json() == {"freed_bytes": whisper, "removed_files": 2}
    assert client.get("/storage").json()["variants"] == []
    assert not (data_dir / "models" / "whisper-ct2").exists()
    assert client.get("/downloads").json() == []


def test_delete_stored_variant_discards_a_partial_download(
    client: testclient.TestClient, data_dir: pathlib.Path
) -> None:
    model = conftest.FILES["org/whisper"]["model.bin"]
    blobs = data_dir / "blobs" / "sha256"
    partial = blobs / f"{hashlib.sha256(model).hexdigest()}.partial"
    partial.write_bytes(model[:100])

    response = client.delete("/storage/whisper-ct2")

    assert response.json() == {"freed_bytes": 100, "removed_files": 1}
    assert not partial.exists()


def test_delete_stored_variant_refuses_a_bound_one(
    client: testclient.TestClient,
) -> None:
    conftest.download(client, "tiny-q4")
    client.put("/roles/chat.default", json={"variant": "tiny-q4"})

    response = client.delete("/storage/tiny-q4")

    assert response.status_code == 409
    assert response.json()["code"] == "variant_in_use"
    assert "chat.default" in response.json()["detail"]
    assert client.get("/storage").json()["variants"][0]["complete"] is True


def test_delete_stored_variant_refuses_a_running_download(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    network.gate = asyncio.Event()  # Never set: the download hangs.
    client.post("/downloads", json={"variant": "whisper-ct2"})

    response = client.delete("/storage/whisper-ct2")

    assert response.status_code == 409
    assert response.json()["code"] == "variant_downloading"


def test_delete_stored_variant_refuses_a_loaded_one(
    client: testclient.TestClient,
) -> None:
    conftest.download(client, "tiny-q4")
    client.put("/roles/chat.default", json={"variant": "tiny-q4"})
    client.post(
        "/v1/chat/completions",
        json={
            "model": "chat.default",
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )
    client.put("/roles/chat.default", json={"variant": "tiny-q8"})

    response = client.delete("/storage/tiny-q4")

    assert response.status_code == 409
    assert response.json()["code"] == "variant_loaded"


def test_delete_stored_variant_of_an_unknown_one(
    client: testclient.TestClient,
) -> None:
    response = client.delete("/storage/nope")

    assert response.status_code == 404
    assert response.json()["code"] == "variant_not_found"
