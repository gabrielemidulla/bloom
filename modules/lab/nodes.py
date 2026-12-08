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
from bloom_sdk import inference
from PIL import Image
from PIL import ImageOps

import media
import ops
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
        show: Hands readers a preview of the picture it samples.
        notes: What its model said it gave up or changed, for people.
    """

    app: bloom_sdk.Module
    user_id: str
    workflow_id: str
    tell: Callable[[float | None, str | None], None]
    show: Callable[[inference.ImagePreview], None] = lambda _: None
    notes: list[str] = dataclasses.field(default_factory=list)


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


def number(value: float) -> runlog.NumberOutput:
    """A number a node gives."""
    return runlog.NumberOutput(value=value)


async def keep(context: Context, picture: Image.Image) -> runlog.ImageOutput:
    """Keeps a picture a node made, for the person whose run it is."""
    kept = await asyncio.to_thread(media.keep, context.app.data_dir, picture)
    await media.hold(context.app.db, context.user_id, kept)
    return runlog.ImageOutput(id=kept.id, width=kept.width, height=kept.height)


async def read(context: Context, picture: runlog.ImageOutput) -> Image.Image:
    """A picture a run kept."""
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
    return {"number": number(values["value"])}


async def _seed(_: Context, values: Values) -> Outputs:
    # A seed left empty is drawn before the run, so it is in the cache key
    # of what it feeds and shown on the node.
    return {"seed": number(values["seed"])}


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
    picture = await read(context, values["image"])
    made = await asyncio.to_thread(
        _resized,
        picture,
        int(values["width"]),
        int(values["height"]),
        values["mode"] or "fill",
    )
    return {"image": await keep(context, made)}


# The most pixels Grow Mask's tapered canvas may have: a few times a
# picture's, as each of its passes keeps a copy.
_GROW_CANVAS = 4 * media.MAX_PIXELS


def bounded(width: int, height: int, larger: str = "Scale it by more.") -> None:
    """Refuses to make a picture over `media.MAX_PIXELS`, before it does.

    Args:
        width: The picture's width, before it is made.
        height: Its height.
        larger: What to do when a side would be 0.
    """
    if min(width, height) < 1:
        side = "wide" if width < 1 else "high"
        raise NodeError(
            "picture_too_small",
            f"This would make a picture 0 pixels {side}. {larger}",
        )
    if width * height > media.MAX_PIXELS:
        raise NodeError(
            "picture_too_large",
            f"This would make a picture of {width:,} × {height:,} pixels, "
            f"and the Lab makes up to {media.MAX_PIXELS:,}. Make it smaller.",
        )


async def read_mask(context: Context, mask: runlog.ImageOutput) -> Image.Image:
    """A mask a run kept, as one grey channel."""
    return (await read(context, mask)).convert("L")


async def _crop(context: Context, values: Values) -> Outputs:
    picture = await read(context, values["image"])
    made = await asyncio.to_thread(
        ops.crop_image,
        picture,
        values["width"],
        values["height"],
        values["x"],
        values["y"],
    )
    return {"image": await keep(context, made)}


async def _scale_by(context: Context, values: Values) -> Outputs:
    picture = await read(context, values["image"])
    scale = values["scale_by"]
    bounded(round(picture.width * scale), round(picture.height * scale))
    made = await asyncio.to_thread(
        ops.scale_by, picture, values["upscale_method"], scale
    )
    return {"image": await keep(context, made)}


async def _invert(context: Context, values: Values) -> Outputs:
    picture = await read(context, values["image"])
    made = await asyncio.to_thread(ops.invert_image, picture)
    return {"image": await keep(context, made)}


async def _blend(context: Context, values: Values) -> Outputs:
    first = await read(context, values["image1"])
    second = await read(context, values["image2"])
    made = await asyncio.to_thread(
        ops.blend_images,
        first,
        second,
        values["blend_factor"],
        values["blend_mode"],
    )
    return {"image": await keep(context, made)}


async def _pad_for_outpaint(context: Context, values: Values) -> Outputs:
    picture = await read(context, values["image"])
    margins = tuple(values[side] for side in ("left", "top", "right", "bottom"))
    bounded(
        picture.width + margins[0] + margins[2],
        picture.height + margins[1] + margins[3],
    )
    padded, mask = await asyncio.to_thread(
        ops.pad_for_outpaint, picture, margins, values["feathering"]
    )
    return {
        "image": await keep(context, padded),
        "mask": await keep(context, mask),
    }


async def _solid_mask(context: Context, values: Values) -> Outputs:
    bounded(values["width"], values["height"])
    made = await asyncio.to_thread(
        ops.solid_mask,
        values["value"],
        values["width"],
        values["height"],
    )
    return {"mask": await keep(context, made)}


async def _invert_mask(context: Context, values: Values) -> Outputs:
    mask = await read_mask(context, values["mask"])
    made = await asyncio.to_thread(ops.invert_mask, mask)
    return {"mask": await keep(context, made)}


async def _grow_mask(context: Context, values: Values) -> Outputs:
    mask = await read_mask(context, values["mask"])
    tapered = values["tapered_corners"] != "false"
    steps = ops.grow_steps((mask.height, mask.width), values["expand"], tapered)
    # A tapered mask is grown on a canvas wider by `steps` each side, unless
    # it becomes solid.
    canvas = (mask.height + 2 * steps) * (mask.width + 2 * steps)
    if (
        tapered
        and steps < mask.height + mask.width - 1
        and (canvas > _GROW_CANVAS)
    ):
        raise NodeError(
            "picture_too_large",
            f"Growing this {mask.width:,} × {mask.height:,} mask by {steps:,} "
            "pixels with tapered corners takes more memory than the Lab "
            "gives a step. Grow it by less, or set Tapered to false.",
        )
    made = await asyncio.to_thread(
        ops.grow_mask, mask, values["expand"], tapered
    )
    return {"mask": await keep(context, made)}


async def _feather_mask(context: Context, values: Values) -> Outputs:
    mask = await read_mask(context, values["mask"])
    sides = [values[side] for side in ("left", "top", "right", "bottom")]
    made = await asyncio.to_thread(ops.feather_mask, mask, *sides)
    return {"mask": await keep(context, made)}


async def _composite_masks(context: Context, values: Values) -> Outputs:
    destination = await read_mask(context, values["destination"])
    source = await read_mask(context, values["source"])
    made = await asyncio.to_thread(
        ops.composite_masks,
        destination,
        source,
        values["x"],
        values["y"],
        values["operation"],
    )
    return {"mask": await keep(context, made)}


async def _threshold_mask(context: Context, values: Values) -> Outputs:
    mask = await read_mask(context, values["mask"])
    made = await asyncio.to_thread(ops.threshold_mask, mask, values["value"])
    return {"mask": await keep(context, made)}


async def _image_to_mask(context: Context, values: Values) -> Outputs:
    picture = await read(context, values["image"])
    made = await asyncio.to_thread(
        ops.image_to_mask, picture, values["channel"]
    )
    return {"mask": await keep(context, made)}


async def _mask_to_image(context: Context, values: Values) -> Outputs:
    mask = await read_mask(context, values["mask"])
    made = await asyncio.to_thread(ops.mask_to_image, mask)
    return {"image": await keep(context, made)}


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
        start = await read(context, values["init_image"])
        pictures["init_image"] = await asyncio.to_thread(_png, start)
    references = [
        values[f"reference_{index}"]
        for index in range(1, 5)
        if values[f"reference_{index}"] is not None
    ]
    if references:
        pictures["ref_images"] = [
            await asyncio.to_thread(_png, await read(context, each))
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
        on_preview=context.show,
        **pictures,
    )
    context.notes.extend(image.notes)
    return {
        "image": await _keep_drawn(context, image),
        "seed": number(image.seed),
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
    return await keep(context, picture)


async def _vae_decode(context: Context, values: Values) -> Outputs:
    # Given its segment as the model manager takes it, pictures as the Lab
    # keeps them.
    graph: dict[str, dict[str, Any]] = values["graph"]
    for each in graph.values():
        for name, value in each["inputs"].items():
            if isinstance(value, runlog.ImageOutput):
                each["inputs"][name] = await asyncio.to_thread(
                    _png, await read(context, value)
                )
    image = await context.app.models.generate_image_graph(
        "painter",
        graph,
        on_progress=lambda fraction: context.tell(fraction, None),
        on_preview=context.show,
    )
    context.notes.extend(image.notes)
    return {"image": await _keep_drawn(context, image)}


# How each node type that runs on its own runs; what it is, `workflow`
# says (a test holds the two to the same types).
RUNS: dict[str, Run] = {
    "lab.text": _text_node,
    "lab.template": _template,
    "lab.number": _number_node,
    "lab.seed": _seed,
    "lab.picture": _picture,
    "lab.resize": _resize,
    "lab.save_image": _save_image,
    "lab.preview_image": _preview_image,
    "lab.crop": _crop,
    "lab.scale_by": _scale_by,
    "lab.invert": _invert,
    "lab.blend": _blend,
    "lab.pad_for_outpaint": _pad_for_outpaint,
    "lab.solid_mask": _solid_mask,
    "lab.invert_mask": _invert_mask,
    "lab.grow_mask": _grow_mask,
    "lab.feather_mask": _feather_mask,
    "lab.composite_masks": _composite_masks,
    "lab.threshold_mask": _threshold_mask,
    "lab.image_to_mask": _image_to_mask,
    "lab.mask_to_image": _mask_to_image,
    "model.chat": _chat,
    "model.generate_image": _generate_image,
    # The other classic nodes run in its call: see `workflow.segment`.
    "sd.vae_decode": _vae_decode,
}


def _as(twin: workflow.Twin) -> Run:
    """How one of ComfyUI's nodes runs: as its twin, under its names."""
    run = RUNS[twin.of]

    async def renamed(context: Context, values: Values) -> Outputs:
        given = {}
        for name, value in values.items():
            choices = twin.choices.get(name)
            given[twin.inputs.get(name, name)] = (
                choices[value] if choices else value
            )
        made = await run(context, given)
        return {twin.outputs.get(name, name): out for name, out in made.items()}

    return renamed


RUNS.update({type_: _as(twin) for type_, twin in workflow.TWINS.items()})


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
