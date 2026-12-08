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
import io
import json
from typing import Annotated, Any, Literal

from fastapi import responses
import httpx
from PIL import Image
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
# A picture's previews, when asked for: one a step of each of its two
# passes at most (100 steps each), each a small WebP and its fields.
_PREVIEWS = 2 * 100
_PREVIEW_EVENT_BYTES = pictures.PREVIEW_BYTES + 256
# A request's most pictures (`n`), and the longest schedule `sd-server`
# makes, which a pass from a starting picture reports a part of.
_MOST_PICTURES = 4
_MOST_STEPS = 10_000
# A refusal is a short document, sent at once.
_PROBLEM_BYTES = 2**20
_PROBLEM_SECONDS = 30
# How long a picture may take whole, beyond waiting in the worker's
# queue: a large one on a slow GPU takes minutes, not half an hour.
_DRAWING_SECONDS = 1800


class _Progress(pydantic.BaseModel):
    type: Literal["image_generation.progress"]
    progress: Annotated[float, pydantic.Field(ge=0, le=1)]
    stage: str | None = None


class _Preview(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(serialize_by_alias=True)

    type: Literal["image_generation.preview"]
    index: Annotated[int, pydantic.Field(ge=0, lt=_MOST_PICTURES)]
    # A picture's passes: a hires fix has two.
    pass_: Annotated[int, pydantic.Field(alias="pass", ge=1, le=2)]
    step: Annotated[int, pydantic.Field(ge=1, le=_MOST_STEPS)]
    total_steps: Annotated[int, pydantic.Field(ge=1, le=_MOST_STEPS)]
    b64_json: Annotated[str, pydantic.Field(max_length=pictures.PREVIEW_BYTES)]
    output_format: Literal["webp"]

    @pydantic.model_validator(mode="after")
    def _within(self) -> "_Preview":
        if self.step > self.total_steps:
            raise ValueError("a step past its pass")
        return self


class _Completed(schemas.ImageOut, schemas.ImageRecipe):
    """One picture of a stream, as `_image_events` sends it here."""

    type: Literal["image_generation.completed"]
    index: Annotated[int, pydantic.Field(ge=0)]
    created_at: int


class _Failed(pydantic.BaseModel):
    type: Literal["error"]
    code: str
    detail: str


_EVENT = pydantic.TypeAdapter(
    Annotated[
        _Progress | _Preview | _Completed | _Failed,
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
    asked, previews = _forwarded(body, model)
    request = rt.client.build_request(
        "POST",
        f"{provider.base_url}/v1{path}",
        json=asked,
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
        loop = asyncio.get_running_loop()
        try:
            # Not the drawing's deadline: a refusal trickled out slowly
            # would hold the request, and the module's slot, all that time.
            async with asyncio.timeout_at(
                min(deadline, loop.time() + _PROBLEM_SECONDS)
            ):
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
    count = getattr(body, "n", 1)
    limit = _limit(model, count)
    if previews:
        limit += count * _PREVIEWS * _PREVIEW_EVENT_BYTES
    if getattr(body, "stream", False):
        if kind != "text/event-stream":
            await reply.aclose()
            raise providers.unexpected(
                provider, "answered a request for events with something else."
            )
        return responses.StreamingResponse(
            _events(
                provider,
                model,
                reply,
                variant,
                count if previews else 0,
                limit,
                deadline,
            ),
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
        _answer(provider, model, content, variant).model_dump_json(),
        media_type="application/json",
    )


def _forwarded(
    body: pydantic.BaseModel, model: state.RemoteModel
) -> tuple[dict[str, Any], bool]:
    """What a worker is sent of a request, and whether it asks for previews.

    Only a worker whose catalog says it sends previews is asked for them:
    one of an earlier release refuses the field, and draws without.
    """
    sent = body.model_dump(mode="json", exclude_unset=True)
    if not model.previews:
        sent.pop("previews", None)
    return sent, bool(sent.get("previews"))


def _limit(model: state.RemoteModel, count: int) -> int:
    """The most bytes an answer of `count` pictures of the model may take.

    A model draws within its native area, a hires fix's second pass too.
    """
    return count * _pixels(model) * _BYTES_PER_PIXEL + _SLACK


def _pixels(model: state.RemoteModel) -> int:
    """The most pixels a picture of the model has, as Bloom draws it."""
    if model.image is None:
        return pictures.PIXELS
    return min(model.image.size**2, pictures.PIXELS)


def _answer(
    provider: state.Provider,
    model: state.RemoteModel,
    content: bytes,
    variant: str,
) -> schemas.ImagesOut:
    try:
        out = schemas.ImagesOut.model_validate_json(content)
    except pydantic.ValidationError:
        raise providers.unexpected(
            provider, "answered with something other than pictures."
        ) from None
    for picture in out.data:
        _check_png(provider, model, picture.b64_json)
    return out.model_copy(update={"variant": variant})


def _check_png(
    provider: state.Provider, model: state.RemoteModel, sent: str
) -> None:
    """Refuses a picture that is not a PNG Bloom could have drawn.

    The decoder reads its size, as every reader of it will: Pillow reads
    every chunk before the pixels, so a size in a header of another kind,
    or a second header, does not pass. Bloom draws a model's pictures
    within its native area (a hires fix's second pass too); its pixels
    are not decoded here.
    """
    try:
        data = base64.b64decode(sent, validate=True)
        with Image.open(io.BytesIO(data), formats=("PNG",)) as picture:
            width, height = picture.size
    except (binascii.Error, ValueError, OSError, Image.DecompressionBombError):
        raise providers.unexpected(
            provider, "sent a picture that is no PNG."
        ) from None
    if width * height > _pixels(model):
        raise providers.unexpected(
            provider,
            f"sent a picture of {width} × {height}, larger than "
            f"{model.name} draws.",
        )


def _check_preview(provider: state.Provider, sent: str) -> None:
    """Refuses a preview that is not a WebP Bloom could have made.

    It is decoded whole, as the page that shows it will: its size is read
    first, so at most `PREVIEW_SIDE` squared pixels are.
    """
    try:
        data = base64.b64decode(sent, validate=True)
        with Image.open(io.BytesIO(data), formats=("WEBP",)) as picture:
            width, height = picture.size
            if max(width, height) <= pictures.PREVIEW_SIDE:
                picture.load()
    except (binascii.Error, ValueError, OSError, Image.DecompressionBombError):
        raise providers.unexpected(
            provider, "sent a preview that is no WebP."
        ) from None
    if max(width, height) > pictures.PREVIEW_SIDE:
        raise providers.unexpected(
            provider,
            f"sent a preview of {width} × {height}, larger than Bloom "
            "makes them.",
        )


async def _events(
    provider: state.Provider,
    model: state.RemoteModel,
    reply: httpx.Response,
    variant: str,
    previewed: int,
    limit: int,
    deadline: float,
) -> AsyncIterator[bytes]:
    """Relays a worker's events; one that fails midway ends with an error.

    Only this Bloom's own events pass, re-serialized; anything else, or
    more than its pictures can weigh, ends the stream as a failure.
    `previewed` is how many pictures previews were asked for, 0 for none.
    """
    try:
        async with asyncio.timeout_at(deadline):
            async for line in _lines(provider, reply, limit, _limit(model, 1)):
                if line.startswith(b"data:"):
                    yield b"data: " + _event(
                        provider, model, line[5:], variant, previewed
                    )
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
    provider: state.Provider,
    reply: httpx.Response,
    limit: int,
    line_limit: int,
) -> AsyncIterator[bytes]:
    """A stream's lines, at most `limit` bytes in all, `line_limit` each.

    A line holds at most one picture: held whole, it is the most of the
    worker's answer this process holds at once.
    """
    buffer = bytearray()
    total = 0
    async for chunk in reply.aiter_bytes():
        total += len(chunk)
        if total > limit or len(buffer) + len(chunk) > line_limit:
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


def _event(
    provider: state.Provider,
    model: state.RemoteModel,
    data: bytes,
    variant: str,
    previewed: int,
) -> bytes:
    try:
        event = _EVENT.validate_json(data)
    except pydantic.ValidationError:
        raise providers.unexpected(
            provider, "sent an event Bloom does not know."
        ) from None
    if isinstance(event, _Preview):
        if event.index >= previewed:
            raise providers.unexpected(
                provider, "sent a preview Bloom did not ask for."
            )
        _check_preview(provider, event.b64_json)
    elif isinstance(event, _Completed):
        _check_png(provider, model, event.b64_json)
        event = event.model_copy(update={"variant": variant})
    elif isinstance(event, _Failed):
        detail = providers.worker_words(provider, event.code, event.detail)
        event = event.model_copy(update={"detail": detail})
    return event.model_dump_json().encode()


def _error(code: str, detail: str) -> bytes:
    event = {"type": "error", "code": code, "detail": detail}
    return f"data: {json.dumps(event)}\n\n".encode()
