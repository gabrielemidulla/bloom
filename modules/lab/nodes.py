"""What each node type does when it runs.

A node gets its inputs as values (text, a number, a picture) and returns
its outputs by name. Model nodes call the Lab's slots through `bloom-sdk`;
the model manager checks their settings and its refusal is the node's.
"""

import asyncio
from collections.abc import Awaitable, Callable
import dataclasses
import datetime
import http
import io
import random
import time
from typing import Any
import uuid

import bloom_sdk
from PIL import Image
from PIL import ImageOps

import media
import runlog
import workflow

Values = dict[str, Any]
Outputs = dict[
    str, runlog.TextOutput | runlog.NumberOutput | runlog.ImageOutput
]
# How often a model's text so far is told to readers.
_TELL_SECONDS = 0.25


class NodeError(Exception):
    """A node could not do its work: `code` and `detail`, for people.

    `node` is the node of its segment it is about, when the model manager
    named one.
    """

    def __init__(self, code: str, detail: str, node: str = "") -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.node = node


@dataclasses.dataclass
class Context:
    """What a node may use while it runs.

    Attributes:
        app: The Lab.
        user_id: Whose run it is.
        workflow_id: The workflow it runs.
        tell: Hands readers the node's progress, its fraction done and
            text so far.
    """

    app: bloom_sdk.Module
    user_id: str
    workflow_id: str
    tell: Callable[[float | None, str | None], None]


Run = Callable[[Context, Values], Awaitable[Outputs]]


def too_long() -> NodeError:
    """The failure of a node whose text is over `MAX_MADE_TEXT`."""
    return NodeError(
        "text_too_long",
        f"This step’s text would be longer than "
        f"{workflow.MAX_MADE_TEXT:,} characters. Shorten what feeds it, "
        "or use fewer fields.",
    )


def _text(value: str) -> runlog.TextOutput:
    return runlog.TextOutput(value=value)


def _number(value: float) -> runlog.NumberOutput:
    return runlog.NumberOutput(value=value)


async def _keep(context: Context, picture: Image.Image) -> runlog.ImageOutput:
    kept = await asyncio.to_thread(media.keep, context.app.data_dir, picture)
    await media.hold(context.app.db, context.user_id, kept)
    return runlog.ImageOutput(id=kept.id, width=kept.width, height=kept.height)


async def _read(context: Context, picture: runlog.ImageOutput) -> Image.Image:
    return await asyncio.to_thread(media.read, context.app.data_dir, picture.id)


async def _text_node(_: Context, values: Values) -> Outputs:
    return {"text": _text(values["text"] or "")}


async def _template(_: Context, values: Values) -> Outputs:
    template: str = values["template"]

    def value(name: str) -> str:
        return str(values.get(name) or "")

    # Measured first: a short template repeating a long field could
    # otherwise make gigabytes before any check.
    length = len(template) + sum(
        len(value(found[1])) - len(found[0])
        for found in workflow.FIELD.finditer(template)
    )
    if length > workflow.MAX_MADE_TEXT:
        raise too_long()
    filled = workflow.FIELD.sub(lambda found: value(found[1]), template)
    return {"text": _text(filled)}


async def _number_node(_: Context, values: Values) -> Outputs:
    return {"number": _number(values["value"])}


async def _seed(_: Context, values: Values) -> Outputs:
    # A seed left empty is drawn before the run, so it is in the cache key
    # of what it feeds and shown on the node.
    return {"seed": _number(values["seed"])}


async def _picture(context: Context, values: Values) -> Outputs:
    kept = await media.held(context.app.db, context.user_id, values["picture"])
    if kept is None:
        raise NodeError(
            "picture_not_found",
            "This picture is no longer kept. Upload it again.",
        )
    return {
        "image": runlog.ImageOutput(
            id=kept.id, width=kept.width, height=kept.height
        )
    }


def _resized(
    picture: Image.Image, width: int, height: int, mode: str
) -> Image.Image:
    if mode == "fit":
        fitted = picture.copy()
        fitted.thumbnail((width, height), Image.Resampling.LANCZOS)
        return fitted
    if mode == "stretch":
        return picture.resize((width, height), Image.Resampling.LANCZOS)
    return ImageOps.fit(picture, (width, height), Image.Resampling.LANCZOS)


async def _resize(context: Context, values: Values) -> Outputs:
    picture = await _read(context, values["image"])
    made = await asyncio.to_thread(
        _resized,
        picture,
        int(values["width"]),
        int(values["height"]),
        values["mode"] or "fill",
    )
    return {"image": await _keep(context, made)}


async def _preview_image(_: Context, __: Values) -> Outputs:
    # The canvas shows the picture it is given.
    return {}


async def _save_image(context: Context, values: Values) -> Outputs:
    picture: runlog.ImageOutput = values["images"]
    await context.app.db.execute(
        "INSERT INTO gallery (id, user_id, picture_id, workflow_id, "
        "created_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (
            uuid.uuid4().hex,
            context.user_id,
            picture.id,
            context.workflow_id,
            datetime.datetime.now(datetime.UTC).isoformat(),
        ),
    )
    return {}


async def _chat(context: Context, values: Values) -> Outputs:
    messages: list[dict[str, str]] = []
    if values["instructions"]:
        messages.append({"role": "system", "content": values["instructions"]})
    messages.append({"role": "user", "content": values["prompt"]})
    options: dict[str, Any] = {}
    if values["seed"] is not None:
        options["seed"] = int(values["seed"])
    answer = ""
    told = 0.0
    async for piece in context.app.models.chat_stream(
        "writer", messages, thinking=False, **options
    ):
        answer += piece
        if len(answer) > workflow.MAX_MADE_TEXT:
            raise too_long()
        if time.monotonic() - told >= _TELL_SECONDS:
            told = time.monotonic()
            context.tell(None, answer)
    if not answer.strip():
        raise NodeError(
            "empty_answer", "The model gave an empty answer. Run it again."
        )
    return {"text": _text(answer.strip())}


def _png(picture: Image.Image) -> bytes:
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


async def _generate_image(context: Context, values: Values) -> Outputs:
    width, height = values["width"], values["height"]
    size = "auto"
    if width or height:
        # One side alone makes a square.
        size = f"{int(width or height)}x{int(height or width)}"
    pictures: dict[str, Any] = {}
    if values["init_image"] is not None:
        start = await _read(context, values["init_image"])
        pictures["init_image"] = await asyncio.to_thread(_png, start)
    references = [
        values[f"reference_{index}"]
        for index in range(1, 5)
        if values[f"reference_{index}"] is not None
    ]
    if references:
        pictures["ref_images"] = [
            await asyncio.to_thread(_png, await _read(context, each))
            for each in references
        ]

    image = await context.app.models.generate_image(
        "painter",
        values["prompt"],
        size=size,
        seed=None if values["seed"] is None else int(values["seed"]),
        steps=None if values["steps"] is None else int(values["steps"]),
        cfg_scale=values["cfg_scale"],
        guidance=values["guidance"],
        negative_prompt=values["negative_prompt"] or None,
        sampler=values["sampler"] or None,
        scheduler=values["scheduler"] or None,
        strength=values["strength"],
        on_progress=lambda fraction: context.tell(fraction, None),
        **pictures,
    )
    return {
        "image": await _keep_drawn(context, image),
        "seed": _number(image.seed),
    }


async def _keep_drawn(
    context: Context, image: bloom_sdk.GeneratedImage
) -> runlog.ImageOutput:
    try:
        picture = await asyncio.to_thread(media.open_png, image.data)
    except (ValueError, OSError) as e:
        raise NodeError(
            "invalid_image",
            "The model sent a picture the Lab cannot read. Run it again.",
        ) from e
    return await _keep(context, picture)


async def _vae_decode(context: Context, values: Values) -> Outputs:
    # Given its segment as the model manager takes it, pictures as the Lab
    # keeps them.
    graph: dict[str, dict[str, Any]] = values["graph"]
    for each in graph.values():
        for name, value in each["inputs"].items():
            if isinstance(value, runlog.ImageOutput):
                each["inputs"][name] = await asyncio.to_thread(
                    _png, await _read(context, value)
                )
    image = await context.app.models.generate_image_graph(
        "painter",
        graph,
        on_progress=lambda fraction: context.tell(fraction, None),
    )
    return {"image": await _keep_drawn(context, image)}


RUNS: dict[str, Run] = {
    "lab.text": _text_node,
    "lab.template": _template,
    "lab.number": _number_node,
    "lab.seed": _seed,
    "lab.picture": _picture,
    "lab.resize": _resize,
    "lab.save_image": _save_image,
    "lab.preview_image": _preview_image,
    "model.chat": _chat,
    "model.generate_image": _generate_image,
    # The other classic nodes run in its call: see `workflow.segment`.
    "sd.vae_decode": _vae_decode,
}
# Whose results are worth keeping: the rest cost less than a lookup, or
# do something each time.
CACHED = frozenset(
    {"lab.resize", "model.chat", "model.generate_image", "sd.vae_decode"}
)


def draw_seed() -> int:
    """A new seed."""
    return random.randrange(workflow.MAX_SEED + 1)


def busy(error: Exception) -> bool:
    """Whether a model refused work only because it has too much."""
    return (
        isinstance(error, bloom_sdk.BloomError)
        and error.status == http.HTTPStatus.TOO_MANY_REQUESTS
    )


def failure(error: Exception) -> NodeError:
    """A node's failure, from what its work raised."""
    if isinstance(error, NodeError):
        return error
    if isinstance(error, bloom_sdk.ProblemError):
        return NodeError(error.code, error.detail)
    if busy(error):
        return NodeError(
            "queue_full",
            "The model stayed busy with other work for too long. Run it "
            "again later.",
        )
    if isinstance(error, bloom_sdk.BloomError):
        return NodeError(error.code or "model_error", str(error), error.node)
    return NodeError(
        "node_failed",
        "This step failed unexpectedly. Run it again; if it fails again, "
        "an admin can read why in the Lab’s logs.",
    )
