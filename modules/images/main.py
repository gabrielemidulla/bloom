"""Images: make pictures from a few words, on this machine.

A generation runs in the background: the painter, the machine's image model,
draws it while the gallery shows how far it is. Each person sees only their
own pictures. The Assistant can make one too, through the `generate_image`
tool, and shows it in the conversation.

Every picture keeps its recipe: what the person chose, so it can be made
again. Starting and reference pictures people give it are inputs, kept
once and named in recipes by id, and forgotten once nothing uses them.
"""

import asyncio
import base64
from collections.abc import AsyncIterator
import contextlib
import datetime
import hashlib
import http
import io
import logging
import os
import pathlib
import tempfile
import time
from typing import Annotated, Literal
import uuid

import bloom_sdk
import fastapi
from PIL import Image
from PIL import ImageOps
import pydantic

Aspect = Literal["square", "portrait", "landscape", "wide", "tall"]
# Sizes larger than any model's native one: the model manager scales them
# down to the model's own area and keeps the shape.
_SIZES: dict[str, str] = {
    "square": "2048x2048",
    "portrait": "1536x2048",
    "landscape": "2048x1536",
    "wide": "2048x1152",
    "tall": "1152x2048",
}
# The gallery's tiles; and the Assistant's preview, which must stay under
# the agent's 256 KB.
_THUMBNAIL_SIDE = 640
_PREVIEW_SIDE = 384
# Inputs are kept at most this large, and sent at most `_SENT_SIDE`: the
# model manager crops and shrinks them to what its model draws, about 1 MP.
_INPUT_SIDE = 2048
_SENT_SIDE = 1536
# The most pixels a picture given may have: about 120 MB decoded.
_INPUT_PIXELS = 40_000_000
_INPUT_FORMATS = ("PNG", "JPEG", "WEBP")
# The most pixels a picture drawn may have, as the model manager draws
# them: what a model on another machine sends is opened within it too.
_PICTURE_PIXELS = 16_000_000
# How long an input no picture uses is kept, for a composer still holding
# it; one a picture uses is kept as long as that picture.
_UNUSED_INPUT = datetime.timedelta(days=1)

_logger = logging.getLogger(__name__)

# Generations being drawn, to wait for or cancel them, and how far they are.
_work: dict[str, asyncio.Task[None]] = {}
_progress: dict[str, float] = {}


@contextlib.asynccontextmanager
async def _lifespan(_: fastapi.FastAPI) -> AsyncIterator[None]:
    """Resumes generations the module stopped drawing, e.g. after idling."""
    rows = await app.db.fetchall(
        "SELECT id FROM generations WHERE status = 'generating'"
    )
    for row in rows:
        _start(row["id"])
    await _forget_unused_inputs()
    yield
    for task in _work.values():
        task.cancel()


app = bloom_sdk.Module(title="Images", lifespan=_lifespan)


class GenerationError(pydantic.BaseModel):
    """Why a picture could not be made.

    Attributes:
        code: A stable code, e.g. `model_not_downloaded`.
        detail: What happened, for people.
    """

    code: str
    detail: str


InputId = Annotated[str, pydantic.StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Prompt = Annotated[
    str,
    pydantic.StringConstraints(
        strip_whitespace=True, min_length=1, max_length=2_000
    ),
]
Seed = Annotated[int, pydantic.Field(ge=0, lt=2**31)]


class Settings(pydantic.BaseModel):
    """What to draw, and how; what is left unset is the model's default.

    These mirror the model manager's image request (`ImagesIn`) and the
    catalog's `image` features: change them together.

    Settings other than the prompt, shape and seed work only where the
    painter's model declares them (see `GET /painter`); a generation that
    sets another fails with `feature_unsupported`.

    Attributes:
        prompt: What to draw.
        aspect: Its shape.
        seed: The seed, to make a picture again; random when unset.
        negative_prompt: What to keep out; needs a CFG scale above 1.
        steps: Sampling steps.
        cfg_scale: Classifier-free guidance (CFG scale).
        guidance: Guidance, for distilled models that take it.
        sampler: Sampling method, one of the model's.
        scheduler: Sigma scheduler, one of the model's.
        init_image: The starting picture, cropped to the shape.
        strength: How far to move from `init_image`, above 0 up to 1.
        ref_images: Reference pictures, such as a face or a style; at
            most 4.
    """

    prompt: Prompt
    aspect: Aspect = "square"
    seed: Seed | None = None
    negative_prompt: (
        Annotated[str, pydantic.StringConstraints(max_length=2_000)] | None
    ) = None
    steps: Annotated[int, pydantic.Field(ge=1, le=100)] | None = None
    cfg_scale: Annotated[float, pydantic.Field(ge=1, le=30)] | None = None
    guidance: Annotated[float, pydantic.Field(ge=0, le=30)] | None = None
    sampler: (
        Annotated[str, pydantic.StringConstraints(max_length=40)] | None
    ) = None
    scheduler: (
        Annotated[str, pydantic.StringConstraints(max_length=40)] | None
    ) = None
    init_image: InputId | None = None
    strength: Annotated[float, pydantic.Field(gt=0, le=1)] | None = None
    ref_images: Annotated[list[InputId], pydantic.Field(max_length=4)] = []


class Recipe(Settings):
    """What a person chose to make a picture: its settings, to use again.

    Only what they chose: a setting left to the model is null, and is that
    model's default when the recipe is used again, on whatever model draws
    it then. The seed is the one drawn, once the picture is ready, so the
    same model makes the same picture. `version` says how to read it, and
    changes only when a field changes meaning.

    Attributes:
        version: The format, 1.
        model: The catalog id of the model that made it, once ready.
        variant: The catalog id of its variant, once ready.
    """

    version: Literal[1] = 1
    model: str | None = None
    variant: str | None = None


class Made(pydantic.BaseModel):
    """What the model drew a picture with, its defaults filled in.

    Attributes:
        cfg_scale: Classifier-free guidance (CFG scale).
        guidance: Guidance, for a distilled model that takes it.
        strength: How far it moved from the starting picture.
        sampler: Sampling method; null for the engine's own.
        scheduler: Sigma scheduler; null for the engine's own.
    """

    cfg_scale: float
    guidance: float | None = None
    strength: float | None = None
    sampler: str | None = None
    scheduler: str | None = None


class Generation(pydantic.BaseModel):
    """A picture of the signed-in user, made or being made.

    Attributes:
        id: Its id.
        status: `generating`, then `ready`; or `failed`, with `error`.
        progress: How far it is, from 0 to 1.
        prompt: What it shows.
        aspect: Its shape.
        seed: The seed that makes it again; until it is ready, the one
            asked for, if any.
        width: Width in pixels, once ready.
        height: Height in pixels, once ready.
        steps: Sampling steps, once ready.
        model: The catalog id of the model that made it, once ready.
        duration_ms: How long it took, once ready.
        error: Why it failed, when it did.
        recipe: What the person chose, to make it again.
        made: What the model drew it with, once ready; null for pictures
            made before Images kept it.
        created_at: When it was asked for.
    """

    id: str
    status: Literal["generating", "ready", "failed"]
    progress: float
    prompt: str
    aspect: Aspect
    seed: int | None
    width: int
    height: int
    steps: int
    model: str
    duration_ms: int
    error: GenerationError | None
    recipe: Recipe
    made: Made | None
    created_at: datetime.datetime


class GenerationIn(Settings):
    """What to draw: a recipe's settings, or only a prompt."""

    model_config = pydantic.ConfigDict(extra="forbid")


class Input(pydantic.BaseModel):
    """A starting or reference picture someone gave.

    Attributes:
        id: Its id, the SHA-256 of the PNG it is kept as.
        width: Width in pixels.
        height: Height in pixels.
    """

    id: str
    width: int
    height: int


class InputIn(pydantic.BaseModel):
    """A picture to keep as an input.

    Attributes:
        data: A PNG, JPEG or WebP, in base64 or as a `data:` URL.
    """

    data: Annotated[str, pydantic.StringConstraints(max_length=16_000_000)]


class Painter(pydantic.BaseModel):
    """What the painter's model can do: the settings worth showing.

    A setting without a range or a list is fixed for this model. This
    mirrors the catalog's `image` features: change them together.

    Attributes:
        model: Its catalog id; none for a Bloom worker's model.
        model_name: Its name.
        variant: The catalog id of its variant, or `<provider>:<variant>`
            for a Bloom worker's.
        size: The side of its native square, in pixels.
        steps: Its default steps; `max_steps` the most.
        cfg_scale: Its default CFG scale; `max_cfg_scale` the most.
        guidance: Its default guidance, if it is a distilled model that
            takes one; `max_guidance` the most.
        negative_prompt: Whether a negative prompt does something.
        samplers: Sampling methods to choose from; `sampler` the default.
        schedulers: Sigma schedulers to choose from; `scheduler` the
            default.
        init_image: Whether it starts from a picture; `strength` how far
            it moves from it by default.
        ref_images: How many reference pictures it takes; 0 for none.
    """

    model: str | None
    model_name: str | None
    variant: str
    size: int
    steps: int
    max_steps: int | None = None
    cfg_scale: float = 1.0
    max_cfg_scale: float | None = None
    guidance: float | None = None
    max_guidance: float | None = None
    negative_prompt: bool = False
    samplers: list[str] = []
    sampler: str | None = None
    schedulers: list[str] = []
    scheduler: str | None = None
    init_image: bool = False
    strength: float | None = None
    ref_images: int = 0


_COLUMNS = (
    "id, status, prompt, aspect, seed, width, height, steps, model, "
    "duration_ms, error_code, error_detail, recipe, made, created_at"
)


def _generation(row: dict[str, object]) -> Generation:
    error = None
    if row["error_code"]:
        error = GenerationError(
            code=str(row["error_code"]), detail=str(row["error_detail"])
        )
    progress = 1.0 if row["status"] == "ready" else _progress.get(row["id"], 0)
    return Generation.model_validate(
        {
            **row,
            "error": error,
            "progress": progress,
            "recipe": Recipe.model_validate_json(row["recipe"]),
            "made": row["made"] and Made.model_validate_json(row["made"]),
        }
    )


def _pictures() -> pathlib.Path:
    return app.data_dir / "pictures"


def _inputs() -> pathlib.Path:
    return app.data_dir / "inputs"


async def _owned(generation_id: str, user: bloom_sdk.User) -> Generation:
    """The generation in the path, if it is the user's."""
    row = await app.db.fetchone(
        f"SELECT {_COLUMNS} FROM generations WHERE id = ? AND user_id = ?",
        (generation_id, user.id),
    )
    if row is None:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.NOT_FOUND,
            "generation_not_found",
            "This picture does not exist. It may have been deleted.",
        )
    return _generation(row)


Owned = Annotated[Generation, fastapi.Depends(_owned)]


def _ready(generation: Generation) -> Generation:
    if generation.status != "ready":
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.CONFLICT,
            "generation_not_ready",
            "This picture is not ready yet. Wait until it is done.",
        )
    return generation


@app.get("/generations")
async def list_generations(user: bloom_sdk.User) -> list[Generation]:
    """Lists the user's pictures, the newest first."""
    rows = await app.db.fetchall(
        f"SELECT {_COLUMNS} FROM generations WHERE user_id = ? "
        "ORDER BY created_at DESC",
        (user.id,),
    )
    return [_generation(row) for row in rows]


@app.post("/generations", status_code=http.HTTPStatus.ACCEPTED)
async def create_generation(
    body: GenerationIn, user: bloom_sdk.User
) -> Generation:
    """Starts drawing a picture.

    It is returned at once, `generating`; poll it for its `progress` until
    it is `ready` or `failed`.
    """
    for input_id in {body.init_image, *body.ref_images} - {None}:
        if not await app.db.fetchone(
            "SELECT 1 FROM inputs WHERE user_id = ? AND id = ?",
            (user.id, input_id),
        ):
            raise bloom_sdk.ProblemError(
                http.HTTPStatus.NOT_FOUND,
                "input_not_found",
                "A picture this asks for is not one of yours. Add it again.",
            )
    generation_id = uuid.uuid4().hex
    now = datetime.datetime.now(datetime.UTC).isoformat()
    recipe = Recipe.model_validate(body.model_dump())
    row = await app.db.fetchone(
        "INSERT INTO generations (id, user_id, status, prompt, aspect, seed, "
        "recipe, created_at) VALUES (?, ?, 'generating', ?, ?, ?, ?, ?) "
        f"RETURNING {_COLUMNS}",
        (
            generation_id,
            user.id,
            body.prompt,
            body.aspect,
            body.seed,
            recipe.model_dump_json(),
            now,
        ),
    )
    created = _generation(row)
    _start(generation_id)
    return created


@app.get("/generations/{generation_id}")
async def get_generation(generation: Owned) -> Generation:
    """Returns a picture's details."""
    return generation


@app.get(
    "/generations/{generation_id}/image",
    response_class=fastapi.responses.FileResponse,
    responses={http.HTTPStatus.OK: {"content": {"image/png": {}}}},
)
async def get_generation_image(
    generation: Owned,
) -> fastapi.responses.FileResponse:
    """Returns the picture, a PNG, to show or download."""
    _ready(generation)
    return fastapi.responses.FileResponse(
        _pictures() / f"{generation.id}.png",
        media_type="image/png",
        filename=f"{_slug(generation.prompt)}-{generation.seed}.png",
        content_disposition_type="inline",
    )


@app.get(
    "/generations/{generation_id}/thumbnail",
    response_class=fastapi.responses.FileResponse,
    responses={http.HTTPStatus.OK: {"content": {"image/webp": {}}}},
)
async def get_generation_thumbnail(
    generation: Owned,
) -> fastapi.responses.FileResponse:
    """Returns a smaller WebP of the picture, for galleries."""
    _ready(generation)
    return fastapi.responses.FileResponse(
        _pictures() / f"{generation.id}.webp", media_type="image/webp"
    )


@app.delete(
    "/generations/{generation_id}", status_code=http.HTTPStatus.NO_CONTENT
)
async def delete_generation(generation: Owned, user: bloom_sdk.User) -> None:
    """Deletes a picture, stopping it if it is still being drawn.

    The pictures it was given go too, unless another picture of the
    user's uses them.
    """
    task = _work.get(generation.id)
    if task is not None:
        task.cancel()
        await asyncio.wait({task})
    await app.db.execute(
        "DELETE FROM generations WHERE id = ?", (generation.id,)
    )
    for suffix in (".png", ".webp"):
        path = _pictures() / f"{generation.id}{suffix}"
        await asyncio.to_thread(path.unlink, missing_ok=True)
    recipe = generation.recipe
    for input_id in {recipe.init_image, *recipe.ref_images} - {None}:
        await _forget_input(user.id, input_id)


@app.get("/painter")
async def get_painter() -> Painter | None:
    """Says what the painter's model can do; null when none serves it."""
    found = await app.models.image("painter")
    return None if found is None else Painter.model_validate(found)


@app.post("/inputs", status_code=http.HTTPStatus.CREATED)
async def create_input(body: InputIn, user: bloom_sdk.User) -> Input:
    """Keeps a starting or reference picture, as PNG.

    The same picture given twice is kept once, with the same id. It is
    kept while a picture of the user's uses it, and a day if none does.
    """
    await _forget_unused_inputs()
    kept = await asyncio.to_thread(_keep_input, body.data)
    await app.db.execute(
        "INSERT INTO inputs (id, user_id, width, height, created_at) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (
            kept.id,
            user.id,
            kept.width,
            kept.height,
            datetime.datetime.now(datetime.UTC).isoformat(),
        ),
    )
    return kept


@app.get(
    "/inputs/{input_id}",
    response_class=fastapi.responses.FileResponse,
    responses={http.HTTPStatus.OK: {"content": {"image/png": {}}}},
)
async def get_input(
    input_id: InputId, user: bloom_sdk.User
) -> fastapi.responses.FileResponse:
    """Returns an input of the user's, as PNG."""
    if not await app.db.fetchone(
        "SELECT 1 FROM inputs WHERE user_id = ? AND id = ?",
        (user.id, input_id),
    ):
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.NOT_FOUND,
            "input_not_found",
            "This picture is not one of yours, or no longer kept.",
        )
    return fastapi.responses.FileResponse(
        _inputs() / f"{input_id}.png", media_type="image/png"
    )


@app.tool(risk="write")
async def generate_image(
    user: bloom_sdk.User, prompt: str, aspect: Aspect = "square"
) -> dict[str, object]:
    """Makes a picture from a description and adds it to the user's Images.

    Describe the subject, setting, style and light in one or two plain
    sentences, in English. The picture is shown to the user; do not
    describe it back to them.

    Args:
        user: Who it is for.
        prompt: What to draw.
        aspect: Its shape: square, portrait (3:4), landscape (4:3), wide
            (16:9) or tall (9:16).
    """
    created = await create_generation(
        GenerationIn(prompt=prompt, aspect=aspect), user
    )
    task = _work.get(created.id)
    if task is not None:
        await asyncio.shield(task)
    generation = await _owned(created.id, user)
    if generation.error is not None:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.SERVICE_UNAVAILABLE,
            generation.error.code,
            generation.error.detail,
        )
    preview = await asyncio.to_thread(_preview, generation.id)
    return {
        "id": generation.id,
        "prompt": generation.prompt,
        "seed": generation.seed,
        "size": f"{generation.width}x{generation.height}",
        "model": generation.model,
        "preview": {
            "image": preview,
            "href": f"/m/{app.module_id}/g/{generation.id}",
        },
    }


def _start(generation_id: str) -> None:
    """Draws a picture in the background, until it is ready or failed."""
    task = asyncio.create_task(_draw(generation_id))
    _work[generation_id] = task

    def forget(_: object) -> None:
        _work.pop(generation_id, None)
        _progress.pop(generation_id, None)

    task.add_done_callback(forget)


async def _draw(generation_id: str) -> None:
    row = await app.db.fetchone(
        "SELECT recipe FROM generations WHERE id = ?", (generation_id,)
    )
    if row is None:
        return
    recipe = Recipe.model_validate_json(row["recipe"])
    started = time.monotonic()

    def heard(fraction: float) -> None:
        _progress[generation_id] = fraction

    try:
        async with app.busy():
            pictures = await asyncio.to_thread(_given, recipe)
            image = await app.models.generate_image(
                "painter",
                recipe.prompt,
                size=_SIZES[recipe.aspect],
                seed=recipe.seed,
                steps=recipe.steps,
                cfg_scale=recipe.cfg_scale,
                guidance=recipe.guidance,
                negative_prompt=recipe.negative_prompt,
                sampler=recipe.sampler,
                scheduler=recipe.scheduler,
                strength=recipe.strength,
                on_progress=heard,
                **pictures,
            )
        saving = asyncio.ensure_future(
            asyncio.to_thread(_save, generation_id, image.data)
        )
        try:
            await asyncio.shield(saving)
        except asyncio.CancelledError:
            # A thread cannot be stopped: whoever cancelled, to delete the
            # picture, waits until its files are complete.
            await saving
            raise
    except bloom_sdk.BloomError as e:
        code, detail = e.code or "model_error", str(e)
    except Exception:
        # Anything else would leave it generating, and drawn again at
        # every start.
        _logger.exception("Generation %s failed.", generation_id)
        code = "generation_failed"
        detail = "The picture could not be made. Try again."
    else:
        chosen = recipe.model_copy(
            update={
                "model": image.model,
                "variant": image.variant,
                "seed": image.seed,
            }
        )
        made = Made(
            cfg_scale=image.cfg_scale,
            guidance=image.guidance,
            strength=image.strength,
            sampler=image.sampler,
            scheduler=image.scheduler,
        )
        await app.db.execute(
            "UPDATE generations SET status = 'ready', seed = ?, width = ?, "
            "height = ?, steps = ?, model = ?, duration_ms = ?, recipe = ?, "
            "made = ? WHERE id = ?",
            (
                image.seed,
                image.width,
                image.height,
                image.steps,
                image.model,
                int((time.monotonic() - started) * 1000),
                chosen.model_dump_json(),
                made.model_dump_json(),
                generation_id,
            ),
        )
        return
    await app.db.execute(
        "UPDATE generations SET status = 'failed', error_code = ?, "
        "error_detail = ? WHERE id = ?",
        (code, detail, generation_id),
    )


def _given(recipe: Recipe) -> dict[str, object]:
    """The inputs a recipe names, as PNGs to send.

    The model manager crops a starting picture to the size it draws,
    and shrinks reference pictures; they go at most `_SENT_SIDE`.
    """
    pictures: dict[str, object] = {}
    if recipe.init_image is not None:
        pictures["init_image"] = _sent(recipe.init_image)
    if recipe.ref_images:
        pictures["ref_images"] = [_sent(ref) for ref in recipe.ref_images]
    return pictures


def _sent(input_id: str) -> bytes:
    with Image.open(_inputs() / f"{input_id}.png") as kept:
        if max(kept.size) <= _SENT_SIDE:
            return (_inputs() / f"{input_id}.png").read_bytes()
        kept.thumbnail((_SENT_SIDE, _SENT_SIDE))
        out = io.BytesIO()
        kept.save(out, format="PNG")
    return out.getvalue()


def _keep_input(data: str) -> Input:
    """Decodes a picture and keeps it as PNG, under its SHA-256.

    Kept in step with the Lab's `media.decode_upload`: it guards the same
    door.

    It is decoded only if it has at most `_INPUT_PIXELS`, and a large JPEG
    already reduced, so a small file cannot claim gigabytes.
    """
    try:
        raw = base64.b64decode(data.partition(",")[2] or data, validate=True)
        with Image.open(io.BytesIO(raw), formats=_INPUT_FORMATS) as picture:
            if picture.width * picture.height > _INPUT_PIXELS:
                raise _too_large()
            picture.draft("RGB", (_INPUT_SIDE, _INPUT_SIDE))
            # A phone's photo is stored sideways, with a note to turn it.
            upright = ImageOps.exif_transpose(picture).convert("RGB")
    except (Image.DecompressionBombError, MemoryError) as e:
        raise _too_large() from e
    except (ValueError, OSError) as e:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.BAD_REQUEST,
            "invalid_image",
            "This is not a picture Images can read. Use a PNG, JPEG or WebP.",
        ) from e
    upright.thumbnail((_INPUT_SIDE, _INPUT_SIDE))
    out = io.BytesIO()
    upright.save(out, format="PNG")
    png = out.getvalue()
    input_id = hashlib.sha256(png).hexdigest()
    path = _inputs() / f"{input_id}.png"
    if not path.exists():
        # Whole or not at all: a picture being drawn may be reading it.
        _inputs().mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=_inputs(), suffix=".part", delete=False
        ) as part:
            part.write(png)
        os.replace(part.name, path)
    return Input(id=input_id, width=upright.width, height=upright.height)


def _not_a_picture() -> bloom_sdk.BloomError:
    return bloom_sdk.BloomError(
        "The picture that came back is not a PNG of at most "
        f"{_PICTURE_PIXELS // 1_000_000} megapixels, so it was not kept.",
        code="model_error",
    )


def _too_large() -> bloom_sdk.ProblemError:
    return bloom_sdk.ProblemError(
        http.HTTPStatus.BAD_REQUEST,
        "invalid_image",
        f"This picture is larger than {_INPUT_PIXELS // 1_000_000} "
        "megapixels. Use a smaller one.",
    )


async def _forget_input(user_id: str, input_id: str) -> None:
    """Forgets a user's input no picture of theirs uses any more.

    Its file goes once no one keeps it: the same picture given by two
    people is kept once.
    """
    if await app.db.fetchone(
        "SELECT 1 FROM generations WHERE user_id = ? AND recipe LIKE ?",
        (user_id, f"%{input_id}%"),
    ):
        return
    await app.db.execute(
        "DELETE FROM inputs WHERE user_id = ? AND id = ?", (user_id, input_id)
    )
    if not await app.db.fetchone(
        "SELECT 1 FROM inputs WHERE id = ?", (input_id,)
    ):
        path = _inputs() / f"{input_id}.png"
        await asyncio.to_thread(path.unlink, missing_ok=True)


async def _forget_unused_inputs() -> None:
    """Forgets inputs given over a day ago that no picture uses."""
    since = datetime.datetime.now(datetime.UTC) - _UNUSED_INPUT
    rows = await app.db.fetchall(
        "SELECT user_id, id FROM inputs WHERE created_at < ?",
        (since.isoformat(),),
    )
    for row in rows:
        await _forget_input(row["user_id"], row["id"])


def _save(generation_id: str, png: bytes) -> None:
    """Keeps the picture and a WebP thumbnail of it.

    Raises:
        bloom_sdk.BloomError: It is not a PNG of at most `_PICTURE_PIXELS`,
            which a model on another machine could send.
    """
    try:
        picture = Image.open(io.BytesIO(png), formats=("PNG",))
    except (ValueError, OSError, Image.DecompressionBombError) as e:
        raise _not_a_picture() from e
    with picture:
        if picture.width * picture.height > _PICTURE_PIXELS:
            raise _not_a_picture()
        _pictures().mkdir(parents=True, exist_ok=True)
        (_pictures() / f"{generation_id}.png").write_bytes(png)
        picture.thumbnail((_THUMBNAIL_SIDE, _THUMBNAIL_SIDE))
        picture.save(_pictures() / f"{generation_id}.webp", quality=85)


def _preview(generation_id: str) -> str:
    """Returns a small WebP of the picture, as a data URL."""
    with Image.open(_pictures() / f"{generation_id}.webp") as picture:
        picture.thumbnail((_PREVIEW_SIDE, _PREVIEW_SIDE))
        out = io.BytesIO()
        picture.save(out, format="WEBP", quality=80)
    return "data:image/webp;base64," + base64.b64encode(out.getvalue()).decode()


def _slug(prompt: str) -> str:
    words = "".join(c if c.isalnum() else " " for c in prompt.lower()).split()
    return "-".join(words[:6]) or "picture"
