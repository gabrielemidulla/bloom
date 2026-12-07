"""A fake model manager: records what core sends and answers like the real one.

The real one is `apps/models`; this fake follows its API for the endpoints
core uses.
"""

import asyncio
from collections.abc import AsyncIterator
import http
import json
import queue
from typing import Any

import fastapi
from fastapi import sse

app = fastapi.FastAPI()

# Requests received, as (method, path, body), oldest first.
calls: list[tuple[str, str, Any]] = []
# The `X-Bloom-Local-Only` header of each inference request, or None.
local_only: list[str | None] = []
# The `X-Bloom-Unnamed` header of each inference request, or None.
unnamed: list[str | None] = []
# Roles bound besides `chat.default`, as role -> variant; a variant with a
# colon is a provider's model.
bound: dict[str, str] = {}
# Roles that /plan reports as unsatisfiable.
unsatisfiable: set[str] = set()
# Variants whose files are in the store; others need downloading.
downloaded: set[str] = {"tiny-q4"}
# The family of the tiny model, as an image model's would be.
tiny_family: str | None = None
# The query string of each library search, oldest first.
searches: list[str] = []
# Events to send, from the test thread.
_pending: queue.SimpleQueue[sse.ServerSentEvent] = queue.SimpleQueue()
_AT = "2026-12-05T12:00:00Z"


def _download(
    variant: str, status: str, error: str | None = None, done: int = 0
) -> dict:
    return {
        "id": f"download-{variant}",
        "model": "tiny",
        "variant": variant,
        "status": status,
        "bytes_total": 10,
        "bytes_done": 10 if status == "completed" else done,
        "error": error,
        "started_at": _AT,
    }


def _send(kind: str, download: dict) -> None:
    _pending.put(
        sse.ServerSentEvent(
            event=f"download.{kind}",
            data={"type": f"download.{kind}", "at": _AT, "data": download},
        )
    )


def progress_download(variant: str, done: int) -> None:
    """Reports progress of a running download on the event stream."""
    _send("progress", _download(variant, "running", done=done))


def finish_download(
    variant: str, status: str = "completed", error: str | None = None
) -> None:
    """Ends a download, which the event stream then reports."""
    if status == "completed":
        downloaded.add(variant)
    _send(status, _download(variant, status, error))


@app.middleware("http")
async def _record(request: fastapi.Request, call_next: Any) -> Any:
    if request.url.path == "/events":
        return await call_next(request)
    body: Any = await request.body()
    if request.headers.get("content-type", "").startswith("application/json"):
        body = json.loads(body)
    calls.append((request.method, request.url.path, body))
    if request.url.path.startswith("/v1/"):
        local_only.append(request.headers.get("x-bloom-local-only"))
        unnamed.append(request.headers.get("x-bloom-unnamed"))
    return await call_next(request)


_TOKEN = "Bearer models-secret"


@app.middleware("http")
async def _authenticate(request: fastapi.Request, call_next: Any) -> Any:
    if request.headers.get("authorization") != _TOKEN:
        return _problem(401, "unauthorized", "Send the shared secret.")
    return await call_next(request)


def _problem(status: int, code: str, detail: str) -> fastapi.Response:
    return fastapi.responses.JSONResponse(
        {"title": "Error", "status": status, "detail": detail, "code": code},
        status_code=status,
        media_type="application/problem+json",
        headers={"Retry-After": "3"}
        if status == http.HTTPStatus.TOO_MANY_REQUESTS
        else None,
    )


@app.get("/hardware")
def hardware() -> dict[str, Any]:
    """Describes a small machine."""
    return {
        "platform": "linux-x86_64",
        "cpu_name": "Fake CPU",
        "cpu_count": 4,
        "ram_total_mb": 8000,
        "ram_available_mb": 6000,
        "gpus": [],
        "metal": False,
        "overridden": False,
        "devices": [
            {"id": "cpu", "kind": "cpu", "total_mb": 8000, "budget_mb": 5400}
        ],
    }


@app.delete("/downloads/{download_id}")
def cancel_download(download_id: str) -> fastapi.Response:
    """Knows no downloads."""
    return _problem(404, "download_not_found", f"No download {download_id}.")


@app.post("/loaded/{instance_id}/unload")
def unload(instance_id: str) -> fastapi.Response:
    """Is always too busy."""
    return _problem(429, "queue_full", f"{instance_id} is busy.")


@app.get("/catalog")
def catalog() -> dict[str, Any]:
    """Offers one tiny chat model."""
    variant = {
        "id": "tiny-q4",
        "engine": "llamacpp",
        "source": {
            "hf_repo": "bloom/tiny",
            "revision": "0" * 40,
            "files": [{"path": "tiny.gguf", "bytes": 10, "sha256": "0" * 64}],
        },
        "memory": {"weights_mb": 100},
        "devices": ["cpu"],
        "quality": 1,
        "downloaded": "tiny-q4" in downloaded,
        "missing_bytes": 0 if "tiny-q4" in downloaded else 10,
        "fit": {
            "kind": "cpu",
            "device": "cpu",
            "memory_mb": 100,
            "reason": "Runs on CPU; needs 0.1 GB of RAM.",
        },
    }
    model = {
        "id": "tiny",
        "name": "Tiny",
        "maker": {"id": "bloom", "name": "Bloom"},
        "logo": "huggingface",
        "capability": "chat",
        "license": {"spdx": "MIT", "commercial": True},
        "context_max": 4096,
        "description": "A tiny model.",
        "family": tiny_family,
        "variants": [variant],
    }
    return {"models": [model], "roles": {}}


@app.get("/roles")
def list_roles() -> list[dict[str, Any]]:
    """Has the system chat role bound to the tiny model, and `bound`."""
    roles = [put_role("chat.default", {"variant": "tiny-q4"})]
    roles[0]["system"] = True
    for role, variant in bound.items():
        found = put_role(role, {"variant": variant})
        provider, _colon, model = variant.partition(":")
        if model:
            found["binding"]["model"] = None
            found["binding"]["remote"] = {
                "provider": provider,
                "provider_name": "OpenAI",
                "kind": "openai",
                "model": model,
                "name": model,
                "host": "api.openai.test",
                "logo": "openai",
                "features": [],
            }
        roles.append(found)
    return roles


@app.get("/storage")
def storage() -> dict[str, Any]:
    """Has half the disk free."""
    return {
        "disk_total_bytes": 1000,
        "disk_free_bytes": 500,
        "used_bytes": 10,
        "partial_bytes": 0,
        "reclaimable_bytes": 0,
        "variants": [],
    }


@app.delete("/storage/{variant_id}")
def delete_stored_variant(variant_id: str) -> fastapi.Response:
    """Refuses the bound tiny model; frees anything else."""
    if variant_id == "tiny-q4":
        return _problem(409, "variant_in_use", "Tiny is assigned to chat.")
    return fastapi.responses.JSONResponse(
        {"freed_bytes": 10, "removed_files": 1}
    )


@app.post("/plan")
def plan(body: dict[str, Any]) -> dict[str, Any]:
    """Resolves every slot to the tiny model, except unsatisfiable roles."""
    slots = []
    for slot in body["slots"]:
        if slot["role"] in unsatisfiable:
            slots.append(
                {
                    "role": slot["role"],
                    "status": "unsatisfied",
                    "reason": "Nothing fits.",
                }
            )
        else:
            present = "tiny-q4" in downloaded
            slots.append(
                {
                    "role": slot["role"],
                    "status": "ok",
                    "source": "default",
                    "model": "tiny",
                    "variant": "tiny-q4",
                    "device": "cpu",
                    "engine": "llamacpp",
                    "downloaded": present,
                    "download_bytes": 0 if present else 10,
                    "memory_mb": 100,
                    "context": 4096,
                    "license": {"spdx": "MIT", "commercial": True},
                    "reason": "Shares the default.",
                }
            )
        slots[-1]["required"] = slot["required"]
    satisfied = all(p["status"] == "ok" for p in slots if p["required"])
    total = 0 if "tiny-q4" in downloaded else 10
    return {"slots": slots, "download_bytes": total, "satisfied": satisfied}


@app.get("/events", response_class=sse.EventSourceResponse)
async def events() -> AsyncIterator[sse.ServerSentEvent]:
    """Sends ended downloads, and progress twice a second, forever."""
    done = 0
    while True:
        for _ in range(5):
            await asyncio.sleep(0.1)
            while not _pending.empty():
                yield _pending.get()
        done += 1
        yield sse.ServerSentEvent(
            event="download.progress",
            data={
                "type": "download.progress",
                "at": _AT,
                "data": {"id": "download-1", "bytes_done": done},
            },
        )


@app.put("/roles/{role}", response_model=None)
def put_role(
    role: str, body: dict[str, Any]
) -> dict[str, Any] | fastapi.Response:
    """Accepts any binding of a variant but `invalid`."""
    if body.get("variant") == "invalid":
        return fastapi.responses.JSONResponse(
            {
                "title": "Invalid request",
                "status": 422,
                "detail": "Some fields are invalid.",
                "code": "validation_failed",
                "errors": [{"loc": ["body", "variant"], "message": "Bad."}],
            },
            status_code=422,
            media_type="application/problem+json",
        )
    return {
        "role": role,
        "capability": "chat",
        "system": False,
        "binding": {
            "model": "tiny",
            "variant": body.get("variant"),
            "remote": None,
            "dimensions": None,
            "keep_alive": None,
            "origin": body.get("origin", "admin"),
            "updated_at": _AT,
        },
        "plan": {"role": role, "status": "ok", "reason": "Bound."},
    }


@app.delete("/roles/{role}", status_code=204)
def delete_role(role: str) -> None:
    """Forgets any binding."""
    del role  # Unused.


@app.post("/downloads", status_code=202)
def download(body: dict[str, Any]) -> dict[str, Any]:
    """Starts a download, which runs until `finish_download`."""
    variant = body["variant"]
    return _download(
        variant, "completed" if variant in downloaded else "running"
    )


@app.post("/v1/chat/completions")
async def chat(body: dict[str, Any]) -> fastapi.Response:
    """Answers with the model it was asked for."""
    text = f"model={body['model']}"
    if not body.get("stream"):
        return fastapi.responses.JSONResponse(
            {"choices": [{"message": {"role": "assistant", "content": text}}]}
        )

    async def chunks() -> Any:
        for word in (text, "!"):
            delta = {"choices": [{"delta": {"content": word}}]}
            yield f"data: {json.dumps(delta)}\n\n"
        yield "data: [DONE]\n\n"

    return fastapi.responses.StreamingResponse(
        chunks(), media_type="text/event-stream"
    )


@app.post("/v1/audio/transcriptions", response_model=None)
async def transcribe(
    request: fastapi.Request,
) -> dict[str, str] | fastapi.Response:
    """Answers with the model and file size it got; an empty file is bad."""
    form = await request.form()
    file = form["file"]
    assert not isinstance(file, str)
    size = len(await file.read())
    if not size:
        return _problem(400, "unreadable_audio", "The audio is empty.")
    return {"text": f"model={form['model']} bytes={size}"}


def _provider(provider_id: str) -> dict[str, Any]:
    return {
        "id": provider_id,
        "kind": "openai",
        "name": "OpenAI",
        "base_url": "https://api.openai.test/v1",
        "host": "api.openai.test",
        "logo": "openai",
        "has_key": True,
        "private": False,
        "status": "ok",
        "status_detail": None,
        "checked_at": _AT,
        "models": [],
    }


@app.get("/providers")
def list_providers() -> list[dict[str, Any]]:
    """Lists one provider."""
    return [_provider("openai")]


@app.post("/providers", status_code=201)
def create_provider(body: dict[str, Any]) -> dict[str, Any]:
    """Adds any provider; never echoes the key."""
    del body  # Unused.
    return {"provider": _provider("openai"), "available": []}


@app.get("/providers/{provider_id}")
def get_provider(provider_id: str) -> dict[str, Any]:
    """Returns the provider."""
    return _provider(provider_id)


@app.patch("/providers/{provider_id}")
def update_provider(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Accepts any change."""
    del body  # Unused.
    return _provider(provider_id)


@app.post("/providers/{provider_id}/test")
def test_provider(provider_id: str) -> dict[str, Any]:
    """Reports the provider well."""
    return {"provider": _provider(provider_id), "available": []}


@app.put("/providers/{provider_id}/models")
def set_provider_models(
    provider_id: str, body: dict[str, Any]
) -> dict[str, Any]:
    """Accepts any models."""
    del body  # Unused.
    return _provider(provider_id)


@app.delete("/providers/{provider_id}", status_code=204)
def delete_provider(provider_id: str) -> None:
    """Forgets the provider."""
    del provider_id  # Unused.


def _card() -> dict[str, Any]:
    return {
        "source": "civitai",
        "id": "101",
        "name": "Paper Cut",
        "creator": "maker",
        "url": "https://civitai.com/models/1?modelVersionId=101",
        "family": "sdxl",
        "family_name": "SDXL",
        "bytes": 1000,
        "thumbnail": "0" * 32,
        "trained_words": ["papercut"],
    }


def _entry() -> dict[str, Any]:
    return {
        "id": "paper-cut",
        "name": "Paper Cut",
        "origin": {
            "source": "civitai",
            "id": "101",
            "url": "https://civitai.com/models/1?modelVersionId=101",
            "download": "https://civitai.com/api/download/models/101",
        },
        "sha256": "0" * 64,
        "bytes": 1000,
        "family": "sdxl",
        "family_name": "SDXL",
        "added_at": _AT,
        "in_use": False,
    }


def _import() -> dict[str, Any]:
    return {
        "id": "import-1",
        "source": "civitai",
        "version": "101",
        "entry": "paper-cut",
        "name": "Paper Cut",
        "status": "running",
        "bytes_total": 1000,
        "started_at": _AT,
    }


def _library_settings() -> dict[str, Any]:
    return {
        "max_level": "pg13",
        "civitai_key": False,
        "hf_token": False,
        "families": [
            {"id": "sdxl", "name": "SDXL", "loras": True},
            {
                "id": "sd3",
                "name": "Stable Diffusion 3",
                "loras": False,
                "why_not": "Bloom cannot check SD3 LoRAs yet.",
            },
        ],
    }


@app.get("/library/search", response_model=None)
def search_library(request: fastapi.Request) -> dict[str, Any] | Any:
    """Finds one card on Civitai; Hugging Face is rate limited."""
    searches.append(request.url.query)
    if request.query_params.get("source") == "hf":
        return _problem(429, "source_rate_limited", "Hugging Face is busy.")
    return {"items": [_card()], "next": None}


@app.get("/library/sources/{source}/versions/{version_id}")
def get_library_version(source: str, version_id: str) -> dict[str, Any]:
    """Offers the card, with nothing refused."""
    del source, version_id  # Unused.
    return {**_card(), "disk_free_bytes": 500, "disk_free_after_bytes": 0}


@app.post("/library/imports", status_code=202)
def create_library_import(body: dict[str, Any]) -> dict[str, Any]:
    """Starts any import."""
    del body  # Unused.
    return _import()


@app.get("/library/imports")
def list_library_imports() -> list[dict[str, Any]]:
    """Has one import running."""
    return [_import()]


@app.get("/library/entries")
def list_library_entries() -> list[dict[str, Any]]:
    """Has one entry."""
    return [_entry()]


@app.delete("/library/entries/{entry_id}", response_model=None)
def delete_library_entry(entry_id: str) -> fastapi.Response:
    """Refuses `busy`, which is in use; deletes anything else."""
    if entry_id == "busy":
        return _problem(409, "in_use", "A picture is being drawn with it.")
    return fastapi.Response(status_code=204)


@app.get("/library/settings")
def get_library_settings() -> dict[str, Any]:
    """Has the defaults and no keys."""
    return _library_settings()


@app.patch("/library/settings")
def update_library_settings(body: dict[str, Any]) -> dict[str, Any]:
    """Takes a ceiling; says a key is set without echoing it."""
    return {
        **_library_settings(),
        "max_level": body.get("max_level", "pg13"),
        "civitai_key": bool(body.get("civitai_key")),
    }


@app.get("/library/thumbnails/{thumbnail_id}")
def get_library_thumbnail(thumbnail_id: str) -> fastapi.Response:
    """Serves a few bytes standing for a WebP picture."""
    del thumbnail_id  # Unused.
    return fastapi.Response(b"RIFF-webp", media_type="image/webp")
