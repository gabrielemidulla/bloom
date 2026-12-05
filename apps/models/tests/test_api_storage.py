"""Tests of storage reporting and reclaiming."""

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
