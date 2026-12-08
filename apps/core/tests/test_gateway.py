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


_LIBRARY = "/api/v1/models/library"
# The side an SDXL checkpoint draws at.
_SDXL_SIDE = 1024
# What changes the library, which needs `models:manage` in either mode.
_LIBRARY_CHANGES = [
    ("POST", f"{_LIBRARY}/imports", {"source": "civitai", "id": "101"}),
    (
        "POST",
        f"{_LIBRARY}/imports",
        {"source": "civitai", "id": "301", "own_vae": True},
    ),
    ("DELETE", f"{_LIBRARY}/entries/paper-cut", None),
    ("DELETE", f"{_LIBRARY}/entries/retro-anime", None),
    ("PUT", "/api/v1/models/roles/image.default", {"variant": "retro-anime"}),
    ("PATCH", f"{_LIBRARY}/settings", {"max_level": "r"}),
]


def _set_mode(client: httpx.Client, mode: str) -> None:
    response = client.patch("/api/v1/auth/me", json={"mode": mode})
    assert response.status_code == httpx.codes.OK, response.text


@pytest.mark.parametrize("mode", ["simple", "advanced"])
@pytest.mark.parametrize("call", _LIBRARY_CHANGES)
def test_changing_the_library_needs_models_manage_in_both_modes(
    admin: httpx.Client,
    member: httpx.Client,
    mode: str,
    call: tuple[str, str, dict | None],
) -> None:
    method, path, body = call
    _set_mode(member, mode)
    _set_mode(admin, mode)

    refused = member.request(method, path, json=body)
    calls = list(fake_models.calls)
    allowed = admin.request(method, path, json=body)

    assert refused.status_code == httpx.codes.FORBIDDEN
    assert refused.json()["code"] == "permission_denied"
    assert not [c for c in calls if c[1].startswith("/library")]
    assert allowed.is_success, allowed.text


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_anyone_who_reads_models_may_browse_the_library(
    member: httpx.Client, mode: str
) -> None:
    _set_mode(member, mode)

    found = member.get(f"{_LIBRARY}/search", params={"q": "paper cut"})
    offer = member.get(f"{_LIBRARY}/sources/civitai/versions/101")
    imports = member.get(f"{_LIBRARY}/imports")
    entries = member.get(f"{_LIBRARY}/entries")
    settings = member.get(f"{_LIBRARY}/settings")

    assert found.json()["items"][0]["trained_words"] == ["papercut"]
    assert offer.json()["disk_free_after_bytes"] == 0
    assert imports.json()[0]["status"] == "running"
    assert entries.json()[0]["origin"]["source"] == "civitai"
    assert settings.json()["families"][0]["loras"] is True
    assert ("GET", "/library/search", b"") in fake_models.calls


def test_library_search_sends_only_the_filters_given(
    member: httpx.Client,
) -> None:
    fake_models.searches.clear()

    member.get(f"{_LIBRARY}/search", params={"q": "paper & cut"})
    too_long = member.get(f"{_LIBRARY}/search", params={"q": "a" * 101})

    assert fake_models.searches == ["source=civitai&q=paper+%26+cut"]
    assert too_long.status_code == httpx.codes.UNPROCESSABLE_ENTITY


def test_library_search_passes_on_its_order_and_filters(
    member: httpx.Client,
) -> None:
    fake_models.searches.clear()

    found = member.get(
        f"{_LIBRARY}/search",
        params={
            "sort": "likes",
            "period": "week",
            "tag": "style",
            "creator": "lumen",
            "lora_type": "locon",
        },
    )

    assert fake_models.searches == [
        "source=civitai&sort=likes&period=week&tag=style&creator=lumen"
        "&lora_type=locon"
    ]
    card = found.json()["items"][0]
    assert card["name"] == "Film Grain"
    assert (card["downloads"], card["likes"]) == (215_870, 12_455)
    assert card["updated_at"].startswith("2025-06-18")


@pytest.mark.parametrize(
    "params",
    [
        {"sort": "Most Downloaded"},
        {"period": "forever"},
        {"lora_type": "checkpoint"},
        {"tag": "a&nsfw=true"},
        {"creator": "x" * 65},
        {"browsingLevel": "31"},
    ],
)
def test_library_search_forwards_nothing_unchecked(
    member: httpx.Client, params: dict[str, str]
) -> None:
    fake_models.searches.clear()

    response = member.get(f"{_LIBRARY}/search", params=params)

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert fake_models.searches == []


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_anyone_who_reads_models_may_browse_checkpoints(
    member: httpx.Client, mode: str
) -> None:
    _set_mode(member, mode)
    fake_models.searches.clear()

    found = member.get(f"{_LIBRARY}/search", params={"kind": "checkpoint"})
    offer = member.get(f"{_LIBRARY}/sources/civitai/versions/301").json()
    catalog = member.get("/api/v1/models/catalog").json()

    assert fake_models.searches == ["source=civitai&kind=checkpoint"]
    assert {c["kind"] for c in found.json()["items"]} == {"checkpoint"}
    assert (offer["kind"], offer["vae_bytes"]) == ("checkpoint", 334_641_162)
    assert offer["image"]["size"] == _SDXL_SIDE
    added = next(m for m in catalog["models"] if m["id"] == "retro-anime")
    assert added["origin"]["entry"] == "retro-anime"
    assert added["variants"][0]["source"]["hf_repo"] is None


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_a_rating_is_passed_on_and_refused_past_the_ceiling_alike(
    member: httpx.Client, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_mode(member, mode)
    fake_models.searches.clear()
    monkeypatch.setitem(fake_models._settings, "max_level", "pg13")  # noqa: SLF001

    within = member.get(f"{_LIBRARY}/search", params={"rating": ["pg13"]})
    past = member.get(f"{_LIBRARY}/search", params={"rating": ["pg13", "r"]})
    unknown = member.get(f"{_LIBRARY}/search", params={"rating": ["pg"]})

    assert within.status_code == httpx.codes.OK
    assert fake_models.searches[0] == "source=civitai&rating=pg13"
    assert past.status_code == httpx.codes.BAD_REQUEST
    assert past.json()["code"] == "rating_above_ceiling"
    assert unknown.status_code == httpx.codes.UNPROCESSABLE_ENTITY


def test_checkpoints_are_not_searched_on_hugging_face(
    member: httpx.Client,
) -> None:
    response = member.get(
        f"{_LIBRARY}/search", params={"kind": "checkpoint", "source": "hf"}
    )

    assert response.status_code == httpx.codes.BAD_REQUEST
    assert response.json()["code"] == "filter_unsupported"


def test_library_search_says_what_a_source_cannot_do(
    member: httpx.Client,
) -> None:
    response = member.get(f"{_LIBRARY}/search", params={"sort": "updated"})

    assert response.status_code == httpx.codes.BAD_REQUEST
    assert response.json()["code"] == "filter_unsupported"


def test_library_rate_limits_pass_through_with_retry_after(
    member: httpx.Client,
) -> None:
    response = member.get(f"{_LIBRARY}/search", params={"source": "hf"})

    assert response.status_code == httpx.codes.TOO_MANY_REQUESTS
    assert response.json()["code"] == "source_rate_limited"
    assert response.headers["retry-after"] == "3"


def test_deleting_a_library_entry_in_use_is_refused(
    admin: httpx.Client,
) -> None:
    response = admin.delete(f"{_LIBRARY}/entries/busy")

    assert response.status_code == httpx.codes.CONFLICT
    assert response.json()["code"] == "in_use"


def test_library_keys_are_passed_on_and_never_shown(
    admin: httpx.Client,
) -> None:
    response = admin.patch(
        f"{_LIBRARY}/settings", json={"civitai_key": "secret-key"}
    )

    assert response.json()["civitai_key"] is True
    assert "secret-key" not in response.text
    assert (
        "PATCH",
        "/library/settings",
        {"civitai_key": "secret-key"},
    ) in fake_models.calls


def test_library_thumbnails_pass_through_as_webp(member: httpx.Client) -> None:
    response = member.get(f"{_LIBRARY}/thumbnails/{'0' * 32}")
    bad = member.get(f"{_LIBRARY}/thumbnails/..%2Fsecrets")

    assert response.content == b"RIFF-webp"
    assert member.get(
        f"{_LIBRARY}/thumbnails/{'0' * 32}", params={"reveal": True}
    ).content == (b"RIFF-webp-revealed")
    assert response.headers["content-type"] == "image/webp"
    assert bad.status_code in (
        httpx.codes.NOT_FOUND,
        httpx.codes.UNPROCESSABLE_ENTITY,
    )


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
