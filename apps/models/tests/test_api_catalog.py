"""Tests of the catalog, hardware and plan endpoints, and of auth."""

from fastapi import testclient

from app import hardware
from tests import conftest


def test_requests_without_the_token_are_refused(
    client: testclient.TestClient,
) -> None:
    response = client.get("/catalog", headers={"Authorization": "Bearer no"})

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "unauthorized"


def test_healthz_needs_no_token(client: testclient.TestClient) -> None:
    response = client.get("/healthz", headers={"Authorization": ""})

    assert response.json() == {"status": "ok"}


def test_get_catalog_lists_models_and_downloads(
    client: testclient.TestClient,
) -> None:
    conftest.download(client, "tiny-q4")

    body = client.get("/catalog").json()

    assert [m["id"] for m in body["models"]][:2] == ["tiny-chat", "big-chat"]
    downloaded = [
        v["id"]
        for m in body["models"]
        for v in m["variants"]
        if v["downloaded"]
    ]
    assert downloaded == ["tiny-q4"]
    assert "chat.default" in body["roles"]
    tiny = body["models"][0]
    assert (tiny["maker"], tiny["logo"]) == (None, "huggingface")
    tiny_q4, tiny_q8 = tiny["variants"]
    assert tiny_q4["missing_bytes"] == 0
    assert tiny_q8["missing_bytes"] > 0
    assert tiny_q4["fit"] == {
        "kind": "gpu",
        "device": "cuda:0",
        "memory_mb": 1000,
        "reason": "Fits on the Fake GPU (1 GB of 12 GB).",
    }


def test_get_hardware_reports_devices(client: testclient.TestClient) -> None:
    body = client.get("/hardware").json()

    assert [d["id"] for d in body["devices"]] == ["cuda:0", "cpu"]
    assert body["gpus"][0]["total_mb"] == 12288
    assert body["cpu_name"] == "Fake CPU"


def test_get_hardware_reports_what_is_free_now(
    client: testclient.TestClient,
) -> None:
    rt = client.app.state.runtime
    used = {"cuda:0": 8481, "cpu": 9000}

    def usage(device: str, pids: object) -> hardware.Usage | None:
        del pids  # Unused.
        return hardware.Usage(total_mb=1, used_mb=used[device], held_mb={})

    rt.usage = usage

    body = client.get("/hardware").json()

    assert body["gpus"][0]["free_mb"] == 12288 - 8481
    assert body["ram_available_mb"] == 32000 - 9000
    assert body["devices"] == rt.hardware.model_dump()["devices"]


def test_get_hardware_keeps_its_first_reading_of_a_device_it_cannot_read(
    client: testclient.TestClient,
) -> None:
    rt = client.app.state.runtime
    rt.usage = lambda device, pids: None

    body = client.get("/hardware").json()

    assert body["gpus"][0]["free_mb"] == rt.hardware.gpus[0].free_mb
    assert body["ram_available_mb"] == rt.hardware.ram_available_mb


def test_plan_slots_resolves_tiers_and_explains_misses(
    client: testclient.TestClient,
) -> None:
    response = client.post(
        "/plan",
        json={
            "slots": [
                {
                    "role": "notes.writer",
                    "capability": "chat",
                    "tiers": [
                        {"min_vram_gb": 24, "model": "big-chat"},
                        {"min_vram_gb": 8, "model": "tiny-chat"},
                    ],
                },
                {
                    "role": "notes.big",
                    "capability": "chat",
                    "required": False,
                    "tiers": [{"min_vram_gb": 24, "model": "big-chat"}],
                },
                {"role": "notes.ears", "capability": "stt"},
            ]
        },
    )

    body = response.json()
    writer, big, ears = body["slots"]
    assert writer["variant"] == "tiny-q8"
    assert writer["device"] == "cuda:0"
    assert writer["license"]["spdx"] == "Apache-2.0"
    assert writer["download_bytes"] == len(
        conftest.FILES["org/tiny-chat"]["tiny-q8.gguf"]
    )
    assert big["status"] == "unsatisfied"
    assert big["reason"] == "Needs 24 GB VRAM; this machine has 12 GB."
    assert ears["source"] == "default"
    assert ears["variant"] == "whisper-ct2"
    assert body["satisfied"] is True
    assert body["download_bytes"] == writer["download_bytes"] + sum(
        len(c) for c in conftest.FILES["org/whisper"].values()
    )


def test_plan_slots_rejects_unknown_fields(
    client: testclient.TestClient,
) -> None:
    response = client.post(
        "/plan", json={"slots": [{"role": "a.b", "capability": "chat", "x": 1}]}
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_failed"
    assert body["errors"] == [
        {
            "loc": ["body", "slots", 0, "x"],
            "message": "Extra inputs are not permitted",
        }
    ]
