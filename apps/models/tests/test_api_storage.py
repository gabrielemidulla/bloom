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
