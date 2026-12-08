"""Request and response bodies of the API."""

import datetime
from typing import Annotated, Any, Literal, Self

import pydantic

from app import catalog
from app import library
from app import providers
from app import resolve
from app import state


class VariantOut(catalog.Variant):
    """A catalog variant, whether it is on disk and how it fits this machine.

    Attributes:
        downloaded: Whether all its files are in the store.
        missing_bytes: Bytes still to fetch; files and parts of files on
            disk do not count.
        fit: How it fits this machine.
    """

    downloaded: bool
    missing_bytes: int
    fit: resolve.Fit


class ModelOut(catalog.Model):
    """A catalog model whose variants say how they fit this machine."""

    variants: list[VariantOut]


class CatalogOut(pydantic.BaseModel):
    """The catalog; each variant says whether it is downloaded.

    Attributes:
        api: The version of this API, which another Bloom checks before
            it draws through this one as its worker.
        previews: That a stream of pictures takes `previews`, so another
            Bloom drawing through this one may ask for them. A worker of
            an earlier release says nothing, and is never asked.
        models: Every catalog model.
        roles: How each system role picks a model when unbound.
    """

    api: int = providers.API_VERSION
    previews: bool = True
    models: list[ModelOut]
    roles: dict[str, catalog.RoleDefault]


class PlanIn(pydantic.BaseModel):
    """Slots to resolve, e.g. those of a module about to be enabled."""

    model_config = pydantic.ConfigDict(extra="forbid")

    slots: list[resolve.SlotIn]


class PlanOut(pydantic.BaseModel):
    """What would run, where, and what must be downloaded first.

    Attributes:
        slots: One plan per slot, in request order.
        download_bytes: Bytes still to fetch for all of them (shared files
            once, parts already on disk not counted); what the downloads
            started by enabling them report as `bytes_total`.
        satisfied: Whether every required slot resolved.
    """

    slots: list[resolve.SlotPlan]
    download_bytes: int
    satisfied: bool


class DownloadIn(pydantic.BaseModel):
    """Which variant to download."""

    model_config = pydantic.ConfigDict(extra="forbid")

    variant: str


class RoleIn(pydantic.BaseModel):
    """A new binding for a role.

    Give `variant` (a catalog variant, or a provider's model as
    `<provider>:<model>`) or `model` (its best variant that fits this
    machine is chosen).

    Attributes:
        model: Catalog model id.
        variant: Catalog variant id, or `<provider>:<model>`.
        keep_alive: Seconds the instance stays loaded when idle.
        origin: `admin` (default) is always honoured; `auto` records a
            resolution's choice, which re-resolves when it stops fitting. A
            provider's model is only ever an admin's choice.
        acknowledge_reindex: Confirms rebinding an embedding role to another
            model, which makes existing vectors useless.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    model: str | None = None
    variant: str | None = None
    keep_alive: pydantic.NonNegativeInt | None = None
    origin: Literal["admin", "auto"] = "admin"
    acknowledge_reindex: bool = False

    @pydantic.model_validator(mode="after")
    def _one_target(self) -> Self:
        if self.model is None and self.variant is None:
            raise ValueError("give `model` or `variant`")
        return self


class BindingOut(pydantic.BaseModel):
    """A role's binding as returned by the API.

    Attributes:
        model: Catalog model id; unset for a provider's model.
        variant: Catalog variant id, or `<provider>:<model>`.
        remote: The provider's model, when it is one.
        dimensions: Embedding size (embed roles).
        keep_alive: Seconds the instance stays loaded when idle.
        origin: `admin` or `auto`.
        updated_at: When it last changed.
    """

    model: str | None
    variant: str | None
    remote: providers.Remote | None
    dimensions: int | None
    keep_alive: int | None
    origin: Literal["admin", "auto"]
    updated_at: datetime.datetime


class RoleOut(pydantic.BaseModel):
    """A role: its binding, if any, and how it resolves on this machine.

    Attributes:
        role: The role name.
        capability: What the role is for.
        system: Whether it is one of Bloom's system roles.
        binding: The binding, or None for an unbound system role.
        plan: Where it runs now, or what binding resolution suggests.
    """

    role: str
    capability: catalog.Capability
    system: bool
    binding: BindingOut | None
    plan: resolve.SlotPlan


class Note(pydantic.BaseModel):
    """Something a model gave up to run, or why it loads, for people.

    Attributes:
        code: Stable identifier: `shared` (less memory than it wants, next
            to other models or programs), `cpu` (on the CPU, slowly) or,
            on a picture, `tiled` (decoded in tiles) or `scaled` (a hires
            fix's passes drawn smaller than asked); only while it loads,
            `reloaded` (it was unloaded for another model or for other
            programs, which the message names) or `restarted` (to run
            faster).
        message: A sentence saying what and why.
    """

    code: str
    message: str


class Loaded(pydantic.BaseModel):
    """A loaded (or loading) instance.

    Attributes:
        id: Instance id: the variant id.
        model: Catalog model id.
        variant: Catalog variant id.
        engine: Engine running it.
        device: Device it runs on.
        state: `loading`, `ready` or `stopping`.
        estimate_mb: Memory it wants on its device, for full speed.
        measured_mb: Memory measured after loading.
        reserved_mb: Memory granted to it in the ledger: its engine's
            budget, less than `estimate_mb` when it runs in less.
        pinned: Never unloaded automatically.
        busy: Requests in flight.
        keep_alive: Seconds it stays loaded when idle.
        unloads_in: Seconds until the keep-alive unloads it, if idle.
        loaded_at: When it became ready.
        roles: Roles bound to it.
        notes: What it gave up to run.
    """

    id: str
    model: str | None
    variant: str | None
    engine: str
    device: str
    state: Literal["loading", "ready", "stopping"]
    estimate_mb: int
    measured_mb: int | None
    reserved_mb: int
    pinned: bool
    busy: int
    keep_alive: float
    unloads_in: float | None
    loaded_at: datetime.datetime | None
    roles: list[str]
    notes: list[Note]


class PinIn(pydantic.BaseModel):
    """Pin or unpin an instance."""

    model_config = pydantic.ConfigDict(extra="forbid")

    pinned: bool = True


class StoredVariant(pydantic.BaseModel):
    """A variant with files in the store.

    Attributes:
        model: Catalog model id.
        variant: Catalog variant id.
        bytes: Bytes on disk, partial files included. For a variant not
            fully downloaded, only the files no complete variant shares.
        frees_bytes: Bytes `DELETE /storage/{variant}` would free, once
            nothing uses it: its files no other complete, bound or loaded
            variant uses, nor a running download. 0 where another variant
            has the same files.
        complete: Whether every file is present.
        roles: Roles bound to it.
        reclaimable: Whether `POST /storage/reclaim` would delete it: it is
            neither bound, loaded nor being downloaded.
    """

    model: str
    variant: str
    bytes: int
    frees_bytes: int
    complete: bool
    roles: list[str]
    reclaimable: bool


class StorageOut(pydantic.BaseModel):
    """Disk usage of the store.

    Attributes:
        disk_total_bytes: Size of the disk holding the data directory.
        disk_free_bytes: Free space on it.
        used_bytes: Bytes in the store, partial downloads included.
        partial_bytes: Bytes of variants not fully downloaded: their
            partial files and the files no complete variant shares.
        reclaimable_bytes: Bytes `POST /storage/reclaim` would free.
        variants: Variants with files in the store.
    """

    disk_total_bytes: int
    disk_free_bytes: int
    used_bytes: int
    partial_bytes: int
    reclaimable_bytes: int
    variants: list[StoredVariant]


class ReclaimOut(pydantic.BaseModel):
    """What a reclaim freed."""

    freed_bytes: int
    removed_files: int


class ModelEntry(pydantic.BaseModel):
    """A role in the OpenAI `GET /v1/models` shape."""

    id: str
    object: Literal["model"] = "model"
    owned_by: str = "bloom"
    capability: catalog.Capability


class ModelList(pydantic.BaseModel):
    """OpenAI `GET /v1/models`: the bound roles."""

    object: Literal["list"] = "list"
    data: list[ModelEntry]


class ChatIn(pydantic.BaseModel):
    """OpenAI chat completion request; `model` is a role name.

    Fields other than these are passed to the engine unchanged.

    Attributes:
        model: The role to answer with.
        messages: OpenAI-style messages.
        stream: Whether to answer with server-sent chunks.
        thinking: Whether a reasoning model may think before it answers;
            unset leaves it to the model. Bloom's own field: each engine
            gets it in its own form, or not at all if it has none.
    """

    model_config = pydantic.ConfigDict(extra="allow")

    model: str
    messages: list[dict[str, Any]]
    stream: bool = False
    thinking: bool | None = None


class EmbeddingsIn(pydantic.BaseModel):
    """OpenAI embeddings request; `model` is a role name."""

    model_config = pydantic.ConfigDict(extra="allow")

    model: str
    input: str | list[str] | list[int] | list[list[int]]


class SpeechIn(pydantic.BaseModel):
    """OpenAI speech request; `model` is a role name."""

    model_config = pydantic.ConfigDict(extra="allow")

    model: str
    input: str
    voice: str = "af_heart"
    response_format: Literal["wav", "pcm"] = "wav"
    speed: float = 1.0


# A picture sent with a request: base64 or a data URL, at most 12 MB as text.
Picture = Annotated[
    str, pydantic.StringConstraints(min_length=1, max_length=12_000_000)
]


# The longest negative prompt a picture request takes.
NEGATIVE_PROMPT_LENGTH = 2000
# A prompt, and a graph's every text: past any a person writes or a
# template fills, short of a body that ties the manager up.
PROMPT_LENGTH = 100_000
# The most LoRAs a picture is drawn with, and the strongest either way.
MOST_LORAS = 8
LORA_STRENGTH = 100


# No side starts with 0, so none is 0 pixels.
_SIDES = r"[1-9]\d{1,3}x[1-9]\d{1,3}"
_Size = Annotated[
    str, pydantic.StringConstraints(pattern=rf"^(auto|{_SIDES})$")
]


class Hires(pydantic.BaseModel):
    """A second pass over the first's latent, enlarged: a hires fix.

    It runs with the first pass's prompts, seed, CFG scale, sampler and
    scheduler, as ComfyUI's second KSampler does when given the same.

    Attributes:
        size: `WxH` of the picture drawn, kept up to the model's native
            area and scaled down, aspect kept, beyond it; the first pass
            (`size`) is scaled down with it.
        steps: The steps it runs; the first pass's when unset.
        denoise: The part of its schedule it runs, as ComfyUI's KSampler
            means it: `steps` steps of a schedule of `int(steps /
            denoise)`.
        upscaler: How the latent is enlarged: `latent` (bilinear),
            `latent_nearest_exact` or `latent_bicubic`.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    size: Annotated[str, pydantic.StringConstraints(pattern=rf"^{_SIDES}$")]
    steps: Annotated[int, pydantic.Field(ge=1, le=100)] | None = None
    denoise: Annotated[float, pydantic.Field(gt=0, le=1)] = 1.0
    upscaler: Literal["latent", "latent_nearest_exact", "latent_bicubic"] = (
        "latent"
    )


class LoraIn(pydantic.BaseModel):
    """A LoRA a picture is drawn with.

    Attributes:
        id: Its library entry (`GET /library/entries`).
        strength: How strongly it applies, as ComfyUI's Load LoRA has it:
            1 as trained, 0 not at all, negative the opposite way.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    id: library.EntryId
    strength: Annotated[
        float, pydantic.Field(ge=-LORA_STRENGTH, le=LORA_STRENGTH)
    ] = 1.0


class ImagesIn(pydantic.BaseModel):
    """OpenAI image generation request; `model` is a role name.

    Attributes:
        model: The role to draw with.
        prompt: What to draw.
        n: How many pictures; picture *i* uses `seed + i`.
        size: `WxH`, kept up to the model's native area and scaled down,
            aspect kept, beyond it; `auto` is the native square.
        seed: Makes a picture repeatable; drawn at random when unset.
        steps: Sampling steps; the model's own default when unset.
        negative_prompt: What to steer away from; only for a model that
            declares `negative_prompt`, with guidance above 1.
        cfg_scale: Classifier-free guidance; only within the model's
            declared `max_cfg_scale`.
        guidance: The guidance a distilled model such as FLUX.1 dev
            takes as an input; only where the model declares it.
        sampler: A sampling method the model declares.
        scheduler: A sigma scheduler the model declares.
        init_image: A picture to start from (image to image), base64 PNG,
            JPEG or WebP, plain or as a data URL, at most 16 MP; cropped
            to fill the size drawn.
        strength: How far to move from `init_image`, from 0 (not at all)
            to 1 (a new picture); with `init_image` only.
        mask_image: Where to repaint over `init_image`: white is repainted,
            black kept; with `init_image` only, cropped as it is.
        ref_images: Pictures to condition on, as many as the model
            declares (at most 4), shrunk to 1 MP between them.
        loras: LoRAs from the library, each once, made for the model's
            family. `<lora:…>` in a prompt is not one: it is left out of
            the prompt, and a note says so.
        clip_skip: Which layer of its CLIP text encoder the prompt is
            taken from, counted from the last (1); only where the model
            declares `clip_skip`.
        flow_shift: How far a flow model's schedule is shifted toward
            noise, ComfyUI's `shift` (sigma = shift·t / (1 + (shift −
            1)·t)); only where the model declares `model_sampling` `sd3`
            or `auraflow`.
        hires: A second pass at a larger size; the answer's `size` is
            then its size.
        response_format: Only `b64_json`: Bloom keeps no pictures.
        stream: Answer with server-sent events: `image_generation.progress`
            while it works, one `image_generation.completed` per picture,
            or an `error`.
        previews: With `stream`, also `image_generation.preview` while it
            samples: a small WebP of the picture so far, at most 256
            pixels on its longest side, for each step the manager sees.

    A setting the model does not declare (`image` in its catalog entry) is
    refused with `feature_unsupported`, one beyond its range with
    `parameter_out_of_range`: never silently ignored.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    model: str
    prompt: Annotated[
        str,
        pydantic.StringConstraints(min_length=1, max_length=PROMPT_LENGTH),
    ]
    n: Annotated[int, pydantic.Field(ge=1, le=4)] = 1
    size: _Size = "auto"
    seed: Annotated[int, pydantic.Field(ge=0, lt=2**31)] | None = None
    steps: Annotated[int, pydantic.Field(ge=1, le=100)] | None = None
    negative_prompt: (
        Annotated[
            str, pydantic.StringConstraints(max_length=NEGATIVE_PROMPT_LENGTH)
        ]
        | None
    ) = None
    cfg_scale: catalog.Guidance | None = None
    guidance: Annotated[float, pydantic.Field(ge=0, le=30)] | None = None
    sampler: str | None = None
    scheduler: str | None = None
    init_image: Picture | None = None
    strength: Annotated[float, pydantic.Field(gt=0, le=1)] | None = None
    mask_image: Picture | None = None
    ref_images: Annotated[list[Picture], pydantic.Field(max_length=4)] = []
    loras: Annotated[list[LoraIn], pydantic.Field(max_length=MOST_LORAS)] = []
    clip_skip: Annotated[int, pydantic.Field(ge=1, le=24)] | None = None
    flow_shift: Annotated[float, pydantic.Field(gt=0, le=100)] | None = None
    hires: Hires | None = None
    response_format: Literal["b64_json"] = "b64_json"
    stream: bool = False
    previews: bool = False

    @pydantic.field_validator("loras")
    @classmethod
    def _once(cls, loras: list[LoraIn]) -> list[LoraIn]:
        if len({lora.id for lora in loras}) != len(loras):
            raise ValueError("name each LoRA once")
        return loras


class ImageOut(pydantic.BaseModel):
    """One generated picture.

    Attributes:
        b64_json: The PNG, base64-encoded.
        seed: The seed that makes it again.
    """

    b64_json: str
    # Within what a module's database stores.
    seed: Annotated[int, pydantic.Field(ge=0, lt=2**63)]


class ImageRecipe(pydantic.BaseModel):
    """What pictures were made with: an answer's, or a completed event's.

    Attributes:
        output_format: Always `png`.
        size: The size generated, `WxH`.
        steps: The sampling steps used.
        cfg_scale: The classifier-free guidance used.
        guidance: The guidance used, for a distilled model that takes it.
        strength: How far it moved from `init_image`, when one was sent.
        sampler: The sampling method used; None for the engine's own
            default for the model's architecture.
        scheduler: The sigma scheduler used; None as for `sampler`.
        model: The catalog model.
        variant: The catalog variant: with `model`, what makes the
            pictures again.
        loras: The LoRAs applied, and their strengths.
        notes: What the model gave up to make them, and what of the
            request was left out (`lora_tag_ignored`).
    """

    output_format: Literal["png"] = "png"
    # Modules read it as two numbers: a worker's says nothing else.
    size: Annotated[str, pydantic.StringConstraints(pattern=rf"^{_SIDES}$")]
    steps: int
    cfg_scale: float
    guidance: float | None = None
    strength: float | None = None
    sampler: str | None = None
    scheduler: str | None = None
    model: str
    variant: str
    loras: list[LoraIn] = []
    notes: list[Note] = []


class ImagesOut(ImageRecipe):
    """OpenAI image generation response, with what was used.

    Attributes:
        created: Unix time.
        data: The pictures, in order.
    """

    created: int
    data: list[ImageOut]


class ProviderIn(pydantic.BaseModel):
    """A cloud provider to add.

    Attributes:
        kind: What kind of API it is.
        name: Its name for people; the kind's name when unset.
        base_url: Up to and including the API version, e.g.
            `https://host/v1`, for `openai_compatible`; the address of its
            models service, e.g. `https://gpu.example.com:4101`, for a
            `bloom` worker. Only these two take one (the other kinds have
            their provider's). `https`, except on this machine or a
            private network; never link-local, multicast or reserved.
        api_key: Sent as a bearer token; never returned. A worker's
            `BLOOM_MODELS_TOKEN`.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    kind: state.Kind
    name: Annotated[str, pydantic.StringConstraints(max_length=60)] | None = (
        None
    )
    base_url: str | None = None
    api_key: pydantic.SecretStr | None = None


class ProviderUpdate(pydantic.BaseModel):
    """Changes to a provider; a new URL or key is tested before it is kept.

    Attributes:
        name: Its name for people.
        base_url: A new base URL (`openai_compatible` and `bloom` only).
            A provider with a key needs `api_key` in the same request: a
            key is only sent where it was entered for.
        api_key: A new key; an empty one removes it.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    name: (
        Annotated[str, pydantic.StringConstraints(min_length=1, max_length=60)]
        | None
    ) = None
    base_url: str | None = None
    api_key: pydantic.SecretStr | None = None


class RemoteModelOut(pydantic.BaseModel):
    """A model a provider offers, or could.

    Attributes:
        variant: What roles are bound to: `<provider>:<model>`.
        model: The provider's id for it; a worker's catalog variant id.
        name: Its name for people.
        capability: What it does: `chat`, or `image` for a worker's model.
        features: Declared abilities.
        context: Longest context, in tokens, if known.
        family: A worker's image model: the family whose LoRAs it takes.
        image: A worker's image model: what it can do, as its catalog
            declares it.
        exposed: Whether roles may be bound to it.
        roles: Roles bound to it.
        missing: Offered by a worker that, when last tested, no longer had
            it: a role bound to it fails until it is downloaded there again.
    """

    variant: str
    model: str
    name: str
    capability: catalog.Capability
    features: list[str]
    context: int | None
    family: str | None
    image: catalog.ImageDefaults | None
    exposed: bool
    roles: list[str]
    missing: bool


class ProviderOut(pydantic.BaseModel):
    """A cloud provider, without its key.

    Attributes:
        id: Stable id; the prefix of its models' variant ids.
        kind: What kind of API it is.
        name: Its name for people.
        base_url: Where requests go.
        host: The base URL's host.
        logo: A `BrandLogo` name, or `cloud` for a neutral mark.
        has_key: Whether it has an API key.
        private: Whether the URL is on this machine or a private network.
        status: `ok`, `key_rejected`, `unreachable` or, for a worker of
            another release, `incompatible`, as last learnt.
        status_detail: The provider's own words for a failure.
        checked_at: When the status was learnt.
        models: The models it offers to roles.
    """

    id: str
    kind: state.Kind
    name: str
    base_url: str
    host: str
    logo: str
    has_key: bool
    private: bool
    status: Literal["ok", "key_rejected", "unreachable", "incompatible"]
    status_detail: str | None
    checked_at: datetime.datetime | None
    models: list[RemoteModelOut]


class ProviderCheck(pydantic.BaseModel):
    """A provider after a test: it, and every model it lists.

    Attributes:
        provider: The provider, with its status.
        available: The models it lists now, those it offers included.
    """

    provider: ProviderOut
    available: list[RemoteModelOut]


class RemoteModelIn(pydantic.BaseModel):
    """One of a provider's models to offer to roles.

    Attributes:
        model: The provider's id for it.
        name: Its name for people; the id when unset.
        features: Its abilities: `tools`, `reasoning`, `vision`,
            `json_schema`.
        context: Longest context, in tokens, if known.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    model: Annotated[str, pydantic.StringConstraints(min_length=1)]
    name: str | None = None
    features: list[Literal["tools", "reasoning", "vision", "json_schema"]] = []
    context: pydantic.PositiveInt | None = None


class ProviderModelsIn(pydantic.BaseModel):
    """The models a provider offers to roles, replacing the list."""

    model_config = pydantic.ConfigDict(extra="forbid")

    models: list[RemoteModelIn]
