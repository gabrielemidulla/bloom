"""Pictures drawn by a Bloom worker: what goes to it and what comes back.

A worker is another Bloom's model manager (a provider of kind `bloom`).
It may run on a host this Bloom does not control, so what it answers is
read as closely as what a person sends: bounded in size and in time, and
read as this Bloom's own answer shapes and sent on as those, so nothing
else passes. Its refusals come back in its own words (see
`providers.worker_problem`).
"""

import asyncio
import base64
import binascii
from collections.abc import AsyncIterator
import json
import struct
from typing import Annotated, Literal

from fastapi import responses
import httpx
import pydantic
from starlette import background

from app import pictures
from app import problems
from app import providers
from app import runtime
from app import schemas
from app import state

# Which picture a worker draws: an image variant of its own catalog.
VARIANT_HEADER = "X-Bloom-Variant"
# Which version of this API the request was written for: a worker of
# another refuses it rather than misread it (`worker_incompatible`).
API_HEADER = "X-Bloom-Api"
# A PNG takes at most about 4 bytes a pixel (RGBA) and base64 a third
# more; twice that leaves room for PNG's own overhead.
_BYTES_PER_PIXEL = 11
# Beyond the pictures: progress events, notes, field names.
_SLACK = 2**20
# A refusal is a short document.
_PROBLEM_BYTES = 2**20
# How long a picture may take whole, beyond waiting in the worker's
# queue: a large one on a slow GPU takes minutes, not half an hour.
_DRAWING_SECONDS = 1800
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class _Progress(pydantic.BaseModel):
    type: Literal["image_generation.progress"]
    progress: Annotated[float, pydantic.Field(ge=0, le=1)]
    stage: str | None = None


class _Completed(pydantic.BaseModel):
    """One picture of a stream, as `_image_events` sends it here."""

    type: Literal["image_generation.completed"]
    index: Annotated[int, pydantic.Field(ge=0)]
    b64_json: str
    seed: int
    output_format: Literal["png"] = "png"
    created_at: int
    size: str
    steps: int
    cfg_scale: float
    guidance: float | None = None
    strength: float | None = None
    sampler: str | None = None
    scheduler: str | None = None
    model: str
    variant: str
    loras: list[schemas.LoraIn] = []
    notes: list[schemas.Note] = []


class _Failed(pydantic.BaseModel):
    type: Literal["error"]
    code: str
    detail: str


_EVENT = pydantic.TypeAdapter(
    Annotated[
        _Progress | _Completed | _Failed,
        pydantic.Field(discriminator="type"),
    ]
)


async def draw(
    rt: runtime.Runtime,
    provider: state.Provider,
    model: state.RemoteModel,
    variant: str,
    body: pydantic.BaseModel,
    path: str,
    *,
    unnamed: bool,
) -> responses.Response:
    """Has a worker draw a picture request, and relays its answer.

    The request was checked here by the schema the worker checks it with,
    and goes as it came, naming the variant and this API's version; the
    worker draws it with its own LoRAs and limits. Its answer and events
    come back one for one as this Bloom's shapes, the variant named as
    here (`variant`).

    Raises:
        problems.ProblemError: The worker could not be reached, refused,
            or answered something Bloom cannot use (`provider_error`).
    """
    await providers.check_base_url(provider.base_url)
    api_key = rt.api_key(provider)
    sent = providers.headers(provider.kind, api_key) | {
        VARIANT_HEADER: model.model,
        API_HEADER: str(providers.API_VERSION),
    }
    if unnamed:
        sent["X-Bloom-Unnamed"] = "true"
    request = rt.client.build_request(
        "POST",
        f"{provider.base_url}/v1{path}",
        json=body.model_dump(mode="json", exclude_unset=True),
        headers=sent,
        timeout=providers.TIMEOUT,
    )
    deadline = (
        asyncio.get_running_loop().time()
        + rt.settings.queue_timeout
        + _DRAWING_SECONDS
    )
    try:
        async with asyncio.timeout_at(deadline):
            reply = await rt.client.send(
                request, stream=True, follow_redirects=False
            )
    except (httpx.HTTPError, TimeoutError) as error:
        problem = providers.unreachable(provider, error)
        providers.record(rt.state, provider, problem)
        raise problem from None
    if not reply.is_success:
        try:
            async with asyncio.timeout_at(deadline):
                content = await providers.read(provider, reply, _PROBLEM_BYTES)
        except (httpx.HTTPError, TimeoutError, problems.ProblemError):
            content = b""
        finally:
            await reply.aclose()
        problem = providers.worker_problem(
            provider, model, reply, content, api_key
        )
        providers.record(rt.state, provider, problem)
        raise problem
    if provider.status != "ok":
        providers.record(rt.state, provider, None)
    # Its own answer says what it is; its headers are not trusted for it.
    kind = reply.headers.get("content-type", "").split(";")[0].strip()
    limit = _limit(model, getattr(body, "n", 1))
    if getattr(body, "stream", False):
        if kind != "text/event-stream":
            await reply.aclose()
            raise providers.unexpected(
                provider, "answered a request for events with something else."
            )
        return responses.StreamingResponse(
            _events(provider, reply, variant, limit, deadline),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            # Runs also when the client leaves midway, which cancels the
            # events without closing them: the worker then stops drawing.
            background=background.BackgroundTask(reply.aclose),
        )
    try:
        if kind != "application/json":
            raise providers.unexpected(
                provider, "answered with something other than pictures."
            )
        async with asyncio.timeout_at(deadline):
            content = await providers.read(provider, reply, limit)
    except (httpx.HTTPError, TimeoutError) as error:
        raise providers.unreachable(provider, error) from None
    finally:
        await reply.aclose()
    return responses.Response(
        _answer(provider, content, variant).model_dump_json(),
        media_type="application/json",
    )


def _limit(model: state.RemoteModel, count: int) -> int:
    """The most bytes an answer of `count` pictures of the model may take.

    A model draws within its native area, a hires fix's second pass too.
    """
    side = model.image.size if model.image else 1024
    return count * side * side * _BYTES_PER_PIXEL + _SLACK


def _answer(
    provider: state.Provider, content: bytes, variant: str
) -> schemas.ImagesOut:
    try:
        out = schemas.ImagesOut.model_validate_json(content)
    except pydantic.ValidationError:
        raise providers.unexpected(
            provider, "answered with something other than pictures."
        ) from None
    for picture in out.data:
        _check_png(provider, picture.b64_json)
    return out.model_copy(update={"variant": variant})


def _check_png(provider: state.Provider, sent: str) -> None:
    """Refuses a picture that is not a PNG of at most 16 MP.

    Its header is enough: the module that keeps it opens it as a PNG.
    """
    try:
        data = base64.b64decode(sent, validate=True)
    except binascii.Error:
        raise providers.unexpected(
            provider, "sent a picture that is not base64."
        ) from None
    if len(data) < 24 or not data.startswith(_PNG_SIGNATURE):  # noqa: PLR2004
        raise providers.unexpected(provider, "sent a picture that is no PNG.")
    width, height = struct.unpack(">II", data[16:24])
    if width * height > pictures.PIXELS:
        raise providers.unexpected(
            provider, "sent a picture larger than 16 megapixels."
        )


async def _events(
    provider: state.Provider,
    reply: httpx.Response,
    variant: str,
    limit: int,
    deadline: float,
) -> AsyncIterator[bytes]:
    """Relays a worker's events; one that fails midway ends with an error.

    Only this Bloom's own events pass, re-serialized; anything else, or
    more than its pictures can weigh, ends the stream as a failure.
    """
    try:
        async with asyncio.timeout_at(deadline):
            async for line in _lines(provider, reply, limit):
                if line.startswith(b"data:"):
                    yield b"data: " + _event(provider, line[5:], variant)
                    yield b"\n"
                elif not line.strip():
                    yield b"\n"
    except problems.ProblemError as problem:
        yield _error(problem.problem.code, problem.problem.detail)
    except TimeoutError:
        yield _error(
            "provider_unreachable",
            f"{provider.name} took too long to draw, so Bloom stopped "
            "waiting. Try again, or ask for fewer pictures.",
        )
    except httpx.HTTPError:
        yield _error(
            "provider_unreachable",
            f"{provider.name} stopped answering midway, so the pictures "
            "were not all drawn. Try again.",
        )
    finally:
        await reply.aclose()


async def _lines(
    provider: state.Provider, reply: httpx.Response, limit: int
) -> AsyncIterator[bytes]:
    """A stream's lines, at most `limit` bytes of them in all."""
    buffer = bytearray()
    total = 0
    async for chunk in reply.aiter_bytes():
        total += len(chunk)
        if total > limit:
            raise providers.unexpected(
                provider, "sent more than its pictures can weigh."
            )
        searched = len(buffer)
        buffer += chunk
        while (end := buffer.find(b"\n", searched)) != -1:
            yield bytes(buffer[:end]).rstrip(b"\r")
            del buffer[: end + 1]
            searched = 0
    if buffer:
        yield bytes(buffer)


def _event(provider: state.Provider, data: bytes, variant: str) -> bytes:
    try:
        event = _EVENT.validate_json(data)
    except pydantic.ValidationError:
        raise providers.unexpected(
            provider, "sent an event Bloom does not know."
        ) from None
    if isinstance(event, _Completed):
        _check_png(provider, event.b64_json)
        event = event.model_copy(update={"variant": variant})
    return event.model_dump_json().encode()


def _error(code: str, detail: str) -> bytes:
    event = {"type": "error", "code": code, "detail": detail}
    return f"data: {json.dumps(event)}\n\n".encode()
