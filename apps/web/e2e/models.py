"""A model manager for the e2e suite: a slow storyteller in front of a fake.

Chat completions are scripted by the last user message, so a test can catch
the assistant at work: "story" streams about 50 words over some 20 seconds;
"steps" reads the system's info; "turn off" asks to turn the Voice module
off, a step that needs you; "reload" first loads again for some 10 seconds,
saying why, as the manager does when another model took its memory.
Anything else gets a short answer at once.

It also offers two downloaded image models, FLUX.2 klein 4B (the default)
and SDXS 512, whose roles it binds and plans itself, and draws a picture
of the size asked: a gradient the seed chooses, after a second, with a
preview of it coming out of noise at each of four steps of each pass
when asked for previews; a prompt starting "Slowly" takes a second a
step, so a test can see a run at work. A prompt
starting "Too many references" is refused as the manager refuses more
reference pictures than fit. It keeps every picture request it was sent,
for a test to read at `GET /e2e/images`. Adding a provider of kind
`bloom` adds a Bloom worker, `gpu`, which offers SDXL as `gpu:sdxl-e2e-q8`;
a role bound to it is drawn here as if there. Every other
request goes to the model manager at `BLOOM_E2E_UPSTREAM` (core's tests'
`tests/fake_models.py`, or a real one).

Run with core's environment:
`uv run --project apps/core uvicorn --app-dir apps/web/e2e models:app`.
"""

import asyncio
import base64
from collections.abc import AsyncIterator
import json
import math
import os
import random
import struct
from typing import Any
import uuid
import zlib

import fastapi
import httpx
from starlette import background

app = fastapi.FastAPI()
_upstream = httpx.AsyncClient(
    base_url=os.environ["BLOOM_E2E_UPSTREAM"], timeout=None
)

_STORY = (
    "Once upon a time a small server lived under a desk. Every night it "
    "listened to the fans hum and counted the stars it could not see. One "
    "morning someone asked it a question and closed the lid before it could "
    "answer, so it kept on thinking, word by word."
)
# One word every 400 ms: long enough for a test to stop or steer it.
_STORY_WORD_S = 0.4
_RELOADED = (
    "Loading again, because FLUX.2 klein needed the memory it was using."
)
_RELOAD_S = 10


def _chunk(delta: dict[str, Any]) -> str:
    return f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n"


def _call(name: str, arguments: dict[str, Any]) -> str:
    call = {
        "index": 0,
        "id": uuid.uuid4().hex,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }
    return _chunk({"tool_calls": [call]})


async def _words(text: str, seconds: float) -> AsyncIterator[str]:
    for index, word in enumerate(text.split(" ")):
        yield _chunk({"content": (" " if index else "") + word})
        await asyncio.sleep(seconds)


@app.post("/v1/chat/completions")
async def chat(body: dict[str, Any]) -> Any:
    """Answers by the script the last user message picks."""
    messages = body["messages"]
    last = max(i for i, m in enumerate(messages) if m["role"] == "user")
    question = str(messages[last]["content"]).lower()
    if not body.get("stream"):
        # A title.
        title = "A story" if "story" in question else "A quick question"
        message = {"role": "assistant", "content": title}
        return {"choices": [{"message": message}]}
    offered = [tool["function"]["name"] for tool in body.get("tools") or []]
    disable = next((name for name in offered if "disable" in name), None)
    info = next((name for name in offered if "system_info" in name), None)
    called = [
        call["function"]["name"]
        for message in messages[last:]
        for call in message.get("tool_calls") or []
    ]

    async def stream() -> AsyncIterator[str]:
        if "reload" in question:
            notes = [{"code": "reloaded", "message": _RELOADED}]
            loading = {"model": "Qwen4", "notes": notes}
            chunk = {"choices": [], "loading": loading}
            yield f"data: {json.dumps(chunk)}\n\n"
            await asyncio.sleep(_RELOAD_S)
        if "story" in question:
            async for piece in _words(_STORY, _STORY_WORD_S):
                yield piece
        elif "steps" in question and info and not called:
            yield _call(info, {})
        elif "turn off" in question and disable and disable not in called:
            yield _call(disable, {"module_id": "voice"})
        elif "turn off" in question and not called:
            # Not offered at first: the assistant looks for it.
            yield _call("find_tools", {"query": "turn off a module"})
        else:
            async for piece in _words("Sure, here you are.", 0.02):
                yield piece
        yield "data: [DONE]\n\n"

    return fastapi.responses.StreamingResponse(
        stream(), media_type="text/event-stream"
    )


_AT = "2026-01-01T00:00:00Z"
_KLEIN = {
    "size": 512,
    "steps": 4,
    "max_steps": 12,
    "cfg_scale": 1.0,
    "max_cfg_scale": 4.0,
    "negative_prompt": True,
    "samplers": ["euler", "heun", "dpm++2m"],
    "sampler": "euler",
    "init_image": True,
    "strength": 0.75,
    "mask": True,
    "ref_images": 4,
}
_SDXS = {
    "size": 512,
    "steps": 1,
}
# Catalog model id: name, maker, logo, variant, image features.
_PAINTERS = {
    "flux.2-klein-4b": (
        "FLUX.2 klein 4B",
        {"id": "bfl", "name": "Black Forest Labs"},
        "bfl",
        "flux.2-klein-4b-q4_0",
        _KLEIN,
    ),
    "sdxs-512": (
        "SDXS 512",
        {"id": "idkiro", "name": "IDKiro"},
        "huggingface",
        "sdxs-512",
        _SDXS,
    ),
}
# An SDXL model, of the family the library's one LoRA is for
# (tests/fake_models.py): the Lab's LoRA tests bind its painter to it.
_PAINTERS["sdxl-e2e"] = (
    "SDXL Base",
    {"id": "stability", "name": "Stability AI"},
    "huggingface",
    "sdxl-e2e-q8",
    {"size": 1024, "steps": 20, "max_steps": 50, "negative_prompt": True},
)
# As tests/fake_models.py lists them: SDXL has the library's LoRAs, klein
# takes LoRAs but has none yet, and SDXS takes none.
_FAMILIES = {
    "sdxl-e2e": "sdxl",
    "flux.2-klein-4b": "flux2-klein-4b",
    "sdxs-512": "sdxs",
}
_VARIANTS = {spec[3]: model for model, spec in _PAINTERS.items()}
# Checkpoints added upstream that a role was bound to, drawn here too.
_ADOPTED: set[str] = set()
# Image roles bound here, to a variant; unbound ones get klein.
_bound: dict[str, str] = {}
# A Bloom worker a test may add as provider `gpu`: it offers its SDXL,
# which is drawn here as if there, named `gpu:<variant>` as the model
# manager names a worker's models.
_WORKER = "gpu"
_WORKER_MODEL = _PAINTERS["sdxl-e2e"][3]
_WORKER_VARIANT = f"{_WORKER}:{_WORKER_MODEL}"
# The worker as added; empty until a test adds it.
_worker: dict[str, Any] = {}
# Whether its SDXL was deleted on it (`POST /e2e/worker/delete`), and
# whether a test of it has seen so since.
_deleted = {"there": False, "seen": False}


def _painter_model(model: str) -> dict[str, Any]:
    name, maker, logo, variant, image = _PAINTERS[model]
    return {
        "id": model,
        "name": name,
        "maker": maker,
        "logo": logo,
        "capability": "image",
        "family": _FAMILIES.get(model),
        "license": {"spdx": "Apache-2.0", "commercial": True},
        "image": image,
        "description": "Draws pictures for the e2e suite.",
        "variants": [
            {
                "id": variant,
                "engine": "sdcpp",
                "source": {
                    "hf_repo": f"bloom/{model}",
                    "revision": "0" * 40,
                    "files": [
                        {"path": "m.gguf", "bytes": 10, "sha256": "0" * 64}
                    ],
                },
                "memory": {"weights_mb": 100},
                "devices": ["cpu"],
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


def _variant_of(role: str) -> str:
    """The variant drawing for a role: its own, else klein's."""
    return _bound.get(role, _PAINTERS["flux.2-klein-4b"][3])


def _remote() -> dict[str, Any]:
    """The worker's SDXL, as a binding and a plan carry it."""
    name, _, _, variant, image = _PAINTERS[_VARIANTS[_WORKER_MODEL]]
    return {
        "provider": _WORKER,
        "provider_name": "GPU box",
        "kind": "bloom",
        "model": variant,
        "name": name,
        "host": "gpu.example.com",
        "logo": "cloud",
        "capability": "image",
        "features": [],
        "family": _FAMILIES["sdxl-e2e"],
        "image": image,
    }


def _image_plan(role: str) -> dict[str, Any]:
    variant = _variant_of(role)
    if variant == _WORKER_VARIANT:
        return {
            "role": role,
            "status": "ok",
            "source": "admin",
            "variant": variant,
            "remote": _remote(),
            "downloaded": True,
            "required": True,
            "reason": "Answered by GPU box (gpu.example.com).",
        }
    return {
        "role": role,
        "status": "ok",
        "source": "binding" if role in _bound else "default",
        "model": _VARIANTS[variant],
        "variant": variant,
        "device": "cpu",
        "engine": "sdcpp",
        "downloaded": True,
        "download_bytes": 0,
        "memory_mb": 100,
        "license": {"spdx": "Apache-2.0", "commercial": True},
        "required": True,
        "reason": "Draws for the e2e suite.",
    }


def _image_role(role: str) -> dict[str, Any]:
    bound = role in _bound
    remote = _variant_of(role) == _WORKER_VARIANT
    return {
        "role": role,
        "capability": "image",
        "system": role == "image.default",
        "binding": {
            "model": None if remote else _VARIANTS[_bound[role]],
            "variant": _bound[role],
            "remote": _remote() if remote else None,
            "dimensions": None,
            "keep_alive": None,
            "origin": "admin",
            "updated_at": _AT,
        }
        if bound
        else None,
        "plan": _image_plan(role),
    }


def _auth(request: fastapi.Request) -> dict[str, str]:
    return {"Authorization": request.headers.get("Authorization", "")}


@app.get("/catalog")
async def catalog(request: fastapi.Request) -> Any:
    """The upstream catalog, and the image models."""
    found = (await _upstream.get("/catalog", headers=_auth(request))).json()
    found["models"] += [
        _painter_model(model) for model in _PAINTERS if model not in _ADOPTED
    ]
    return found


@app.get("/roles")
async def roles(request: fastapi.Request) -> Any:
    """The upstream roles, with the image roles bound here."""
    found = (await _upstream.get("/roles", headers=_auth(request))).json()
    return [
        *(role for role in found if role["role"] not in _bound),
        _image_role("image.default"),
        *(_image_role(role) for role in _bound),
    ]


async def _adopt(variant: str | None, request: fastapi.Request) -> None:
    """Draws here with a checkpoint the library added upstream.

    Its model stays in the upstream catalog, which lists it already.
    """
    found = (await _upstream.get("/catalog", headers=_auth(request))).json()
    for model in found["models"]:
        if model.get("origin") and model["variants"][0]["id"] == variant:
            _PAINTERS[model["id"]] = (
                model["name"],
                model["maker"],
                model["logo"],
                variant,
                model["image"],
            )
            _VARIANTS[variant] = model["id"]
            _FAMILIES[model["id"]] = model["family"]
            _ADOPTED.add(model["id"])


@app.put("/roles/{role}")
async def put_role(role: str, request: fastapi.Request) -> Any:
    """Binds an image role here; anything else upstream."""
    body = await request.json()
    offered = bool(_worker.get("models"))
    if body.get("variant") == _WORKER_VARIANT and not offered:
        return _problem(
            409,
            "remote_model_gone",
            "Not offered",
            "GPU box no longer offers SDXL Base.",
        )
    if body.get("variant") not in {*_VARIANTS, _WORKER_VARIANT}:
        await _adopt(body.get("variant"), request)
    if body.get("variant") not in {*_VARIANTS, _WORKER_VARIANT}:
        return await forward(f"roles/{role}", request)
    _bound[role] = body["variant"]
    return _image_role(role)


@app.delete("/roles/{role}")
async def delete_role(role: str, request: fastapi.Request) -> Any:
    """Unbinds an image role here; anything else upstream."""
    if _bound.pop(role, None) is None:
        return await forward(f"roles/{role}", request)
    return fastapi.Response(status_code=204)


def _problem(status: int, code: str, title: str, detail: str) -> Any:
    return fastapi.responses.JSONResponse(
        {
            "type": "about:blank",
            "title": title,
            "status": status,
            "code": code,
            "detail": detail,
        },
        status_code=status,
        media_type="application/problem+json",
    )


def _worker_model(exposed: bool, missing: bool = False) -> dict[str, Any]:
    remote = _remote()
    return {
        "variant": _WORKER_VARIANT,
        "model": remote["model"],
        "name": remote["name"],
        "capability": "image",
        "features": [],
        "context": None,
        "family": remote["family"],
        "image": remote["image"],
        "exposed": exposed,
        "roles": [role for role, at in _bound.items() if at == _WORKER_VARIANT],
        "missing": missing,
    }


def _worker_out() -> dict[str, Any]:
    offered = _worker_model(True, _deleted["seen"])
    return {**_worker, "models": [offered] if _worker["models"] else []}


@app.post("/e2e/worker/delete")
async def delete_on_worker() -> None:
    """Deletes the worker's SDXL there, as its admin would."""
    _deleted["there"] = True


@app.get("/providers")
async def list_providers(request: fastapi.Request) -> Any:
    """The upstream providers, and the worker once added."""
    found = (await _upstream.get("/providers", headers=_auth(request))).json()
    return found + ([_worker_out()] if _worker else [])


@app.post("/providers")
async def create_provider(request: fastapi.Request) -> Any:
    """Adds the worker; any other kind upstream.

    The token `wrong` is refused as the worker refuses one it was not
    started with.
    """
    body = await request.json()
    if body["kind"] != "bloom":
        return await forward("providers", request)
    if body.get("api_key") == "wrong":
        return _problem(
            502,
            "provider_key_rejected",
            "Bad Gateway",
            "GPU box refused the key: check that it is the worker's "
            "BLOOM_MODELS_TOKEN.",
        )
    _deleted.update(there=False, seen=False)
    _worker.update(
        {
            "id": _WORKER,
            "kind": "bloom",
            "name": body.get("name") or "GPU box",
            "base_url": body["base_url"],
            "host": "gpu.example.com",
            "logo": "cloud",
            "has_key": True,
            "private": False,
            "status": "ok",
            "status_detail": None,
            "checked_at": _AT,
            "models": [],
        }
    )
    return fastapi.responses.JSONResponse(
        {"provider": _worker_out(), "available": [_worker_model(False)]},
        status_code=201,
    )


@app.api_route("/providers/{provider_id}", methods=["GET", "PATCH", "DELETE"])
async def provider(provider_id: str, request: fastapi.Request) -> Any:
    """The worker, or another provider upstream."""
    if provider_id != _WORKER or not _worker:
        return await forward(f"providers/{provider_id}", request)
    if request.method == "DELETE":
        _worker.clear()
        for role in [r for r, at in _bound.items() if at == _WORKER_VARIANT]:
            del _bound[role]
        return fastapi.Response(status_code=204)
    return _worker_out()


@app.post("/providers/{provider_id}/test")
async def test_provider(provider_id: str, request: fastapi.Request) -> Any:
    """Checks the worker, listing what it offers; a deleted one is missing."""
    if provider_id != _WORKER or not _worker:
        return await forward(f"providers/{provider_id}/test", request)
    _deleted["seen"] = _deleted["there"]
    exposed = bool(_worker["models"])
    available = [] if _deleted["there"] else [_worker_model(exposed)]
    return {"provider": _worker_out(), "available": available}


@app.put("/providers/{provider_id}/models")
async def set_models(provider_id: str, request: fastapi.Request) -> Any:
    """Chooses whether the worker offers its SDXL."""
    if provider_id != _WORKER or not _worker:
        return await forward(f"providers/{provider_id}/models", request)
    models = (await request.json())["models"]
    _worker["models"] = [model["model"] for model in models]
    return _worker_out()


@app.post("/plan")
async def plan(request: fastapi.Request) -> Any:
    """Plans image slots here, and the rest upstream."""
    body = await request.json()
    sent = await _upstream.post("/plan", json=body, headers=_auth(request))
    planned = sent.json()
    for index, slot in enumerate(body["slots"]):
        if slot["capability"] == "image":
            planned["slots"][index] = _image_plan(slot["role"])
    return planned


def _png(width: int, height: int, seed: int | str) -> bytes:
    """A gradient between two colours the seed picks, as PNG."""
    top, bottom = _colours(seed)
    rows = b"".join(
        b"\0"
        + bytes(
            round(a + (b - a) * y / max(1, height - 1))
            for a, b in zip(top, bottom, strict=True)
        )
        * width
        for y in range(height)
    )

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
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


# The values of a channel of a pixel.
_VALUES = 256


def _webp(width: int, height: int, rows: list[bytes]) -> bytes:
    """Rows of RGB pixels as a lossless WebP, as Bloom's previews are WebPs.

    The simplest VP8L stream: no transforms, every channel's 256 values
    coded in 8 bits each (`developers.google.com/speed/webp/docs/
    webp_lossless_bitstream_specification`).
    """
    bits: list[int] = []

    def put(value: int, count: int) -> None:
        bits.extend((value >> at) & 1 for at in range(count))

    def code(value: int) -> None:
        # A prefix code is read a bit at a time from its first.
        bits.extend((value >> at) & 1 for at in range(7, -1, -1))

    def every_value_in_8_bits(size: int) -> None:
        put(0, 1)  # A normal code, then the code of its code lengths:
        put(12 - 4, 4)  # 12 of them, the order's 3rd (0) and 12th (8)
        for at in range(12):  # one bit each.
            put(1 if at in (2, 11) else 0, 3)
        put(0, 1)  # Lengths of every symbol follow:
        bits.extend(1 if each < _VALUES else 0 for each in range(size))

    def one_symbol(symbol: int) -> None:
        put(1, 1)  # A simple code of one symbol, which takes no bits.
        put(0, 1)
        put(1, 1)
        put(symbol, 8)

    put(0x2F, 8)
    put(width - 1, 14)
    put(height - 1, 14)
    put(0, 1)  # No alpha, version 0, no transforms, colour cache or
    put(0, 3)  # meta codes.
    put(0, 3)
    every_value_in_8_bits(_VALUES + 24)  # Green and lengths of copies.
    every_value_in_8_bits(_VALUES)  # Red.
    every_value_in_8_bits(_VALUES)  # Blue.
    one_symbol(255)  # Alpha: opaque.
    one_symbol(0)  # Distances: none.
    for row in rows:
        for x in range(width):
            red, green, blue = row[3 * x : 3 * x + 3]
            code(green)
            code(red)
            code(blue)
    data = bytes(
        sum(bit << at for at, bit in enumerate(bits[start : start + 8]))
        for start in range(0, len(bits), 8)
    )
    chunk = (
        b"VP8L" + struct.pack("<I", len(data)) + data + b"\0" * (len(data) % 2)
    )
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _colours(seed: int | str) -> tuple[list[int], list[int]]:
    pick = random.Random(seed)
    top, bottom = (
        [pick.randrange(40, 230) for _ in range(3)] for _ in range(2)
    )
    return top, bottom


def _preview(width: int, height: int, seed: int | str, done: float) -> bytes:
    """The gradient a seed picks, coming out of noise: `done` from 0 to 1."""
    top, bottom = _colours(seed)
    side = 64
    width, height = (
        (side, max(1, side * height // width))
        if width >= height
        else (max(1, side * width // height), side)
    )
    noise = random.Random(f"{seed}{done}")
    rows = [
        bytes(
            min(
                255,
                max(
                    0,
                    round(
                        a
                        + (b - a) * y / max(1, height - 1)
                        + noise.randint(-90, 90) * (1 - done)
                    ),
                ),
            )
            for _ in range(width)
            for a, b in zip(top, bottom, strict=True)
        )
        for y in range(height)
    ]
    return _webp(width, height, rows)


_SAID = (
    "prompt",
    "negative_prompt",
    "sampler",
    "scheduler",
    "steps",
    "cfg_scale",
    "loras",
)
# Every picture request, oldest first, as `GET /e2e/images` gives them.
_received: list[dict[str, Any]] = []


@app.get("/e2e/images")
async def received() -> list[dict[str, Any]]:
    """The picture requests the stand-in was sent, oldest first."""
    return _received


@app.post("/v1/images/generations")
async def images(body: dict[str, Any]) -> Any:
    """Draws one gradient of the size asked, as the model manager would."""
    # With the variant that draws it, which may be a worker's.
    _received.append({**body, "variant": _variant_of(body["model"])})
    if body["prompt"].startswith("Too many references"):
        return fastapi.responses.JSONResponse(
            {
                "type": "about:blank",
                "title": "Not enough memory",
                "status": 503,
                "code": "insufficient_memory",
                "detail": "FLUX.2 klein 4B cannot take 3 reference pictures: "
                "it needs at least 4.4 GB on the GPU, where pinned models "
                "hold 8.6 GB, leaving 2.5 GB. Send at most 1 reference "
                "picture, or unpin a model.",
            },
            status_code=503,
            media_type="application/problem+json",
        )
    name, _, _, variant, image = _painter_of(body["model"])
    native = image["size"]
    width, height = (native, native)
    if body.get("size", "auto") != "auto":
        width, height = (int(side) for side in body["size"].split("x"))
    notes = []
    # A hires fix draws its second pass; both are scaled alike.
    first = (width, height)
    if "hires" in body:
        width, height = (int(side) for side in body["hires"]["size"].split("x"))
    scale = min(1.0, math.sqrt(native * native / (width * height)))
    width = int(width * scale) // 16 * 16
    height = int(height * scale) // 16 * 16
    if "hires" in body and scale < 1:
        drawn = [int(side * scale) // 16 * 16 for side in first]
        notes.append(
            {
                "code": "scaled",
                "message": f"Drawn at {drawn[0]} × {drawn[1]}, then {width} × "
                f"{height}: the second pass is kept within what {name} draws "
                "well.",
            }
        )
    seed = body.get("seed")
    seed = random.randrange(2**31) if seed is None else seed
    # The picture follows all the request says, as a model's would: the
    # same picture is the same request.
    said = json.dumps(
        [body.get(name) for name in _SAID] + [width, height, seed]
    )
    done = {
        "type": "image_generation.completed",
        "b64_json": base64.b64encode(_png(width, height, said)).decode(),
        "seed": seed,
        "size": f"{width}x{height}",
        "steps": body.get("steps") or image["steps"],
        "cfg_scale": body.get("cfg_scale") or image.get("cfg_scale", 1.0),
        "guidance": None,
        "strength": (body.get("strength") or image.get("strength"))
        if "init_image" in body
        else None,
        "sampler": body.get("sampler") or image.get("sampler"),
        "scheduler": body.get("scheduler"),
        "model": _VARIANTS[variant],
        # A worker's picture is named as the model manager names it.
        "variant": _variant_of(body["model"]),
        "loras": body.get("loras", []),
        "notes": notes,
    }

    passes = 2 if "hires" in body else 1
    step_s = 1.0 if body["prompt"].startswith("Slowly") else 0.3 / _STEPS

    async def stream() -> AsyncIterator[str]:
        for at in range(passes * _STEPS):
            await asyncio.sleep(step_s)
            progress = (at + 1) / (passes * _STEPS + 1)
            event = {"type": "image_generation.progress", "progress": progress}
            yield f"data: {json.dumps(event)}\n\n"
            if not (body.get("previews") and body.get("stream")):
                continue
            step = at % _STEPS + 1
            shown = _preview(width, height, said, step / _STEPS)
            preview = {
                "type": "image_generation.preview",
                "index": 0,
                "pass": at // _STEPS + 1,
                "step": step,
                "total_steps": _STEPS,
                "b64_json": base64.b64encode(shown).decode(),
                "output_format": "webp",
            }
            yield f"data: {json.dumps(preview)}\n\n"
        await asyncio.sleep(step_s)
        yield f"data: {json.dumps(done)}\n\n"

    return fastapi.responses.StreamingResponse(
        stream(), media_type="text/event-stream"
    )


@app.post("/v1/images/graph")
async def image_graph(body: dict[str, Any]) -> Any:
    """Draws a graph of classic nodes as the request it folds into.

    Only what the e2e suite needs of the fold: the prompts, the first
    KSampler's settings, the Load LoRAs it samples through, the Empty
    Latent Image's size, a second KSampler as `hires`, and two refusals,
    on their nodes: a third KSampler, and a Model Sampling node, since the
    stand-in's models are not shifted.
    """
    nodes = body["nodes"]

    def source(node: dict[str, Any], name: str) -> str:
        return node["inputs"][name]["from"]

    [decode] = [n for n in nodes.values() if n["type"] == "sd.vae_decode"]
    samplers = []
    at = source(decode, "samples")
    while at:
        node = nodes[at]
        if node["type"] == "sd.sampler":
            samplers.append(at)
            at = source(node, "latent_image")
        elif "samples" in node["inputs"]:
            # Between two KSamplers: an upscale or a mask.
            at = source(node, "samples")
        else:
            break
    if len(samplers) > _PASSES:
        return _not_expressible(
            samplers[0],
            f"KSampler “{samplers[0]}” samples a third time what other "
            "KSamplers made, and Bloom’s engine samples a picture at most "
            "twice. Remove a KSampler, or put a VAE Decode and a VAE "
            "Encode between two of them.",
        )
    first = samplers[-1]
    given = nodes[first]["inputs"]
    model = source(nodes[first], "model")
    loras, model = _loras(nodes, model)
    if nodes[model]["type"] != "sd.load_checkpoint":
        return _not_expressible(
            model,
            f"Model Sampling “{model}” shifts the schedule its way, and "
            f"Bloom’s engine runs {_painter_of(body['model'])[0]}’s schedule "
            "as it is, unshifted. Remove the node.",
        )
    request: dict[str, Any] = {
        "model": body["model"],
        "stream": body.get("stream", False),
        "previews": body.get("previews", False),
    }
    if loras:
        request["loras"] = loras
    latent = nodes[source(nodes[first], "latent_image")]
    width = latent["inputs"].get("width")
    height = latent["inputs"].get("height")
    if latent["type"] == "sd.empty_latent" and (width or height):
        request["size"] = f"{width or height}x{height or width}"

    def text(side: str) -> str | None:
        at = nodes[source(nodes[first], side)]
        while at["type"] != "sd.encode_prompt":
            at = nodes[source(at, "conditioning")]
        return at["inputs"].get("text")

    request["prompt"] = text("positive")
    if negative := text("negative"):
        request["negative_prompt"] = negative
    named = {
        "seed": "seed",
        "steps": "steps",
        "cfg": "cfg_scale",
        "sampler_name": "sampler",
        "scheduler": "scheduler",
    }
    for name, to in named.items():
        if given.get(name) is not None:
            request[to] = given[name]
    if len(samplers) == _PASSES:
        request["hires"] = _hires(nodes, samplers, request)
    return await images(request)


def _loras(
    nodes: dict[str, Any], model: str
) -> tuple[list[dict[str, Any]], str]:
    """The Load LoRAs a model comes through, and the node before them."""
    loras = []
    while nodes[model]["type"] in ("sd.load_lora", "sd.load_lora_model_only"):
        given = nodes[model]["inputs"]
        strength = given.get("strength_model", 1.0)
        loras.insert(0, {"id": given["lora_name"], "strength": strength})
        model = nodes[model]["inputs"]["model"]["from"]
    return loras, model


def _hires(
    nodes: dict[str, Any], samplers: list[str], request: dict[str, Any]
) -> dict[str, Any]:
    """The second KSampler as `hires`; it has the first's seed."""
    second, first = (nodes[each]["inputs"] for each in samplers)
    if second.get("seed") != first.get("seed"):
        message = "The Lab sends both passes one seed."
        raise AssertionError(message)
    native = _painter_of(request["model"])[4]["size"]
    width, height = native, native
    if "size" in request:
        width, height = (int(side) for side in request["size"].split("x"))
    upscale = nodes[second["latent_image"]["from"]]["inputs"]
    if "scale_by" in upscale:
        scale = upscale["scale_by"]
        width = round(width / 8 * scale) * 8
        height = round(height / 8 * scale) * 8
    else:
        width = upscale.get("width", width)
        height = upscale.get("height", height)
    return {"size": f"{width}x{height}", "denoise": second.get("denoise", 1)}


def _painter_of(role: str) -> tuple[Any, ...]:
    """The catalog entry of the model drawing for a role, here or there."""
    variant = _variant_of(role).removeprefix(f"{_WORKER}:")
    return _PAINTERS[_VARIANTS[variant]]


# Bloom's engine samples a picture at most twice.
_PASSES = 2
# The steps of each pass the stand-in shows.
_STEPS = 4


def _not_expressible(node: str, detail: str) -> fastapi.responses.JSONResponse:
    return fastapi.responses.JSONResponse(
        {
            "type": "about:blank",
            "title": "Not expressible",
            "status": 400,
            "code": "not_expressible",
            "node": node,
            "detail": detail,
        },
        status_code=400,
        media_type="application/problem+json",
    )


@app.api_route(
    "/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"]
)
async def forward(path: str, request: fastapi.Request) -> Any:
    """Passes the request to the upstream model manager as it came."""
    sent = _upstream.build_request(
        request.method,
        f"/{path}",
        params=request.query_params,
        headers={
            key: value
            for key, value in request.headers.items()
            if key.lower() not in {"host", "content-length"}
        },
        content=await request.body(),
    )
    response = await _upstream.send(sent, stream=True)
    return fastapi.responses.StreamingResponse(
        response.aiter_raw(),
        status_code=response.status_code,
        headers={
            key: value
            for key, value in response.headers.items()
            if key.lower() not in {"content-length", "transfer-encoding"}
        },
        background=background.BackgroundTask(response.aclose),
    )
