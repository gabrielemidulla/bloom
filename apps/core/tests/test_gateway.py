"""Tests of the gateways to the model manager, events and system info."""

import json

import httpx
import pytest

from app import main
from app.api.v1 import gateway
from tests import fake_models


def test_models_endpoints_let_anyone_read(member: httpx.Client) -> None:
    response = member.get("/api/v1/models/hardware")

    assert response.status_code == httpx.codes.OK
    assert response.json()["devices"][0]["kind"] == "cpu"
    assert response.json()["cpu_name"] == "Fake CPU"


def test_models_endpoints_let_only_admins_change(
    admin: httpx.Client, member: httpx.Client
) -> None:
    body = {"variant": "tiny-q4"}

    refused = member.put("/api/v1/models/roles/chat.default", json=body)
    allowed = admin.put("/api/v1/models/roles/chat.default", json=body)

    assert refused.json()["code"] == "permission_denied"
    assert allowed.json()["binding"]["variant"] == "tiny-q4"
    assert fake_models.calls == [
        ("PUT", "/roles/chat.default", {"variant": "tiny-q4"})
    ]


def test_catalog_says_which_variants_are_downloaded_and_fit(
    member: httpx.Client,
) -> None:
    catalog = member.get("/api/v1/models/catalog").json()

    model = catalog["models"][0]
    variant = model["variants"][0]
    assert variant["downloaded"] is True
    assert variant["missing_bytes"] == 0
    assert variant["fit"]["kind"] == "cpu"
    assert (model["maker"]["name"], model["logo"]) == ("Bloom", "huggingface")


def test_delete_stored_variant_is_for_admins_and_passes_refusals(
    admin: httpx.Client, member: httpx.Client
) -> None:
    refused = member.delete("/api/v1/models/storage/other")
    in_use = admin.delete("/api/v1/models/storage/tiny-q4")
    freed = admin.delete("/api/v1/models/storage/other")

    assert refused.json()["code"] == "permission_denied"
    assert in_use.status_code == httpx.codes.CONFLICT
    assert in_use.json()["code"] == "variant_in_use"
    assert freed.json() == {"freed_bytes": 10, "removed_files": 1}
    assert ("DELETE", "/storage/other", b"") in fake_models.calls


def test_models_endpoints_require_sign_in(client: httpx.Client) -> None:
    response = client.get("/api/v1/models/hardware")

    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert fake_models.calls == []


def test_model_manager_problems_pass_through(admin: httpx.Client) -> None:
    missing = admin.delete("/api/v1/models/downloads/nope")
    busy = admin.post("/api/v1/models/loaded/tiny-q4/unload")

    assert missing.status_code == httpx.codes.NOT_FOUND
    assert missing.json()["code"] == "download_not_found"
    assert busy.status_code == httpx.codes.TOO_MANY_REQUESTS
    assert busy.json()["code"] == "queue_full"
    assert busy.headers["retry-after"] == "3"


def test_model_manager_field_errors_pass_through(admin: httpx.Client) -> None:
    response = admin.put(
        "/api/v1/models/roles/chat.default", json={"variant": "invalid"}
    )

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "validation_failed"
    assert response.json()["errors"] == [
        {"loc": ["body", "variant"], "message": "Bad."}
    ]


def test_refused_models_token_is_a_bad_gateway(
    member: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    models_client = main.app.state.models_client
    monkeypatch.setitem(models_client.headers, "authorization", "Bearer no")

    response = member.get("/api/v1/models/hardware")

    assert response.status_code == httpx.codes.BAD_GATEWAY
    assert response.json()["code"] == "models_unauthorized"


def test_inference_passes_user_requests_through(member: httpx.Client) -> None:
    body = {"model": "chat.default", "messages": [], "stream": True}

    with member.stream(
        "POST", "/api/v1/inference/v1/chat/completions", json=body
    ) as response:
        chunks = [line for line in response.iter_lines() if line]

    assert response.headers["content-type"].startswith("text/event-stream")
    assert json.loads(chunks[0].removeprefix("data: ")) == {
        "choices": [{"delta": {"content": "model=chat.default"}}]
    }
    assert chunks[-1] == "data: [DONE]"


def test_inference_passes_problems_through(member: httpx.Client) -> None:
    response = member.post(
        "/api/v1/inference/v1/audio/transcriptions",
        data={"model": "stt.default"},
        files={"file": ("note.webm", b"", "audio/webm")},
    )

    assert response.status_code == httpx.codes.BAD_REQUEST
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "unreadable_audio"
    assert response.json()["detail"] == "The audio is empty."


@pytest.mark.parametrize("declared", [True, False])
def test_inference_refuses_a_body_past_the_cap(
    member: httpx.Client, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    monkeypatch.setattr(gateway, "MAX_BODY", 1000)
    body = json.dumps({"model": "chat.default", "prompt": "x" * 2000})

    response = member.post(
        "/api/v1/inference/v1/images/generations",
        content=body.encode() if declared else iter([body.encode()]),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == httpx.codes.REQUEST_ENTITY_TOO_LARGE
    assert response.json()["code"] == "payload_too_large"
    assert fake_models.calls == []


def test_inference_requires_sign_in_or_module_token(
    client: httpx.Client,
) -> None:
    response = client.post(
        "/api/v1/inference/v1/chat/completions",
        json={"model": "chat.default"},
        headers={"Authorization": "Bearer made-up"},
    )

    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert fake_models.calls == []


def test_model_manager_events_are_forwarded(member: httpx.Client) -> None:
    with member.stream("GET", "/api/v1/events", timeout=10) as stream:
        lines = []
        for line in stream.iter_lines():
            lines.append(line)
            if line.startswith("data:") and "download." in line:
                break

    event = json.loads(lines[-1].removeprefix("data:"))
    assert "event: download.progress" in lines
    assert event["data"]["id"] == "download-1"
    assert event["data"]["bytes_done"] >= 1


def test_events_require_sign_in(client: httpx.Client) -> None:
    response = client.get("/api/v1/events")

    assert response.status_code == httpx.codes.UNAUTHORIZED


def test_system_info(member: httpx.Client) -> None:
    info = member.get("/api/v1/system/info").json()

    sandbox = info.pop("sandbox")
    assert info == {
        "name": "Bloom",
        "version": "0.1.0",
        "public_url": None,
        "models_reachable": True,
    }
    # Tests run core outside its container, where nothing is enforced.
    assert sandbox["tier"] == "unsandboxed"
    assert "Unsandboxed: development" in " ".join(sandbox["warnings"])
