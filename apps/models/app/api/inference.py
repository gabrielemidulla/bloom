"""OpenAI-compatible inference; the `model` field names a role.

A request loads its role's instance on demand, holds it busy while the
engine answers, and passes the engine's answer through unchanged, including
server-sent event streams. A role whose model is not downloaded yields a
`model_not_downloaded` problem; nothing is downloaded implicitly. A role
bound to a provider's model is answered by the provider (see `providers`),
one bound to a worker's image model by that worker, which draws it as this
Bloom would have (`X-Bloom-Variant`).

A streamed chat completion that asks for it (`stream_options`
`include_loading`) and waits for its model to load longer than
`_SAY_LOADING_AFTER` starts its stream then, with a chunk without choices
whose `loading` names the model and gives the instance's notes, so that
the person waiting is told. Anything that goes wrong after that ends the
stream with an `error` event, as a provider's failure midway does. Without
it, the stream and its status are what any OpenAI client expects: a load
that fails is a problem document, before the stream begins.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import dataclasses
import datetime
import json
import math
import re
import secrets
import time
from typing import Annotated, Any

import fastapi
from fastapi import responses
import httpx
from PIL import ImageOps
import pydantic
from starlette import background

from app import catalog
from app import graph
from app import ledger
from app import lora
from app import pictures
from app import plan
from app import problems
from app import providers
from app import runtime
from app import schemas
from app import state
from app.api import deps
from app.engines import sdcpp

router = fastapi.APIRouter(prefix="/v1", tags=["inference"])
# A load shorter than this needs no word; most take seconds.
_SAY_LOADING_AFTER = 1.0
_LOADING_POLL = 0.25
# What a caller who may not see the models is told of why one loads again.
_RELOADED_UNNAMED = plan.reloaded("something else")
# How sd-server says a segment of weights did not fit in its `--max-vram`:
# a want of memory, not a fault of the prompt.
_OVER_BUDGET = re.compile(r"MB device / [\d.]+ MB budget")

_ERRORS = problems.responses(400, 404, 409, 429, 502, 503)
_LocalOnly = Annotated[
    str,
    fastapi.Header(
        alias="X-Bloom-Local-Only",
        description="Roles whose data stays on this machine, separated by "
        "commas; core names the request's role when it is a `local_only` "
        "module slot.",
    ),
]
_JSON_OR_STREAM = {
    200: {
        "description": "The engine's JSON answer, or server-sent chunks when "
        "`stream` is true.",
        "content": {
            "application/json": {"schema": {"type": "object"}},
            "text/event-stream": {"schema": {"type": "string"}},
        },
    },
    **_ERRORS,
}


@router.get("/models")
def list_models(rt: deps.Runtime) -> schemas.ModelList:
    """Lists the bound roles, which are the usable `model` values."""
    return schemas.ModelList(
        data=[
            schemas.ModelEntry(id=role, capability=binding.capability)
            for role, binding in rt.state.bindings().items()
        ]
    )


@router.post(
    "/chat/completions",
    response_class=responses.Response,
    responses=_JSON_OR_STREAM,
)
async def create_chat_completion(
    body: schemas.ChatIn,
    rt: deps.Runtime,
    local_only: _LocalOnly = "",
    unnamed: Annotated[
        bool,
        fastapi.Header(
            alias="X-Bloom-Unnamed",
            description="Leave other models' names out of the `loading` "
            "chunk: core sets it for callers who may not see the models.",
        ),
    ] = False,
) -> responses.Response:
    """Creates a chat completion with the role's model.

    A stream with `stream_options` `{"include_loading": true}` (Bloom's
    own option, never passed on) that waits more than a second for its
    model to load starts at once with a chunk whose `choices` are empty
    and whose `loading` holds the model's `name` and `notes`, why it loads
    again among them. A failure after that chunk ends the stream with an
    `error` event (`code`, `message`, and `retry_after` in seconds where
    trying again later may work) and no `[DONE]`.

    A request with `tools` is refused with `tools_unsupported` if the
    role's model lacks the `tools` feature, rather than letting a model
    that cannot call tools make something up. A provider's model gets only
    the fields its kind allows, and a stream ends with the usage the
    provider reports; one that fails midway ends with an `error` event and
    no `[DONE]`. A role named in `X-Bloom-Local-Only` is never answered by
    a provider (`slot_local_only`). A catalog model's `sampling` fills
    in what the request does not set: its non-thinking set when `thinking`
    is false, else its thinking set.
    """
    say_loading = _include_loading(body)
    tools = bool((body.model_extra or {}).get("tools"))
    binding = rt.binding(body.model, catalog.Capability.CHAT)
    if binding.remote:
        _keep_local(body.model, local_only)
        return await _remote(rt, binding, body, tools)
    if tools:
        _ensure_tools(rt, body.model, binding)
    payload = body.model_dump(exclude={"thinking"})
    found = rt.catalog.variant(binding.variant)
    sampling = found[0].sampling if found else None
    if sampling is not None:
        chosen = sampling.thinking
        if body.thinking is False:
            chosen = sampling.non_thinking
        for name, value in chosen.model_dump(exclude_none=True).items():
            payload.setdefault(name, value)
    return await _forward(
        rt,
        body.model,
        catalog.Capability.CHAT,
        "/chat/completions",
        payload,
        thinking=body.thinking,
        say_loading=say_loading,
        unnamed=unnamed,
    )


def _keep_local(role: str, local_only: str) -> None:
    """Refuses to send a `local_only` role's request off this machine."""
    if role in {r.strip() for r in local_only.split(",")}:
        raise problems.ProblemError(
            409,
            "slot_local_only",
            "Kept on this machine",
            f"{role!r} is bound to a model on another machine, but what it "
            "is sent stays on this machine. Bind a downloaded model to it.",
        )


def _include_loading(body: schemas.ChatIn) -> bool:
    """Takes Bloom's `include_loading` out of `stream_options`.

    Returns:
        Whether a streamed answer should say that its model loads.
    """
    extra = body.model_extra or {}
    options = extra.get("stream_options")
    if not isinstance(options, dict) or "include_loading" not in options:
        return False
    wanted = bool(options.pop("include_loading"))
    if not options:
        del extra["stream_options"]
    return wanted and body.stream


@router.post(
    "/embeddings",
    response_class=responses.Response,
    responses={
        200: {"content": {"application/json": {"schema": {"type": "object"}}}},
        **_ERRORS,
    },
)
async def create_embeddings(
    body: schemas.EmbeddingsIn, rt: deps.Runtime
) -> responses.Response:
    """Embeds text with the role's model."""
    return await _forward(
        rt,
        body.model,
        catalog.Capability.EMBED,
        "/embeddings",
        body.model_dump(),
    )


@router.post(
    "/audio/transcriptions",
    response_class=responses.Response,
    responses={
        200: {
            "content": {
                "application/json": {"schema": {"type": "object"}},
                "text/plain": {"schema": {"type": "string"}},
            }
        },
        **_ERRORS,
    },
)
async def create_transcription(
    rt: deps.Runtime,
    file: Annotated[fastapi.UploadFile, fastapi.File()],
    model: Annotated[str, fastapi.Form()],
    language: Annotated[str | None, fastapi.Form()] = None,
    prompt: Annotated[str | None, fastapi.Form()] = None,
    response_format: Annotated[str, fastapi.Form()] = "json",
    temperature: Annotated[float, fastapi.Form()] = 0.0,
) -> responses.Response:
    """Transcribes audio with the role's model."""
    form = {
        "model": model,
        "response_format": response_format,
        "temperature": str(temperature),
    }
    if language:
        form["language"] = language
    if prompt:
        form["prompt"] = prompt
    upload = (file.filename or "audio", await file.read(), file.content_type)
    return await _forward(
        rt,
        model,
        catalog.Capability.STT,
        "/audio/transcriptions",
        form=form,
        files={"file": upload},
    )


@router.post(
    "/audio/speech",
    response_class=responses.Response,
    responses={
        200: {
            "content": {
                "audio/wav": {"schema": {"type": "string", "format": "binary"}},
                "audio/pcm": {"schema": {"type": "string", "format": "binary"}},
            }
        },
        **_ERRORS,
    },
)
async def create_speech(
    body: schemas.SpeechIn, rt: deps.Runtime
) -> responses.Response:
    """Speaks text with the role's model."""
    return await _forward(
        rt,
        body.model,
        catalog.Capability.TTS,
        "/audio/speech",
        body.model_dump(),
    )


_PICTURES = {
    200: {
        "model": schemas.ImagesOut,
        "description": "The pictures, or server-sent events when `stream` "
        "is true.",
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    },
    **_ERRORS,
}


# Core sets it for callers who may not see the models.
_Unnamed = Annotated[
    bool,
    fastapi.Header(
        alias="X-Bloom-Unnamed",
        description='Say "other models" for the models a `shared` note '
        "names: core sets it for callers who may not see the models.",
    ),
]
_Variant = Annotated[
    str,
    fastapi.Header(
        alias="X-Bloom-Variant",
        description="An image variant of this machine's catalog, downloaded, "
        "to draw with in place of the role's model: how another Bloom draws "
        "through this one as its worker. Core never passes it on, so "
        "people and modules draw with their roles' models.",
    ),
]


@router.post(
    "/images/generations",
    response_class=responses.Response,
    responses=_PICTURES,
)
async def create_image(
    body: schemas.ImagesIn,
    rt: deps.Runtime,
    unnamed: _Unnamed = False,
    local_only: _LocalOnly = "",
    variant: _Variant = "",
) -> responses.Response:
    """Draws pictures with the role's model.

    The role's instance stays busy until the last picture is done. A
    streamed request that goes away cancels its job. A model granted less
    memory than it wants decodes in tiles, as does one whose catalog entry
    has no measured one-piece decode; `notes` say what was given up.

    A setting the bound model does not declare in its catalog `image` is
    refused (`feature_unsupported`), as is one outside its declared range
    (`parameter_out_of_range`) and a negative prompt at a CFG scale of 1,
    where it does nothing (`negative_prompt_unused`), before anything
    loads: a request is never drawn with a setting silently dropped.

    Pictures sent with it are decoded here, at most 16 MP each, or refused
    (`invalid_image`); `sd-server` gets PNGs made here, a picture to start
    from and its mask cropped to the size drawn. A request with reference
    pictures decodes in tiles, and may need more memory for the first
    (`memory.ref_first_mb`) and for each past it (`memory.ref_mb`): an
    instance loaded in less restarts for it,
    planned as a first load (idle models may be unloaded for it); where
    it could never fit, the request is refused (`insufficient_memory`)
    saying how many reference pictures would fit.

    A role bound to a worker's model is drawn by that worker: the request,
    checked here, goes to it as it came, and its answer, events and
    refusals come back as it gave them, its variant named as here
    (`<provider>:<variant>`). A role named in `X-Bloom-Local-Only` is
    never sent to one (`slot_local_only`).
    """
    binding = _image_binding(rt, body.model, variant, local_only)
    if binding.remote:
        return await _to_worker(
            rt, binding, body, "/images/generations", unnamed=unnamed
        )
    return await _draw(rt, body, _painter(rt, binding), unnamed=unnamed)


@router.post(
    "/images/graph",
    response_class=responses.Response,
    responses=_PICTURES,
)
async def create_image_from_graph(
    body: graph.ImageGraphIn,
    rt: deps.Runtime,
    unnamed: _Unnamed = False,
    local_only: _LocalOnly = "",
    variant: _Variant = "",
) -> responses.Response:
    """Draws the picture a graph of ComfyUI's classic nodes makes.

    The graph is Load Checkpoint (the role's model), Load LoRA and Load
    LoRA (model only), CLIP Text Encode, Empty Latent Image or VAE
    Encode, KSampler and one VAE Decode, wired by their handles. It is
    folded into the one request it amounts to, then drawn and answered as
    `images/generations` draws and answers it, with the same checks. A
    KSampler's `denoise` is ComfyUI's: it runs its steps of a schedule of
    `steps / denoise`.

    Every refusal of the graph names its `node`: `invalid_graph` (a
    broken or mistyped link, no prompt, not exactly one VAE Decode),
    `not_expressible` (what one request cannot say, such as a KSampler
    fed by another, or a LoRA that changes the text encoder at a CLIP
    strength other than its model strength), `lora_not_found`, or a
    problem of the request it folds into.

    A role bound to a worker's model has the worker fold and draw the
    graph, as `images/generations` has it draw a request.
    """
    binding = _image_binding(rt, body.model, variant, local_only)
    if binding.remote:
        return await _to_worker(
            rt, binding, body, "/images/graph", unnamed=unnamed
        )
    painter = _painter(rt, binding)
    picture = graph.lower(body)
    request = graph.fold(
        picture,
        painter.model.image,
        name=painter.model.name,
        role=body.model,
        stream=body.stream,
        covers={
            entry.id: entry.covers for entry in rt.library.entries.values()
        },
    )
    try:
        return await _draw(rt, request, painter, unnamed=unnamed)
    except problems.ProblemError as error:
        # A check of the request it folds into, on the node it came from.
        if error.problem.node is None and error.field is not None:
            error.problem.node = graph.places(picture).get(error.field)
        raise


@dataclasses.dataclass(frozen=True)
class _Painter:
    """What an image role loads, and its model and variant in the catalog."""

    spec: ledger.LoadSpec
    model: catalog.Model
    variant: catalog.Variant


def _image_binding(
    rt: runtime.Runtime, role: str, variant: str, local_only: str
) -> state.Binding:
    """What a picture is drawn with: the role's model, or the one named.

    Another Bloom names the variant it draws with here (`X-Bloom-Variant`):
    one of this catalog's image variants, never a provider's model, so a
    picture is never sent on again.
    """
    if not variant:
        binding = rt.binding(role, catalog.Capability.IMAGE)
        if binding.remote:
            _keep_local(role, local_only)
        return binding
    found = rt.catalog.variant(variant)
    if found is None or found[0].capability != catalog.Capability.IMAGE:
        raise problems.ProblemError(
            404,
            "variant_not_found",
            "Unknown model",
            f"This worker has no image model {variant!r} in its catalog. "
            "Test it in Models › Providers, and bind the role to a model it "
            "offers.",
        )
    return state.Binding(
        role=role,
        capability=catalog.Capability.IMAGE,
        model=found[0].id,
        variant=variant,
        updated_at=datetime.datetime.now(datetime.UTC),
    )


def _painter(rt: runtime.Runtime, binding: state.Binding) -> _Painter:
    spec = rt.spec(binding)
    model, variant = rt.catalog.variant(spec.key) or (None, None)
    assert model is not None and variant is not None and model.image is not None
    return _Painter(spec, model, variant)


async def _draw(
    rt: runtime.Runtime,
    body: schemas.ImagesIn,
    painter: _Painter,
    *,
    unnamed: bool,
) -> responses.Response:
    """Draws the pictures a request asks of a model, and answers them.

    Both routes draw here, so a graph and the request it folds into are
    priced, loaded and noted alike: memory for each reference picture, the
    fewer-references refusal and other models left unnamed included.
    """
    model, variant = painter.model, painter.variant
    body, ignored = strip_lora_tags(body)
    inputs = image_inputs(body, model.name, model.image)
    loras, names, file_mb, beside_mb = _loras(rt, body, painter)
    stack = contextlib.AsyncExitStack()
    # Held before anything awaits: not deleted while the pictures are
    # fitted, the request waits for its model, or it draws.
    stack.enter_context(rt.library.hold([asked.id for asked in body.loras]))
    try:
        inputs = dataclasses.replace(inputs, loras=loras)
        references = len(inputs.ref_images)
        without_loras = [
            sdcpp.for_references(painter.spec, variant.memory, count)
            for count in range(references, -1, -1)
        ]
        spec, *fewer = [
            sdcpp.for_loras(plain, file_mb, beside_mb)
            for plain in without_loras
        ]
        width, height = sdcpp.fit_size(body.size, model.image.size)
        drawn = (width, height)
        if body.hires is not None:
            (width, height), drawn = sdcpp.fit_hires(
                body.size, body.hires.size, model.image.size
            )
        inputs = await asyncio.to_thread(fit_pictures, inputs, width, height)
        before = rt.scheduler.get(spec.key)
        ready = before is not None and before.state is ledger.State.READY
        instance = await stack.enter_async_context(
            rt.acquire(spec, fewer, loras=names, without_loras=without_loras)
        )
    except BaseException:
        await stack.aclose()
        raise
    seed = body.seed if body.seed is not None else secrets.randbelow(2**31)
    steps = body.steps or model.image.steps
    tiled = sdcpp.tiles(instance, inputs)
    events = rt.engines[spec.engine].generate(
        instance.handle,
        prompt=body.prompt,
        width=width,
        height=height,
        seed=seed,
        steps=steps,
        n=body.n,
        tiled=tiled,
        inputs=inputs,
    )
    stack.push_async_callback(events.aclose)
    notes = rt.notes(instance, unnamed=unnamed)
    if instance is not before or not ready:
        # It waited for a restart: why, as a chat stream's `loading` says.
        notes[:0] = [
            schemas.Note(code=n.code, message=n.message)
            for n in instance.notes
            if n.code == "restarted"
        ]
    if tiled and instance.short:
        notes.append(
            schemas.Note(
                code="tiled",
                message="Decoded in tiles to fit in less memory, which "
                "takes a few seconds longer.",
            )
        )
    if ignored:
        notes.append(_LORA_TAGS)
    native = model.image.size
    if (
        body.hires is not None
        and math.prod(int(side) for side in body.hires.size.split("x"))
        > native * native
    ):
        notes.append(
            schemas.Note(
                code="scaled",
                message=f"Drawn at {width} × {height}, then {drawn[0]} × "
                f"{drawn[1]}: the second pass is kept within what "
                f"{model.name} draws well.",
            )
        )
    done = {
        "size": f"{drawn[0]}x{drawn[1]}",
        "steps": steps,
        "cfg_scale": inputs.cfg_scale or model.image.cfg_scale,
        "guidance": inputs.guidance,
        "strength": inputs.strength,
        "sampler": inputs.sampler,
        "scheduler": inputs.scheduler,
        "model": model.id,
        "variant": spec.key,
        "loras": body.loras,
        "notes": notes,
    }
    if body.stream:
        return responses.StreamingResponse(
            _image_events(rt, instance, events, stack, seed, done, references),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    try:
        async for event in events:
            if "images" in event:
                images = event["images"]
    except (sdcpp.GenerationError, httpx.HTTPError) as error:
        await stack.aclose()
        raise _image_error(instance, error, references) from None
    finally:
        await stack.aclose()
    out = schemas.ImagesOut(
        created=int(time.time()),
        data=[
            schemas.ImageOut(b64_json=image, seed=seed + index)
            for index, image in enumerate(images)
        ],
        **done,
    )
    return responses.Response(
        out.model_dump_json(), media_type="application/json"
    )


# A1111's way of naming a LoRA in a prompt. `sd-server` reads it as words.
_LORA_TAG = re.compile(r"<lora:[^>]*>", re.IGNORECASE)
_LORA_TAGS = schemas.Note(
    code="lora_tag_ignored",
    message="Left <lora:…> out of the prompt: Bloom applies LoRAs only "
    "when they are chosen (in the Lab, with a Load LoRA node).",
)


def strip_lora_tags(
    body: schemas.ImagesIn,
) -> tuple[schemas.ImagesIn, bool]:
    """Leaves `<lora:…>` out of a request's prompts.

    Returns:
        The request without them, and whether there were any.
    """
    prompt = _untagged(body.prompt)
    negative = body.negative_prompt and _untagged(body.negative_prompt)
    if prompt == body.prompt and negative == body.negative_prompt:
        return body, False
    # A prompt of nothing but tags draws from nothing, as an empty one.
    prompt = prompt.strip() or " "
    changed = body.model_copy(
        update={"prompt": prompt, "negative_prompt": negative}
    )
    return changed, True


def _untagged(text: str) -> str:
    """`text` without `<lora:…>`, even one that removing another forms."""
    while True:
        stripped = _LORA_TAG.sub("", text)
        if stripped == text:
            return text
        text = stripped


def _loras(
    rt: runtime.Runtime, body: schemas.ImagesIn, painter: _Painter
) -> tuple[tuple[sdcpp.Lora, ...], list[str], int, int]:
    """Checks a request's LoRAs against its model.

    Returns:
        The LoRAs to apply; their names for people; their files' MiB; the
        MiB they hold in RAM beside their files (`sdcpp.for_loras`).

    Raises:
        problems.ProblemError: One is not in the library, or not made for
            the model, or the model takes none.
    """
    if not body.loras:
        return (), [], 0, 0
    model = painter.model
    family = lora.FAMILIES.get(model.family or "")
    if family is None or not family.loras:
        raise problems.ProblemError(
            400,
            "lora_unsupported",
            "No LoRAs for this model",
            f"{model.name} takes no LoRAs. "
            f"{family.why_not if family else ''}".strip(),
            field="loras.0",
        )
    found = []
    names = []
    file_bytes = beside_bytes = 0
    for index, asked in enumerate(body.loras):
        field = f"loras.{index}"
        entry = rt.library.entries.get(asked.id)
        if entry is None:
            raise problems.ProblemError(
                400,
                "lora_not_found",
                "LoRA not found",
                f"The library has no LoRA {asked.id!r}. Choose one it "
                "has, or ask an admin to add it in Models › Find.",
                field=field,
            )
        fit = rt.library.fit(entry, painter.variant)
        if entry.family != family.id or (
            fit is not None and fit.coverage < lora.MIN_COVERAGE
        ):
            made = lora.FAMILIES.get(entry.family)
            raise problems.ProblemError(
                400,
                "lora_incompatible",
                "LoRA made for another model",
                f"{entry.name} was made for "
                f"{made.name if made else entry.family}, not {model.name}. "
                f"Choose a LoRA made for {family.name}."
                if entry.family != family.id
                else f"{entry.name} changes layers {model.name} does not "
                f"have: it was made for another {family.name} model. "
                "Choose another.",
                field=field,
            )
        suffix = ".gguf" if entry.format == "gguf" else ".safetensors"
        found.append(
            sdcpp.Lora(
                name=f"{entry.id}{suffix}",
                blob=rt.store.blob(entry.sha256),
                multiplier=asked.strength,
            )
        )
        names.append(entry.name)
        file_bytes += entry.bytes
        if fit is None:
            # Unread, it may change every weight of the diffusion model.
            beside_bytes += sum(
                file.bytes
                for file in painter.variant.source.files
                if file.component in ("model", "diffusion_model")
            )
        else:
            beside_bytes += (
                sdcpp.RUNTIME_LORA_MB * 2**20
                if fit.at_runtime
                else fit.covered_bytes
            )
    return (
        tuple(found),
        names,
        math.ceil(file_bytes / 2**20),
        math.ceil(beside_bytes / 2**20),
    )


def image_inputs(  # noqa: PLR0912 (one check per declared feature)
    body: schemas.ImagesIn, name: str, image: catalog.ImageDefaults
) -> sdcpp.Inputs:
    """Checks a request against what its model declares, and completes it.

    What the request leaves unset and the model declares a default for
    (guidance, strength, sampler, scheduler) is filled in, so the answer
    says what made the pictures. Pictures are passed on as sent:
    `fit_pictures` decodes them.

    Args:
        body: The request.
        name: The model's name, for the sentence of a refusal.
        image: What the model declares.

    Returns:
        The settings to send the engine.

    Raises:
        problems.ProblemError: The model cannot do what the request asks.
    """

    def unsupported(
        what: str, instead: str, field: str
    ) -> problems.ProblemError:
        return problems.ProblemError(
            400,
            "feature_unsupported",
            "Setting not supported",
            f"{name} cannot take {what}. {instead}",
            field=field,
        )

    def out_of_range(detail: str, field: str) -> problems.ProblemError:
        return problems.ProblemError(
            400,
            "parameter_out_of_range",
            "Setting out of range",
            detail,
            field=field,
        )

    for field, what, asked, default, most in (
        ("steps", "steps", body.steps, image.steps, image.max_steps),
        (
            "cfg_scale",
            "a CFG scale",
            body.cfg_scale,
            image.cfg_scale,
            image.max_cfg_scale,
        ),
        (
            "guidance",
            "guidance",
            body.guidance,
            image.guidance,
            image.max_guidance,
        ),
    ):
        if asked is None or asked == default:
            continue
        if default is None:
            raise unsupported(
                what, "Leave it out, or set its CFG scale.", field
            )
        if most is None:
            raise unsupported(
                f"other {what.removeprefix('a ')}",
                f"It always uses {default:g}; leave it out.",
                field,
            )
        if asked > most:
            raise out_of_range(
                f"{name} takes {what.removeprefix('a ')} up to {most:g}; "
                f"{asked:g} is too much.",
                field,
            )
    if body.negative_prompt:
        if not image.negative_prompt:
            raise unsupported(
                "a negative prompt",
                "Say what you want in the prompt instead.",
                "negative_prompt",
            )
        if (body.cfg_scale or image.cfg_scale) <= 1:
            raise problems.ProblemError(
                400,
                "negative_prompt_unused",
                "Negative prompt does nothing",
                "A negative prompt does nothing at a CFG scale of 1. Raise "
                "the CFG scale above 1, or leave the negative prompt out.",
                field="negative_prompt",
            )
    # A model's own default is always taken, as a recipe of it repeats it.
    for kind, asked, default, offered in (
        ("sampler", body.sampler, image.sampler, image.samplers),
        ("scheduler", body.scheduler, image.scheduler, image.schedulers),
    ):
        if asked not in {None, default, *offered}:
            raise unsupported(
                f"the {kind} {asked!r}",
                f"Choose one of: {', '.join(offered)}."
                if offered
                else f"Leave the {kind} to the model.",
                kind,
            )
    if body.init_image is not None and not image.init_image:
        raise unsupported(
            "a starting picture", "Describe the picture instead.", "init_image"
        )
    if body.init_image is None and (
        body.strength is not None or body.mask_image is not None
    ):
        raise problems.ProblemError(
            400,
            "init_image_required",
            "Starting picture missing",
            "A strength or a mask applies to a starting picture. Add "
            "one, or leave them out.",
        )
    if body.mask_image is not None and not image.mask:
        raise unsupported(
            "a mask", "Leave it out to change the whole picture.", "mask_image"
        )
    if len(body.ref_images) > image.ref_images:
        if not image.ref_images:
            raise unsupported(
                "reference pictures",
                "Describe what you want instead.",
                "ref_images",
            )
        raise out_of_range(
            f"{name} takes at most {image.ref_images} reference pictures; "
            "send fewer.",
            "ref_images",
        )
    if body.clip_skip is not None and not image.clip_skip:
        raise unsupported("a CLIP layer", "Leave it to the model.", "clip_skip")
    if body.clip_skip is not None and body.clip_skip > image.clip_skip:
        raise out_of_range(
            f"{name}’s text encoder has {image.clip_skip} layers; choose a "
            f"clip_skip of 1 to {image.clip_skip}.",
            "clip_skip",
        )
    if body.flow_shift is not None and image.model_sampling not in {
        "sd3",
        "auraflow",
    }:
        raise unsupported(
            "a flow shift", "Leave its schedule to it.", "flow_shift"
        )
    hires = None
    if body.hires is not None:
        steps = body.hires.steps or body.steps or image.steps
        if steps != image.steps and (image.max_steps or 0) < steps:
            raise out_of_range(
                f"{name} takes up to {image.max_steps or image.steps} "
                f"steps; a second pass of {steps} is too many.",
                "hires",
            )
        # ComfyUI's KSampler, truncated as Python does.
        schedule = int(steps / body.hires.denoise)
        if schedule > sdcpp.HIRES_SCHEDULE:
            raise out_of_range(
                f"A second pass of {steps} steps at denoise "
                f"{body.hires.denoise:g} runs the end of a schedule of "
                f"{schedule} steps, and the engine makes at most "
                f"{sdcpp.HIRES_SCHEDULE}. Raise its denoise.",
                "hires",
            )
        _, (width, height) = sdcpp.fit_hires(
            body.size, body.hires.size, image.size
        )
        hires = sdcpp.Hires(
            width=width,
            height=height,
            steps=steps,
            strength=sdcpp.hires_strength(steps, schedule),
            upscaler=body.hires.upscaler,
        )
    started = body.init_image is not None
    return sdcpp.Inputs(
        negative_prompt=body.negative_prompt or None,
        cfg_scale=body.cfg_scale,
        guidance=body.guidance if body.guidance is not None else image.guidance,
        sampler=body.sampler or image.sampler,
        scheduler=body.scheduler or image.scheduler,
        init_image=body.init_image,
        strength=(body.strength or image.strength) if started else None,
        mask_image=body.mask_image,
        ref_images=tuple(body.ref_images),
        clip_skip=body.clip_skip,
        flow_shift=body.flow_shift,
        hires=hires,
    )


# What reference pictures share: each adds its own tokens to what the model
# attends to. Their memory grows with how many there are (the catalog's
# `ref_mb` each), not with this size; none larger has been tried.
REFERENCE_PIXELS = 1024 * 1024


def fit_pictures(inputs: sdcpp.Inputs, width: int, height: int) -> sdcpp.Inputs:
    """Decodes a request's pictures into the PNGs `sd-server` is sent.

    A picture to start from and its mask are cropped to fill the size
    drawn; reference pictures are shrunk to share `REFERENCE_PIXELS`.

    Args:
        inputs: The checked settings, with the pictures as sent.
        width: Width drawn, after any scaling down.
        height: Height drawn.

    Returns:
        The settings, with each picture a base64 PNG made here.

    Raises:
        problems.ProblemError: A picture cannot be read, or is too large.
    """
    size = (width, height)
    start = mask = None
    if inputs.init_image is not None:
        picture = pictures.decode(inputs.init_image, "RGB", "init_image")
        start = pictures.png(ImageOps.fit(picture, size))
    if inputs.mask_image is not None:
        picture = pictures.decode(inputs.mask_image, "L", "mask_image")
        mask = pictures.png(ImageOps.fit(picture, size))
    share = REFERENCE_PIXELS / max(1, len(inputs.ref_images))
    references = []
    for sent in inputs.ref_images:
        picture = pictures.decode(sent, "RGB", "ref_images")
        scale = min(1.0, math.sqrt(share / (picture.width * picture.height)))
        picture.thumbnail(
            (
                max(16, int(picture.width * scale)),
                max(16, int(picture.height * scale)),
            )
        )
        references.append(pictures.png(picture))
    return dataclasses.replace(
        inputs,
        init_image=start,
        mask_image=mask,
        ref_images=tuple(references),
    )


async def _image_events(
    rt: runtime.Runtime,
    instance: ledger.Instance,
    events: AsyncIterator[dict[str, Any]],
    stack: contextlib.AsyncExitStack,
    seed: int,
    done: dict[str, Any],
    references: int,
) -> AsyncIterator[bytes]:
    """Relays a generation as server-sent events; closing cancels it."""
    try:
        async for event in events:
            if "images" not in event:
                yield _sse({"type": "image_generation.progress", **event})
                continue
            for index, image in enumerate(event["images"]):
                yield _sse(
                    {
                        "type": "image_generation.completed",
                        "index": index,
                        "b64_json": image,
                        "seed": seed + index,
                        "output_format": "png",
                        "created_at": int(time.time()),
                        **done,
                        "notes": [note.model_dump() for note in done["notes"]],
                    }
                )
    except (sdcpp.GenerationError, httpx.HTTPError) as error:
        await stack.aclose()
        problem = _image_error(instance, error, references)
        yield _sse(
            {
                "type": "error",
                "code": problem.problem.code,
                "detail": problem.problem.detail,
            }
        )
    finally:
        await stack.aclose()


def _sse(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event)}\n\n".encode()


def _image_error(
    instance: ledger.Instance, error: Exception, references: int
) -> problems.ProblemError:
    name = instance.spec.name or instance.key
    if isinstance(error, sdcpp.GenerationError) and _OVER_BUDGET.search(
        str(error)
    ):
        if references > 1:
            fewer = references - 1
            pictures = "picture" if fewer == 1 else "pictures"
            given = f"for {references} reference pictures"
            instead = f"Send at most {fewer} reference {pictures}, or try"
        elif references:
            given = "for a reference picture"
            instead = "Send it without one, or try"
        else:
            given = "for this picture"
            instead = "Try"
        return problems.ProblemError(
            503,
            "insufficient_memory",
            "Not enough memory",
            f"{name} needs more memory than it was given {given}. "
            f"{instead} again when other models are idle.",
        )
    if isinstance(error, sdcpp.GenerationError):
        return problems.ProblemError(
            502,
            "generation_failed",
            "Picture failed",
            f"{name} could not make the picture: {error}. Try another "
            "prompt or size.",
        )
    return _engine_error(name, error)


def _ensure_tools(
    rt: runtime.Runtime, role: str, binding: state.Binding
) -> None:
    found = rt.catalog.variant(binding.variant)
    if found is not None:
        _need_tools(role, found[0].name, found[0].features)


def _need_tools(role: str, name: str, features: list[str]) -> None:
    if "tools" not in features:
        raise problems.ProblemError(
            400,
            "tools_unsupported",
            "Model cannot call tools",
            f"{name}, bound to {role!r}, cannot call tools. Ask without "
            "tools, or bind a model with the tools feature.",
        )


async def _remote(
    rt: runtime.Runtime,
    binding: state.Binding,
    body: schemas.ChatIn,
    tools: bool,
) -> responses.Response:
    """Sends a chat completion to the provider of the role's model."""
    provider, model = _offered(rt, binding)
    if tools:
        _need_tools(body.model, model.name, model.features)
    await providers.check_base_url(provider.base_url)
    api_key = rt.api_key(provider)
    payload = providers.prepare(
        provider.kind,
        model,
        body.model_dump(exclude={"model", "thinking"}),
        body.thinking,
    )
    request = rt.client.build_request(
        "POST",
        f"{provider.base_url}/chat/completions",
        json=payload,
        headers=providers.headers(provider.kind, api_key),
        timeout=providers.TIMEOUT,
    )
    try:
        reply = await rt.client.send(
            request, stream=True, follow_redirects=False
        )
    except httpx.HTTPError as error:
        problem = providers.unreachable(provider, error)
        providers.record(rt.state, provider, problem)
        raise problem from None
    if not reply.is_success:
        content = await reply.aread()
        await reply.aclose()
        problem = providers.refusal(provider, reply, content, api_key)
        providers.record(rt.state, provider, problem)
        if problem.problem.code == "provider_rate_limited":
            retry = reply.headers.get("retry-after")
            problem.headers = {"Retry-After": retry} if retry else None
        raise problem
    if provider.status != "ok":
        providers.record(rt.state, provider, None)
    media_type = reply.headers.get("content-type", "application/json")
    if media_type.startswith("text/event-stream"):
        return responses.StreamingResponse(
            _remote_events(provider, reply),
            media_type=media_type,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            # Runs also when the client leaves midway, which cancels the
            # events without closing them.
            background=background.BackgroundTask(reply.aclose),
        )
    try:
        content = await reply.aread()
    except httpx.HTTPError as error:
        raise providers.unreachable(provider, error) from None
    finally:
        await reply.aclose()
    with contextlib.suppress(ValueError, AttributeError):
        content = json.dumps(providers.normalize(json.loads(content))).encode()
    return responses.Response(content, media_type=media_type)


def _offered(
    rt: runtime.Runtime, binding: state.Binding
) -> tuple[state.Provider, state.RemoteModel]:
    """The provider of a role's model, and the model as it offers it.

    Raises:
        problems.ProblemError: It no longer offers the model.
    """
    provider_id, model_id = binding.remote or ("", "")
    provider = rt.state.provider(provider_id)
    model = (
        next((m for m in provider.models if m.model == model_id), None)
        if provider
        else None
    )
    if provider is None or model is None:
        raise problems.ProblemError(
            409,
            "remote_model_gone",
            "Model no longer offered",
            f"{binding.role!r} is bound to {binding.variant!r}, which its "
            "provider no longer offers. Bind the role again.",
        )
    return provider, model


async def _to_worker(
    rt: runtime.Runtime,
    binding: state.Binding,
    body: pydantic.BaseModel,
    path: str,
    *,
    unnamed: bool,
) -> responses.Response:
    """Has a worker draw a picture request, and relays its answer.

    The request was checked here by the schema the worker checks it with,
    and goes as it came; the worker draws it with the variant named in
    `X-Bloom-Variant`, its own LoRAs and its own limits. Its answer and
    events come back one for one, its refusals in its own words and codes,
    only the variant named as this Bloom names it.
    """
    provider, model = _offered(rt, binding)
    await providers.check_base_url(provider.base_url)
    api_key = rt.api_key(provider)
    sent = providers.headers(provider.kind, api_key) | {
        "X-Bloom-Variant": model.model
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
    try:
        reply = await rt.client.send(
            request, stream=True, follow_redirects=False
        )
    except httpx.HTTPError as error:
        problem = providers.unreachable(provider, error)
        providers.record(rt.state, provider, problem)
        raise problem from None
    if not reply.is_success:
        content = await reply.aread()
        await reply.aclose()
        problem = providers.worker_problem(provider, reply, content, api_key)
        providers.record(rt.state, provider, problem)
        raise problem
    if provider.status != "ok":
        providers.record(rt.state, provider, None)
    media_type = reply.headers.get("content-type", "application/json")
    if media_type.startswith("text/event-stream"):
        return responses.StreamingResponse(
            _worker_events(provider, reply, binding.variant),
            media_type=media_type,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            background=background.BackgroundTask(reply.aclose),
        )
    try:
        content = await reply.aread()
    except httpx.HTTPError as error:
        raise providers.unreachable(provider, error) from None
    finally:
        await reply.aclose()
    return responses.Response(
        _ours(content, binding.variant), media_type=media_type
    )


def _ours(data: bytes, variant: str) -> bytes:
    """A worker's answer or event, its `variant` named as this Bloom does."""
    try:
        found = json.loads(data)
    except ValueError:
        return data
    if not isinstance(found, dict) or "variant" not in found:
        return data
    return json.dumps(found | {"variant": variant}).encode()


async def _worker_events(
    provider: state.Provider, reply: httpx.Response, variant: str
) -> AsyncIterator[bytes]:
    """Relays a worker's events; one that stops midway ends with an error."""
    try:
        async for line in reply.aiter_lines():
            sent = line.encode()
            if line.startswith("data:"):
                sent = b"data: " + _ours(sent[5:], variant)
            yield sent + b"\n"
    except httpx.HTTPError:
        yield _sse(
            {
                "type": "error",
                "code": "provider_unreachable",
                "detail": f"{provider.name} stopped answering midway, so "
                "the pictures were not all drawn. Try again.",
            }
        )
    finally:
        await reply.aclose()


async def _remote_events(
    provider: state.Provider, reply: httpx.Response
) -> AsyncIterator[bytes]:
    """Passes a provider's stream on; a failure midway ends it as one.

    Headers are sent by then, so the failure is the last event, an
    `error` as providers send them, with no `[DONE]` after it: a client
    never mistakes a cut-off answer for a finished one.
    """
    try:
        async for line in reply.aiter_lines():
            yield providers.normalize_line(line.encode()) + b"\n"
    except httpx.HTTPError:
        event = {
            "error": {
                "code": "provider_unreachable",
                "message": f"{provider.name} stopped answering midway; the "
                "answer is incomplete. Try again.",
            }
        }
        yield f"\ndata: {json.dumps(event)}\n\n".encode()
    finally:
        await reply.aclose()


async def _forward(
    rt: runtime.Runtime,
    role: str,
    capability: catalog.Capability,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    form: dict[str, str] | None = None,
    files: dict[str, tuple] | None = None,
    thinking: bool | None = None,
    say_loading: bool = False,
    unnamed: bool = False,
) -> responses.Response:
    """Sends a request to the role's instance and relays the answer.

    The instance stays busy until the answer, streamed or not, has been
    relayed or the client went away. With `say_loading`, a stream that
    waits for a load starts with a `loading` chunk (see the module);
    `unnamed` leaves other models' names out of it.
    """
    binding = rt.binding(role, capability)
    spec = rt.spec(binding)
    if thinking is not None and payload is not None:
        _set_thinking(spec.engine, payload, thinking)
    stack = contextlib.AsyncExitStack()
    acquiring = asyncio.ensure_future(
        stack.enter_async_context(rt.acquire(spec))
    )
    try:
        if say_loading and await _loads(rt, spec.key, acquiring):
            return responses.StreamingResponse(
                _after_load(
                    rt,
                    spec.key,
                    role,
                    acquiring,
                    stack,
                    path,
                    payload,
                    unnamed=unnamed,
                ),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        instance = await acquiring
    except BaseException:
        await _give_up(acquiring, stack)
        raise
    try:
        reply = await _send(rt, instance, path, payload, form, files)
    except httpx.HTTPError as error:
        await stack.aclose()
        raise _engine_error(rt.name(spec.key), error) from None
    except BaseException:
        await stack.aclose()
        raise
    stack.push_async_callback(reply.aclose)
    media_type = reply.headers.get("content-type", "application/json")
    if media_type.startswith("text/event-stream"):
        return responses.StreamingResponse(
            _relay(reply, stack),
            status_code=reply.status_code,
            media_type=media_type,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    try:
        content = await reply.aread()
    except httpx.HTTPError as error:
        raise _engine_error(rt.name(spec.key), error) from None
    finally:
        await stack.aclose()
    return responses.Response(
        content, status_code=reply.status_code, media_type=media_type
    )


async def _send(
    rt: runtime.Runtime,
    instance: ledger.Instance,
    path: str,
    payload: dict[str, Any] | None,
    form: dict[str, str] | None = None,
    files: dict[str, tuple] | None = None,
) -> httpx.Response:
    """Sends a request to an instance; its answer is read as it comes."""
    request = rt.client.build_request(
        "POST",
        f"{instance.handle.base_url}{path}",
        json=payload,
        data=form,
        files=files,
    )
    return await rt.client.send(request, stream=True)


async def _loads(
    rt: runtime.Runtime, key: str, acquiring: asyncio.Future
) -> bool:
    """Waits for an instance; says if it still loads after a while.

    A request that waits for busy instances, in the queue, does not load:
    it is answered as any other once it has its turn, or refused.
    """
    waited = 0.0
    while not acquiring.done():
        instance = rt.scheduler.get(key)
        if (
            instance is not None
            and instance.state is ledger.State.LOADING
            and waited >= _SAY_LOADING_AFTER
        ):
            return True
        await asyncio.wait({acquiring}, timeout=_LOADING_POLL)
        waited += _LOADING_POLL
    return False


async def _after_load(
    rt: runtime.Runtime,
    key: str,
    role: str,
    acquiring: asyncio.Future,
    stack: contextlib.AsyncExitStack,
    path: str,
    payload: dict[str, Any] | None,
    *,
    unnamed: bool,
) -> AsyncIterator[bytes]:
    """Says that the model loads, then streams its answer once it has.

    The stream has begun, so a failure is its last event, an `error`, with
    no `[DONE]` after it.
    """
    try:
        instance = rt.scheduler.get(key)
        notes = (
            rt.notes(instance, unnamed=unnamed) if instance is not None else []
        )
        if unnamed:
            # `reloaded` names the model it made room for: who used what is
            # not theirs to know (`shared` says "other models" already).
            notes = [
                schemas.Note(code=n.code, message=_RELOADED_UNNAMED.message)
                if n.code == "reloaded"
                else n
                for n in notes
            ]
        yield _sse(
            {
                "id": f"loading-{key}",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": role,
                "choices": [],
                "loading": {
                    "model": rt.name(key),
                    "notes": [note.model_dump() for note in notes],
                },
            }
        )
        try:
            reply = await _send(rt, await acquiring, path, payload)
        except problems.ProblemError as error:
            retry = (error.headers or {}).get("Retry-After")
            yield _error(error.problem.code, error.problem.detail, retry)
            return
        except httpx.HTTPError as error:
            problem = _engine_error(rt.name(key), error).problem
            yield _error(problem.code, problem.detail)
            return
        stack.push_async_callback(reply.aclose)
        if not reply.is_success:
            content = (await reply.aread()).decode(errors="replace")
            yield _error(
                "engine_error",
                f"The engine serving {rt.name(key)} refused the request: "
                f"{content[:500]}",
            )
            return
        try:
            async for chunk in reply.aiter_bytes():
                yield chunk
        except httpx.HTTPError:
            # The engine's stream ends early, without `[DONE]`.
            pass
    finally:
        await _give_up(acquiring, stack)


async def _give_up(
    acquiring: asyncio.Future, stack: contextlib.AsyncExitStack
) -> None:
    """Stops waiting for an instance, and releases it if it came."""
    acquiring.cancel()
    await asyncio.wait({acquiring})
    await stack.aclose()


def _error(code: str, message: str, retry_after: str | None = None) -> bytes:
    """An `error` event, as a provider ends a stream that failed midway.

    Args:
        code: The problem's code.
        message: What happened and what to do next.
        retry_after: The seconds a `Retry-After` header would have said.
    """
    error: dict[str, Any] = {"code": code, "message": message}
    if retry_after is not None:
        error["retry_after"] = int(retry_after)
    return _sse({"error": error})


def _set_thinking(engine: str, payload: dict[str, Any], thinking: bool) -> None:
    """Says whether a reasoning model may think, as the engine expects it.

    llama-server hands `chat_template_kwargs` to the model's chat template,
    and the templates of reasoning models (Qwen 3 and later, among others)
    read `enable_thinking`; other templates ignore it.
    """
    if engine == "llamacpp":
        payload["chat_template_kwargs"] = {
            **(payload.get("chat_template_kwargs") or {}),
            "enable_thinking": thinking,
        }


async def _relay(
    reply: httpx.Response, stack: contextlib.AsyncExitStack
) -> AsyncIterator[bytes]:
    try:
        async for chunk in reply.aiter_bytes():
            yield chunk
    except httpx.HTTPError:
        # Headers are sent; the client sees the stream end early.
        pass
    finally:
        await stack.aclose()


def _engine_error(name: str, error: Exception) -> problems.ProblemError:
    """Says that the engine serving the model `name` failed to answer."""
    return problems.ProblemError(
        502,
        "engine_error",
        "Engine error",
        f"The engine serving {name} failed to answer: {error}. It may "
        "have crashed; see its log in the data directory.",
    )
