"""Tests of downloads: verification, resume, errors, cancel."""

import asyncio
import hashlib
import os
import pathlib

from fastapi import testclient

from app import store
from tests import conftest


def _sha(repo: str, path: str) -> str:
    return hashlib.sha256(conftest.FILES[repo][path]).hexdigest()


def test_create_download_stores_verified_blobs_by_name(
    client: testclient.TestClient, data_dir: pathlib.Path
) -> None:
    result = conftest.download(client, "whisper-ct2")

    assert result["status"] == "completed"
    assert result["bytes_done"] == result["bytes_total"]
    sha = _sha("org/whisper", "model.bin")
    assert (data_dir / "blobs" / "sha256" / sha).exists()
    link = data_dir / "models" / "whisper-ct2" / "model.bin"
    assert link.is_symlink()
    assert link.read_bytes() == conftest.FILES["org/whisper"]["model.bin"]
    assert not os.path.isabs(os.readlink(link))


def test_download_resumes_a_partial_file(
    client: testclient.TestClient,
    data_dir: pathlib.Path,
    network: conftest.FakeNetwork,
) -> None:
    content = conftest.FILES["org/tiny-chat"]["tiny-q4.gguf"]
    sha = _sha("org/tiny-chat", "tiny-q4.gguf")
    (data_dir / "blobs" / "sha256" / f"{sha}.partial").write_bytes(
        content[:1000]
    )

    result = conftest.download(client, "tiny-q4")

    assert result["status"] == "completed"
    assert network.ranges["tiny-q4.gguf"] == "bytes=1000-"
    assert (data_dir / "blobs" / "sha256" / sha).read_bytes() == content


def test_plan_and_download_count_only_what_is_left_to_fetch(
    client: testclient.TestClient, data_dir: pathlib.Path
) -> None:
    files = conftest.FILES["org/whisper"]
    blobs = data_dir / "blobs" / "sha256"
    (blobs / _sha("org/whisper", "config.json")).write_bytes(
        files["config.json"]
    )
    (blobs / f"{_sha('org/whisper', 'model.bin')}.partial").write_bytes(
        files["model.bin"][:100]
    )
    left = len(files["model.bin"]) - 100

    plan = client.post(
        "/plan", json={"slots": [{"role": "a.ears", "capability": "stt"}]}
    ).json()
    result = conftest.download(client, "whisper-ct2")

    assert plan["download_bytes"] == plan["slots"][0]["download_bytes"] == left
    assert result["bytes_done"] == result["bytes_total"] == left


def test_download_with_wrong_hash_fails_and_discards(
    client: testclient.TestClient,
    data_dir: pathlib.Path,
    network: conftest.FakeNetwork,
) -> None:
    network.corrupt.add("tiny-q4.gguf")

    result = conftest.download(client, "tiny-q4")

    assert result["status"] == "failed"
    assert "did not match the catalog" in result["error"]
    assert list((data_dir / "blobs" / "sha256").iterdir()) == []


def test_gated_repository_explains_the_token(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    network.gated.add("org/tiny-chat")

    result = conftest.download(client, "tiny-q4")

    assert result["status"] == "failed"
    assert "BLOOM_MODELS_HF_TOKEN" in result["error"]


def test_present_variant_completes_without_network(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    conftest.download(client, "tiny-q4")
    network.ranges.clear()

    result = conftest.download(client, "tiny-q4")

    assert result["status"] == "completed"
    assert network.ranges == {}


def test_unknown_variant_is_404(client: testclient.TestClient) -> None:
    response = client.post("/downloads", json={"variant": "nope"})

    assert response.status_code == 404
    assert response.json()["code"] == "variant_not_found"


def test_list_downloads_newest_first(client: testclient.TestClient) -> None:
    first = conftest.download(client, "tiny-q4")
    second = conftest.download(client, "whisper-ct2")

    listed = client.get("/downloads").json()

    assert [d["id"] for d in listed] == [second["id"], first["id"]]


def test_cancel_download_stops_a_running_one(
    client: testclient.TestClient, network: conftest.FakeNetwork
) -> None:
    network.gate = asyncio.Event()  # Never set: the download hangs.
    started = client.post("/downloads", json={"variant": "tiny-q4"}).json()

    cancelled = client.delete(f"/downloads/{started['id']}").json()
    forgotten = client.delete(f"/downloads/{started['id']}")
    missing = client.delete(f"/downloads/{started['id']}")

    assert cancelled["status"] == "cancelled"
    assert forgotten.status_code == 200
    assert missing.status_code == 404
    assert missing.json()["code"] == "download_not_found"


def test_a_blob_has_one_writer_at_a_time(tmp_path: pathlib.Path) -> None:
    # A catalog download and a library import may both want the SDXL VAE.
    blobs = store.BlobStore(tmp_path)
    turns: list[str] = []

    async def write(writer: str) -> None:
        async with blobs.writing("0" * 64):
            turns.append(f"{writer} starts")
            await asyncio.sleep(0)
            turns.append(f"{writer} ends")

    async def both() -> None:
        await asyncio.gather(write("download"), write("import"))

    asyncio.run(both())

    assert turns == [
        "download starts",
        "download ends",
        "import starts",
        "import ends",
    ]
