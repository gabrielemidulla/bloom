"""A fake model manager: records what core sends and answers like the real one.

The real one is `apps/models`; this fake follows its API for the endpoints
core uses.
"""

import asyncio
from collections.abc import AsyncIterator
import http
import json
import math
import queue
import random
import struct
from typing import Any
import zlib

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
# When set, a Bloom worker's image model of this family serves every slot.
worker_family: str | None = None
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


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Says the manager is up."""
    return {"status": "ok"}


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
    """Offers one tiny chat model, and the library's checkpoints."""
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
    added = [
        _checkpoint_model(entry)
        for entry in _entries.values()
        if entry.get("kind") == "checkpoint"
    ]
    return {"api": 1, "models": [model, *added], "roles": {}}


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
        elif worker_family:
            slots.append(_worker_plan(slot["role"], worker_family))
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


def _worker_plan(role: str, family: str) -> dict[str, Any]:
    """A slot an admin bound to a Bloom worker's SDXL model."""
    remote = {
        "provider": "gpu",
        "provider_name": "GPU box",
        "kind": "bloom",
        "model": "sdxl-q8",
        "name": "SDXL",
        "host": "gpu.test",
        "logo": "cloud",
        "capability": "image",
        "features": [],
        "family": family,
        "image": {"size": 1024, "steps": 20, "max_steps": 50},
    }
    return {
        "role": role,
        "status": "ok",
        "source": "admin",
        "variant": "gpu:sdxl-q8",
        "remote": remote,
        "downloaded": True,
        "reason": "Answered by GPU box (gpu.test).",
    }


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


# What a Civitai search finds, by version id, most downloaded first. Paper
# Cut is already in the library; Clay Figures cannot be added; Line Art
# fails its check once downloaded; Night Market needs a Civitai key.
# `stats` are downloads, likes and when it was published.
_LORAS: dict[str, dict[str, Any]] = {
    "101": {
        "stats": (482_310, 31_204, "2024-03-02T09:30:00Z"),
        "tags": ["style", "paper"],
        "name": "Paper Cut",
        "creator": "maker",
        "bytes": 1000,
        "words": ["papercut"],
        # What the disk has free: adding it would leave nothing.
        "free": 1000,
    },
    "104": {
        "stats": (215_870, 12_455, "2025-06-18T09:30:00Z"),
        "tags": ["photography", "style"],
        "name": "Film Grain",
        "creator": "lumen",
        "bytes": 151_000_000,
        "words": ["film grain", "35mm photo"],
    },
    "102": {
        "stats": (128_904, 9_870, "2025-11-30T09:30:00Z"),
        "tags": ["style", "ink"],
        "name": "Ink Wash",
        "creator": "sumi",
        "bytes": 228_000_000,
        "words": ["ink wash"],
        "nsfw_level": 2,
    },
    "103": {
        "stats": (96_112, 4_310, "2024-09-14T09:30:00Z"),
        "tags": ["style", "3d"],
        "name": "Clay Figures",
        "creator": "kiln",
        "bytes": 98_000_000,
        "words": ["claymation"],
    },
    "105": {
        "stats": (61_455, 5_022, "2026-10-02T09:30:00Z"),
        "tags": ["style", "painting"],
        "name": "Watercolour",
        "creator": "wet paper",
        "bytes": 144_000_000,
        "words": ["watercolor", "soft edges"],
    },
    "106": {
        "stats": (23_780, 1_244, "2026-11-21T09:30:00Z"),
        "tags": ["style", "lineart"],
        "name": "Line Art",
        "creator": "nib",
        "bytes": 56_000_000,
        "words": ["lineart"],
    },
    "107": {
        "stats": (12_908, 803, "2026-08-09T09:30:00Z"),
        "tags": ["celebrity"],
        "name": "Screen Legend",
        "creator": "fanlab",
        "bytes": 172_000_000,
        "words": ["screen legend"],
        # Made to draw a real person: refused unless an admin allows it.
        "poi": True,
    },
    "108": {
        "stats": (8_412, 612, "2026-12-01T09:30:00Z"),
        "tags": ["photography", "city"],
        "name": "Night Market",
        "creator": "neon",
        "bytes": 118_000_000,
        "words": ["night market", "neon signs"],
    },
}
# Checkpoints on Civitai, as `_LORAS`: Illustrious Dream (SDXL) can be
# added and brings the shared VAE; Retro Anime (SD 1.5) is in the library
# from the start; Velvet Hour's scans have not passed.
_CHECKPOINTS: dict[str, dict[str, Any]] = {
    "301": {
        "stats": (301_455, 18_120, "2026-09-14T09:30:00Z"),
        "tags": ["anime", "illustration"],
        "name": "Illustrious Dream",
        "creator": "lumen",
        "bytes": 6_938_000_000,
        "words": [],
        "kind": "checkpoint",
        "family": "sdxl",
        "trained_on": "Illustrious",
        "vae_bytes": 334_641_162,
    },
    "302": {
        "stats": (188_020, 9_311, "2025-02-03T09:30:00Z"),
        "tags": ["anime", "retro"],
        "name": "Retro Anime",
        "creator": "cel",
        "bytes": 2_133_000_000,
        "words": [],
        "kind": "checkpoint",
        "family": "sd1",
        "trained_on": "SD 1.5",
    },
    "303": {
        "stats": (42_870, 2_004, "2026-11-28T09:30:00Z"),
        "tags": ["photography", "portrait"],
        "name": "Velvet Hour",
        "creator": "studio9",
        "bytes": 6_940_000_000,
        "words": [],
        "kind": "checkpoint",
        "family": "sdxl",
        "trained_on": "Pony",
        "vae_bytes": 334_641_162,
    },
}
_FAMILY_NAMES = {"sdxl": "SDXL", "sd1": "SD 1.5"}
# How each family's checkpoints draw when a request does not say.
_PROFILES = {
    "sdxl": {"size": 1024, "steps": 25, "cfg_scale": 7.0},
    "sd1": {"size": 512, "steps": 20, "cfg_scale": 8.0},
}
_PAGE = 4
_DISK_FREE = 18_200_000_000
_REFUSED = {
    "103": {
        "code": "unsafe_format",
        "detail": "It is a .pt file, which can run code when it loads. "
        "Bloom only adds safetensors and GGUF files.",
    },
    "303": {
        "code": "scan_failed",
        "detail": "Civitai's scans of its file did not pass, or have not "
        "run yet.",
    },
    "108": {
        "code": "key_required",
        "detail": "Its creator lets only people signed in to Civitai "
        "download it. An admin adds a Civitai API key in Models › Find › "
        "Settings, then it can be added.",
    },
}
_REAL_PERSON = {
    "code": "real_person",
    "detail": "It depicts a real person. An admin can allow models of real "
    "people in Models › Find › Settings.",
}
_FAILS = {
    "106": {
        "code": "download_failed",
        "detail": "The file Civitai sent is not the one it described: its "
        "SHA-256 differs. Nothing was kept. Try again later.",
    },
}
# An import moves one step each time the imports are listed.
_STEPS = 4
# A thumbnail id that answers bytes standing for a picture, not one.
_STAND_IN = "0" * 32


def _thumbnail(version: str) -> str:
    return f"{int(version):032x}"


def _slug(name: str) -> str:
    return name.lower().replace(" ", "-")


def _found(version: str) -> dict[str, Any]:
    """A listed version: a LoRA or a checkpoint."""
    return _LORAS.get(version) or _CHECKPOINTS[version]


def _entry(version: str) -> dict[str, Any]:
    lora = _found(version)
    family = lora.get("family", "sdxl")
    return {
        "id": _slug(lora["name"]),
        "kind": lora.get("kind", "lora"),
        "name": lora["name"],
        "creator": lora["creator"],
        "origin": {
            "source": "civitai",
            "id": version,
            "url": f"https://civitai.com/models/1?modelVersionId={version}",
            "download": f"https://civitai.com/api/download/models/{version}",
        },
        "sha256": "0" * 64,
        "bytes": lora["bytes"],
        "family": family,
        "family_name": _FAMILY_NAMES[family],
        "trained_words": lora["words"],
        "trained_on": lora.get("trained_on", "SDXL 1.0"),
        "added_at": _AT,
        "in_use": False,
    }


def _checkpoint_model(entry: dict[str, Any]) -> dict[str, Any]:
    """A checkpoint entry as the catalog lists it, downloaded."""
    files = [
        {
            "path": f"{entry['id']}.safetensors",
            "bytes": entry["bytes"],
            "sha256": "0" * 64,
            "component": "model",
        }
    ]
    return {
        "id": entry["id"],
        "name": entry["name"],
        "maker": {"id": entry["creator"], "name": entry["creator"]},
        "logo": "civitai",
        "capability": "image",
        "license": {"spdx": "LicenseRef-Civitai", "commercial": True},
        "image": {
            **_PROFILES[entry["family"]],
            "max_steps": 50,
            "negative_prompt": True,
        },
        "family": entry["family"],
        "description": f"{entry['family_name']} checkpoint added from Civitai.",
        "origin": {
            "source": "civitai",
            "url": entry["origin"]["url"],
            "entry": entry["id"],
        },
        "variants": [
            {
                "id": entry["id"],
                "engine": "sdcpp",
                "source": {"files": files},
                "memory": {"weights_mb": entry["bytes"] // 2**20},
                "devices": ["cuda", "cpu"],
                "quality": 1,
                "downloaded": True,
                "missing_bytes": 0,
                "fit": {
                    "kind": "cpu",
                    "device": "cpu",
                    "memory_mb": 100,
                    "reason": "Runs on CPU.",
                },
            }
        ],
    }


# The library, by entry id. Paper Cut is there from the start and stays:
# core's tests delete it, and later ones expect it.
_KEPT = "paper-cut"
_KEPT_CHECKPOINT = "retro-anime"
_entries: dict[str, dict[str, Any]] = {
    # A FLUX.1 LoRA: no other family's model is offered it. A picture is
    # always being drawn with it, so it cannot be deleted.
    "soft-focus": {
        **_entry("101"),
        "id": "soft-focus",
        "name": "Soft Focus",
        "creator": "haze",
        "origin": {
            "source": "civitai",
            "id": "201",
            "url": "https://civitai.com/models/2?modelVersionId=201",
            "download": "https://civitai.com/api/download/models/201",
        },
        "bytes": 86_000_000,
        "family": "flux1",
        "family_name": "FLUX.1",
        "trained_words": [],
        "in_use": True,
    },
    _KEPT: _entry("101"),
    # An SD 1.5 checkpoint, a catalog model of its own; it stays too.
    _KEPT_CHECKPOINT: _entry("302"),
}


def _import(version: str, number: int) -> dict[str, Any]:
    lora = _found(version)
    return {
        "id": f"import-{number}",
        "source": "civitai",
        "kind": lora.get("kind", "lora"),
        "version": version,
        "entry": _slug(lora["name"]),
        "name": lora["name"],
        "status": "running",
        "bytes_total": lora["bytes"] + lora.get("vae_bytes", 0),
        "started_at": _AT,
        "step": 0,
    }


# Imports, newest first; Paper Cut's is under way from the start.
_imports: list[dict[str, Any]] = [_import("101", 1)]


def _advance(found: dict[str, Any]) -> None:
    """Moves an import one step: downloading, then checking, then done."""
    if found["status"] != "running":
        return
    found["step"] += 1
    total = found["bytes_total"]
    found["bytes_done"] = min(total, total * found["step"] // (_STEPS - 1))
    if found["step"] == _STEPS - 1:
        found["stage"] = "checking"
    elif found["step"] >= _STEPS:
        found["finished_at"] = _AT
        failure = _FAILS.get(found["version"])
        if failure:
            found["status"] = "failed"
            found["error"] = failure
        else:
            found["status"] = "completed"
            _entries.setdefault(found["entry"], _entry(found["version"]))


def _added(version: str) -> str | None:
    return next(
        (
            entry["id"]
            for entry in _entries.values()
            if entry["origin"]["id"] == version
        ),
        None,
    )


def _card(version: str) -> dict[str, Any]:
    lora = _found(version)
    level = lora.get("nsfw_level", 1)
    family = lora.get("family", "sdxl")
    return {
        "source": "civitai",
        "kind": lora.get("kind", "lora"),
        "id": version,
        "name": lora["name"],
        "creator": lora["creator"],
        "url": f"https://civitai.com/models/1?modelVersionId={version}",
        "family": family,
        "family_name": _FAMILY_NAMES[family],
        "bytes": lora["bytes"],
        "nsfw_level": level,
        "thumbnail": _thumbnail(version),
        "blurred": level > 1,
        "trained_words": lora["words"],
        "added": _added(version),
        "downloads": lora["stats"][0],
        "likes": lora["stats"][1],
        "updated_at": lora["stats"][2],
    }


_settings: dict[str, Any] = {
    "max_level": "pg13",
    "allow_real_people": False,
    "civitai_key": False,
    "hf_token": False,
    "families": [
        {
            "id": "sdxl",
            "name": "SDXL",
            "loras": True,
            "checkpoints": True,
            "logo": "stability",
        },
        {
            "id": "sd1",
            "name": "SD 1.5",
            "loras": True,
            "checkpoints": True,
            "logo": "stability",
        },
        # Take LoRAs, but the library has none for them: eight in all, as
        # a real Bloom has, so the dashboard's chips are seen to fit.
        {
            "id": "flux2-klein-4b",
            "name": "FLUX.2 klein 4B",
            "loras": True,
            "logo": "bfl",
            "why_no_checkpoints": "Its checkpoints on Civitai mostly hold "
            "the diffusion model alone.",
        },
        {
            "id": "flux2-klein-9b",
            "name": "FLUX.2 klein 9B",
            "loras": True,
            "logo": "bfl",
        },
        {"id": "flux1", "name": "FLUX.1", "loras": True, "logo": "bfl"},
        {"id": "z-image", "name": "Z-Image", "loras": True, "logo": "alibaba"},
        {
            "id": "qwen-image",
            "name": "Qwen Image",
            "loras": True,
            "logo": "qwen",
        },
        {"id": "chroma", "name": "Chroma", "loras": True},
        {
            "id": "sdxs",
            "name": "SDXS",
            "loras": False,
            "why_not": "SDXS is a pruned SD 1.5: SD 1.5 LoRAs miss most of "
            "the layers they change.",
        },
        {
            "id": "sd3",
            "name": "Stable Diffusion 3",
            "loras": False,
            "why_not": "Bloom cannot yet check that a LoRA fits SD 3.5.",
        },
    ],
}


# The ratings a search may ask for, mildest first.
_ORDER = ["pg13", "r", "x", "xxx"]


def _level_of(lora: dict[str, Any]) -> str:
    """The rating a search names a LoRA's most mature level by."""
    top = lora.get("nsfw_level", 1).bit_length()
    return _ORDER[max(top - 2, 0)]


def _refusal(version: str) -> dict[str, str] | None:
    """Why a listed version cannot be added, under today's settings."""
    if _found(version).get("poi") and not _settings["allow_real_people"]:
        return _REAL_PERSON
    return _REFUSED.get(version)


@app.get("/library/search", response_model=None)
def search_library(  # noqa: PLR0911 (one answer per case)
    request: fastapi.Request,
) -> dict[str, Any] | Any:
    """Finds SDXL LoRAs on Civitai, a page at a time; Hugging Face is busy.

    Checkpoints are one page, on Civitai only.
    """
    searches.append(request.url.query)
    asked = request.query_params
    rating = asked.getlist("rating")
    allowed = _ORDER[: _ORDER.index(_settings["max_level"]) + 1]
    if any(level not in allowed for level in rating):
        return _problem(
            400,
            "rating_above_ceiling",
            "The library shows nothing rated past the ceiling.",
        )
    if asked.get("kind") == "checkpoint":
        if asked.get("source") == "hf":
            return _problem(
                400,
                "filter_unsupported",
                "Hugging Face cannot tell single-file checkpoints from "
                "other files.",
            )
        return {"items": [_card(v) for v in _CHECKPOINTS], "next": None}
    if asked.get("source") == "hf":
        return _problem(
            429,
            "source_rate_limited",
            "Hugging Face is answering too many searches. Try again in a "
            "minute.",
        )
    if asked.get("sort") == "updated":
        return _problem(
            400, "filter_unsupported", "Civitai cannot sort by updated."
        )
    words = (asked.get("q") or "").lower()
    # Two searches for the dashboard's paging: "later" has nothing on its
    # first page but more after it, "again" the same page however far on.
    paging = words if words in ("later", "again") else None
    if paging:
        words = ""
    found = [
        version
        for version, lora in _LORAS.items()
        if words in lora["name"].lower()
        and asked.get("family", "sdxl") == "sdxl"
        and asked.get("creator", lora["creator"]) == lora["creator"]
        and asked.get("tag", lora["tags"][0]) in lora["tags"]
        and (not rating or _level_of(lora) in rating)
    ]
    # Most downloaded, liked or newest first; trending as downloaded.
    order = {"likes": 1, "newest": 2}.get(asked.get("sort", ""), 0)
    found.sort(
        key=lambda version: _LORAS[version]["stats"][order], reverse=True
    )
    start = int(asked.get("cursor") or 0)
    if paging == "later" and "cursor" not in asked:
        return {"items": [], "next": "0"}
    if paging == "again":
        return {
            "items": [_card(v) for v in found[:_PAGE]],
            "next": str(start + _PAGE),
        }
    more = start + _PAGE < len(found)
    return {
        "items": [_card(v) for v in found[start : start + _PAGE]],
        "next": str(start + _PAGE) if more else None,
    }


@app.get("/library/sources/{source}/versions/{version_id}", response_model=None)
def get_library_version(source: str, version_id: str) -> dict[str, Any] | Any:
    """Offers a listed version, refused or not, with the disk it would take."""
    del source  # Unused.
    if version_id not in _LORAS and version_id not in _CHECKPOINTS:
        return _problem(404, "not_found", "Civitai has no such file.")
    lora = _found(version_id)
    free = lora.get("free", _DISK_FREE)
    family = lora.get("family", "sdxl")
    checkpoint = lora.get("kind") == "checkpoint"
    return {
        **_card(version_id),
        "version": "v1.0",
        "trained_on": lora.get("trained_on", "SDXL 1.0"),
        "image": {**_PROFILES[family], "max_steps": 50} if checkpoint else None,
        "vae_bytes": lora.get("vae_bytes"),
        "file": f"{_slug(lora['name'])}.safetensors",
        "license": {
            "terms": [
                "Credit its creator when you share what you make with it.",
                "You may sell pictures you make with it.",
                "You may not share changed versions of it.",
            ],
            "base": ["SDXL 1.0: CreativeML-OpenRAIL-M, commercial use allowed"],
        },
        "disk_free_bytes": free,
        "disk_free_after_bytes": free
        - lora["bytes"]
        - lora.get("vae_bytes", 0),
        "refusal": _refusal(version_id),
    }


@app.post("/library/imports", status_code=202, response_model=None)
def create_library_import(body: dict[str, Any]) -> dict[str, Any] | Any:
    """Starts importing a listed version, unless it is refused."""
    if body["id"] not in _LORAS and body["id"] not in _CHECKPOINTS:
        return _problem(404, "not_found", "Civitai has no such file.")
    refusal = _refusal(body["id"])
    if refusal:
        return _problem(422, refusal["code"], refusal["detail"])
    started = _import(body["id"], len(_imports) + 1)
    _imports.insert(0, started)
    return _public(started)


def _public(found: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in found.items() if key != "step"}


@app.get("/library/imports")
def list_library_imports() -> list[dict[str, Any]]:
    """Lists the imports, then moves each running one a step on."""
    listed = [_public(found) for found in _imports]
    for found in _imports:
        _advance(found)
    return listed


@app.get("/library/entries")
def list_library_entries() -> list[dict[str, Any]]:
    """Lists the library, newest first."""
    return list(reversed(_entries.values()))


@app.get("/providers/{provider_id}/library/entries")
def list_worker_library_entries(provider_id: str) -> list[dict[str, Any]]:
    """Lists a worker's library: one SDXL LoRA of its own."""
    del provider_id  # Unused.
    return [{**_entry("105"), "id": "worker-watercolour"}]


@app.delete("/library/entries/{entry_id}", response_model=None)
def delete_library_entry(entry_id: str) -> fastapi.Response:
    """Refuses one in use, and `busy`; deletes anything else but the kept."""
    if entry_id == "busy" or _entries.get(entry_id, {}).get("in_use"):
        return _problem(
            409,
            "in_use",
            "A picture is being drawn with it. Delete it once that is done.",
        )
    if entry_id not in (_KEPT, _KEPT_CHECKPOINT):
        _entries.pop(entry_id, None)
    return fastapi.Response(status_code=204)


@app.get("/library/settings")
def get_library_settings() -> dict[str, Any]:
    """Says the ceiling, which keys are set, and the families."""
    return _settings


@app.patch("/library/settings")
def update_library_settings(body: dict[str, Any]) -> dict[str, Any]:
    """Takes a ceiling and keys; says a key is set without echoing it."""
    for name in ("max_level", "allow_real_people"):
        if name in body:
            _settings[name] = body[name]
    for key in ("civitai_key", "hf_token"):
        if key in body:
            _settings[key] = bool(body[key])
    return _settings


def _picture(seed: str, blurred: bool) -> bytes:
    """Coloured discs on a pale ground, as PNG: a stand-in for a sample.

    Blurred, the same discs melt into soft colour, as a picture past PG
    comes until someone asks to see it.
    """
    pick = random.Random(seed)
    width, height = 96, 128
    spots = [
        (
            pick.uniform(0, width),
            pick.uniform(0, height),
            pick.uniform(14, 30),
            [pick.randrange(60, 250) for _ in range(3)],
        )
        for _ in range(3)
    ]
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            if not blurred:
                # The last disc that covers the point, else the ground.
                colour = next(
                    (
                        c
                        for sx, sy, r, c in reversed(spots)
                        if (x - sx) ** 2 + (y - sy) ** 2 <= r * r
                    ),
                    [235, 235, 235],
                )
                rows.extend(colour)
                continue
            # Each spot's colour, fading with distance into a pale ground.
            mix = [0.05 * 235.0] * 3
            total = 0.05
            for sx, sy, _, colour in spots:
                weight = math.exp(-((x - sx) ** 2 + (y - sy) ** 2) / 1800)
                total += weight
                for i in range(3):
                    mix[i] += weight * colour[i]
            rows.extend(round(value / total) for value in mix)

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows)))
        + chunk(b"IEND", b"")
    )


@app.get("/library/thumbnails/{thumbnail_id}")
def get_library_thumbnail(
    thumbnail_id: str, reveal: bool = False
) -> fastapi.Response:
    """Serves a card's picture, past PG blurred unless revealed.

    The stand-in id gets a few bytes only.
    """
    if thumbnail_id == _STAND_IN:
        data = b"RIFF-webp-revealed" if reveal else b"RIFF-webp"
        return fastapi.Response(data, media_type="image/webp")
    try:
        lora = _LORAS.get(str(int(thumbnail_id, 16)), {})
    except ValueError:
        return _problem(404, "not_found", "There is no such picture.")
    blurred = lora.get("nsfw_level", 1) > 1 and not reveal
    # Browsers read a picture by its bytes, so PNG passes for WebP here.
    return fastapi.Response(
        _picture(thumbnail_id, blurred), media_type="image/webp"
    )
