"""The model manager's request and response bodies, as core serves them.

These mirror `apps/models/openapi.json` field for field, so the dashboard
gets typed models endpoints from core's own schema. Requests are validated
loosely here: the model manager has the last word and its problems are
passed through. Only `Device`, which core already uses for paired devices,
is renamed (`ComputeDevice`).
"""

import datetime
from typing import Annotated, Any, Literal

import pydantic

from app import manifest

DeviceKind = Literal["cuda", "metal", "cpu"]
Origin = Literal["admin", "auto"]


class _Request(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid")


class License(pydantic.BaseModel):
    """License terms of a model, shown before download."""

    spdx: str
    commercial: bool
    gated: bool = False


class SourceFile(pydantic.BaseModel):
    """One file of a variant.

    Attributes:
        component: The part of an image pipeline it is, or `mmproj`: a
            chat model's vision projector.
        hf_repo: Its own repository, when not the variant's.
        revision: Its own revision, with `hf_repo`.
    """

    path: str
    bytes: int
    sha256: str
    component: (
        Literal[
            "model",
            "diffusion_model",
            "llm",
            "clip_l",
            "clip_g",
            "t5xxl",
            "vae",
            "mmproj",
        ]
        | None
    ) = None
    hf_repo: str | None = None
    revision: str | None = None


class Source(pydantic.BaseModel):
    """A pinned Hugging Face revision a variant's files come from.

    A checkpoint added from the library names none: its file came from
    its own source (`Model.origin`).
    """

    hf_repo: str | None = None
    revision: str | None = None
    files: list[SourceFile]


class Experts(pydantic.BaseModel):
    """Expert layers of a mixture of experts that may run from RAM."""

    layers: int
    layer_mb: int


class Memory(pydantic.BaseModel):
    """Prior estimate of the memory a loaded variant needs, in MiB.

    Attributes:
        ram_mb: RAM it holds beside a GPU besides its prompt cache,
            projector and experts.
    """

    weights_mb: int
    per_1k_ctx_mb: float = 0
    overhead_mb: int = 0
    min_mb: int | None = None
    one_piece: bool = False
    ref_first_mb: int = 0
    ref_mb: int = 0
    experts: Experts | None = None
    ram_mb: int | None = None
    min_ram_mb: int | None = None
    encoder_in_ram: bool = False


class VariantFit(pydantic.BaseModel):
    """How a variant fits this machine when nothing else is loaded.

    Attributes:
        kind: `gpu`, `cpu`, or `none` when it fits no device.
        device: The device it would load on, e.g. `cuda:0`.
        memory_mb: Memory it is expected to need there (on the closest
            device when it fits none).
        reason: A sentence for people.
    """

    kind: Literal["gpu", "cpu", "none"]
    device: str | None
    memory_mb: int | None
    reason: str


class Variant(pydantic.BaseModel):
    """One runnable form of a model (a quantization, a file format).

    Attributes:
        context: The context window it always runs with, in tokens.
        kv_cache: The type its KV cache is quantized to.
        downloaded: Whether all its files are in the store.
        missing_bytes: Bytes still to fetch; what is on disk does not count.
        fit: How it fits this machine.
    """

    id: str
    engine: Literal["llamacpp", "speech", "sdcpp"]
    source: Source
    memory: Memory
    devices: list[DeviceKind]
    quality: int
    context: int | None = None
    kv_cache: Literal["q4_0"] | None = None
    downloaded: bool
    missing_bytes: int
    fit: VariantFit


class ImageDefaults(pydantic.BaseModel):
    """What an image model can do, and what a request that does not say gets.

    A setting it does not declare is fixed; every model takes a seed.

    Attributes:
        size: Side of its native square, in pixels.
        steps: Sampling steps; `max_steps` the most worth asking for.
        cfg_scale: Classifier-free guidance; `max_cfg_scale` the most.
        guidance: The guidance a distilled model takes as an input;
            `max_guidance` the most.
        negative_prompt: Whether a negative prompt does something.
        samplers: Sampling methods a request may choose; `sampler` the
            default.
        schedulers: Sigma schedulers a request may choose; `scheduler` the
            default.
        init_image: Whether it starts from a picture.
        strength: How far it moves from that picture when not asked.
        mask: Whether it repaints only a masked part of that picture.
        ref_images: How many reference pictures it takes.
    """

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
    mask: bool = False
    ref_images: int = 0


class Sampler(pydantic.BaseModel):
    """Sampling settings, as llama-server's chat completions take them."""

    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    presence_penalty: float | None = None
    repeat_penalty: float | None = None


class Sampling(pydantic.BaseModel):
    """What a chat model samples with when a request does not say."""

    thinking: Sampler
    non_thinking: Sampler


class Maker(pydantic.BaseModel):
    """Who made a model, e.g. `alibaba`, "Alibaba"."""

    id: str
    name: str


class ModelOrigin(pydantic.BaseModel):
    """Where a checkpoint added from the library came from.

    Attributes:
        source: `civitai` or `hf`.
        url: Its page there, for people.
        entry: Its library entry, which deleting it deletes.
    """

    source: Literal["civitai", "hf"]
    url: str
    entry: str


class Model(pydantic.BaseModel):
    """A catalog entry.

    Attributes:
        maker: Who made it; unknown when unset.
        logo: The mark `ModelMark` shows beside it; `huggingface`
            for an open-weight model whose maker has none.
        description: One clause for people choosing a model.
        details: The longer description.
        family: An image model's family, as LoRAs are made for it.
        sampling: Sampling for what a request does not set.
        origin: Where a checkpoint added from the library came from;
            unset for the catalog's own models.
    """

    id: str
    name: str
    maker: Maker | None = None
    logo: str = "huggingface"
    capability: manifest.Capability
    features: list[str] = []
    license: License
    context_max: int | None = None
    dimensions: int | None = None
    image: ImageDefaults | None = None
    family: str | None = None
    description: str
    details: str | None = None
    sampling: Sampling | None = None
    variants: list[Variant]
    origin: ModelOrigin | None = None


class RoleDefault(pydantic.BaseModel):
    """How a system role picks its model when nobody has bound it."""

    capability: manifest.Capability
    features: list[str] = []
    tiers: list[manifest.Tier]


class CatalogOut(pydantic.BaseModel):
    """The catalog; each variant says whether it is downloaded.

    Attributes:
        api: The version of the model manager's API, which another Bloom
            checks before it draws through this one as its worker.
        models: Every catalog model.
        roles: How each system role picks a model when unbound.
    """

    api: int
    models: list[Model]
    roles: dict[str, RoleDefault]


class Gpu(pydantic.BaseModel):
    """An NVIDIA GPU.

    Attributes:
        reserved_mb: Memory its driver keeps for itself.
    """

    index: int
    name: str
    total_mb: int
    free_mb: int
    reserved_mb: int = 0


class ComputeDevice(pydantic.BaseModel):
    """A device the model manager places instances on.

    Attributes:
        id: `cuda:<index>`, `metal` or `cpu`.
        kind: `cuda`, `metal` or `cpu`.
        total_mb: Total memory of the device.
        budget_mb: What Bloom may use of it.
    """

    id: str
    kind: str
    total_mb: int
    budget_mb: int


class Hardware(pydantic.BaseModel):
    """What this machine offers.

    Attributes:
        cpu_name: CPU model name, if the OS says.
        cpu_count: Logical CPUs (threads) available.
    """

    platform: str
    cpu_name: str | None
    cpu_count: int
    ram_total_mb: int
    ram_available_mb: int
    gpus: list[Gpu]
    metal: bool
    overridden: bool
    devices: list[ComputeDevice]


class SlotIn(_Request):
    """A model slot to resolve: a module's or a system role's."""

    role: str
    capability: manifest.Capability
    features: list[str] = []
    required: bool = True
    local_only: bool = False
    tiers: list[manifest.Tier] = []


class PlanIn(_Request):
    """Slots to resolve, as a dry run."""

    slots: list[SlotIn]


ProviderKind = Literal[
    "openai", "gemini", "openrouter", "anthropic", "openai_compatible", "bloom"
]


class Remote(pydantic.BaseModel):
    """A provider's model: what it is sent leaves this machine.

    Attributes:
        provider: The provider's id.
        provider_name: Its name for people.
        kind: Its kind; `bloom` for a worker.
        model: The provider's id for the model.
        name: The model's name for people.
        host: Where requests go.
        logo: A maker mark of `ModelMark`, or `cloud` for a letter.
        capability: What it does: `chat`, or `image` for a worker's model.
        features: Its declared abilities.
        context: Its context window, in tokens, if known.
        family: A worker's image model: the family whose LoRAs it takes.
        image: A worker's image model: what it can do.
    """

    provider: str
    provider_name: str
    kind: ProviderKind
    model: str
    name: str
    host: str
    logo: str
    capability: manifest.Capability = "chat"
    features: list[str]
    context: int | None = None
    family: str | None = None
    image: ImageDefaults | None = None


class SlotPlan(pydantic.BaseModel):
    """How one slot resolves.

    Attributes:
        role: The slot's role.
        status: `ok`, or `unsatisfied` when nothing fits.
        source: `admin`, `binding`, `tier` or `default` (the system default
            role, which the slot then shares).
        model: Catalog model id.
        variant: Catalog variant id, or `<provider>:<model>`.
        remote: The cloud provider's model, when one answers.
        device: Device it would load on, e.g. `cuda:0` or `cpu`.
        engine: Engine that runs it.
        downloaded: Whether every file is already in the store.
        download_bytes: Bytes still to download.
        memory_mb: Expected memory use on `device`.
        license: License of the model.
        dimensions: Embedding size, for embed slots.
        context: The context window it runs with, in tokens, if known.
        required: Copied from the slot.
        reason: A sentence for people: why this choice, or why none.
    """

    role: str
    status: Literal["ok", "unsatisfied"]
    source: Literal["admin", "binding", "tier", "default"] | None = None
    model: str | None = None
    variant: str | None = None
    remote: Remote | None = None
    device: str | None = None
    engine: str | None = None
    downloaded: bool = False
    download_bytes: int = 0
    memory_mb: int | None = None
    license: License | None = None
    dimensions: int | None = None
    context: int | None = None
    required: bool = True
    reason: str


class PlanOut(pydantic.BaseModel):
    """What would run, where, and what must be downloaded first."""

    slots: list[SlotPlan]
    download_bytes: int
    satisfied: bool


class DownloadIn(_Request):
    """Which variant to download."""

    variant: str


class Download(pydantic.BaseModel):
    """A download of one variant."""

    id: str
    model: str
    variant: str
    status: Literal["running", "completed", "failed", "cancelled"]
    bytes_total: int
    bytes_done: int
    error: str | None = None
    started_at: datetime.datetime
    finished_at: datetime.datetime | None = None


class RoleIn(_Request):
    """A new binding for a role: `model` or `variant`.

    Attributes:
        model: Catalog model id; its best variant that fits is chosen.
        variant: Catalog variant id, or a cloud provider's model as
            `<provider>:<model>` (an admin's choice only).
        keep_alive: Seconds the instance stays loaded when idle.
        origin: `admin` is always honoured; `auto` re-resolves when it stops
            fitting.
        acknowledge_reindex: Confirms rebinding an embedding role to another
            model, which makes existing vectors useless.
    """

    model: str | None = None
    variant: str | None = None
    keep_alive: int | None = None
    origin: Origin = "admin"
    acknowledge_reindex: bool = False


class BindingOut(pydantic.BaseModel):
    """A role's binding."""

    model: str | None
    variant: str | None
    remote: Remote | None
    dimensions: int | None
    keep_alive: int | None
    origin: Origin
    updated_at: datetime.datetime


class RoleOut(pydantic.BaseModel):
    """A role: its binding, if any, and how it resolves on this machine."""

    role: str
    capability: manifest.Capability
    system: bool
    binding: BindingOut | None
    plan: SlotPlan


class Note(pydantic.BaseModel):
    """Something a model gave up to run, or why it loads, for people.

    Attributes:
        code: `shared`, `cpu`, `tiled`; while it loads, `reloaded` or
            `restarted` (see the model manager's `Note`).
        message: A sentence saying what and why.
    """

    code: str
    message: str


class Loaded(pydantic.BaseModel):
    """A loaded (or loading) instance."""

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


class PinIn(_Request):
    """Pin or unpin an instance."""

    pinned: bool = True


class StoredVariant(pydantic.BaseModel):
    """A variant with files in the store."""

    model: str
    variant: str
    bytes: int
    frees_bytes: int
    complete: bool
    roles: list[str]
    reclaimable: bool


class StorageOut(pydantic.BaseModel):
    """Disk usage of the model store."""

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


class ProviderIn(_Request):
    """A provider to add; it is tested before it is saved.

    Attributes:
        kind: What kind of API it is; `bloom` for a worker.
        name: Its name for people; the kind's name when unset.
        base_url: Up to and including the API version, required for
            `openai_compatible`; a worker's models service, e.g.
            `https://gpu.example.com:4101`, required for `bloom`. `https`,
            except on this machine or a private network.
        api_key: Sent as a bearer token; never returned. A worker's
            `BLOOM_MODELS_TOKEN`.
    """

    kind: ProviderKind
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None


class ProviderUpdate(_Request):
    """Changes to a provider; a new URL or key is tested before it is kept.

    Attributes:
        name: Its name for people.
        base_url: A new base URL (`openai_compatible` and `bloom` only).
        api_key: A new key; an empty one removes it.
    """

    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None


class RemoteModelOut(pydantic.BaseModel):
    """A model a provider offers to roles, or could.

    Attributes:
        variant: What roles are bound to: `<provider>:<model>`.
        model: The provider's id for it; a worker's catalog variant id.
        name: Its name for people.
        capability: What it does: `chat`, or `image` for a worker's model.
        features: Declared abilities.
        context: Longest context, in tokens, if known.
        family: A worker's image model: the family whose LoRAs it takes.
        image: A worker's image model: what it can do.
        exposed: Whether roles may be bound to it.
        roles: Roles bound to it.
        missing: Offered by a worker that, when last tested, no longer had
            it.
    """

    variant: str
    model: str
    name: str
    capability: manifest.Capability
    features: list[str]
    context: int | None
    family: str | None
    image: ImageDefaults | None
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
        logo: A maker mark of `ModelMark`, or `cloud` for a letter.
        has_key: Whether it has an API key.
        private: Whether the URL is on this machine or a private network.
        status: `ok`, `key_rejected`, `unreachable` or, for a worker of
            another release, `incompatible`, as last learnt.
        status_detail: The provider's own words for a failure.
        checked_at: When the status was learnt.
        models: The models it offers to roles.
    """

    id: str
    kind: ProviderKind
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
    """A provider after a test: it, and every model it lists now."""

    provider: ProviderOut
    available: list[RemoteModelOut]


class RemoteModelIn(_Request):
    """One of a provider's models to offer to roles.

    Attributes:
        model: The provider's id for it.
        name: Its name for people; the id when unset.
        features: Its abilities: `tools`, `reasoning`, `vision`,
            `json_schema`.
        context: Longest context, in tokens, if known.
    """

    model: str
    name: str | None = None
    features: list[Literal["tools", "reasoning", "vision", "json_schema"]] = []
    context: int | None = None


class ProviderModelsIn(_Request):
    """The models a provider offers to roles, replacing the list."""

    models: list[RemoteModelIn]


LibrarySource = Literal["civitai", "hf"]
LibraryKind = Literal["lora", "checkpoint"]


class LibrarySearch(_Request):
    """What to search for; every filter only narrows what the admin allows.

    Attributes:
        source: Where to search.
        q: Words to look for.
        family: Only what was made for this family.
        sort: The order: most `downloads` or `likes`, `trending`, `newest`
            or, on Hugging Face only, last `updated`.
        period: On Civitai only, the time `downloads`, `likes` and
            `trending` count over.
        tag: Only what has this tag at the source.
        creator: Only what this account at the source made.
        lora_type: On Civitai only, one kind of LoRA.
        cursor: The `next` of the page before.
        kind: What to find: `lora`, or `checkpoint` (Civitai only).
        rating: On Civitai only, only these levels (`pg13` brings PG),
            each at most the admin's ceiling; all it allows when unset.
    """

    source: LibrarySource = "civitai"
    q: Annotated[str | None, pydantic.Field(max_length=100)] = None
    family: Annotated[str | None, pydantic.Field(max_length=64)] = None
    sort: Literal["downloads", "likes", "trending", "newest", "updated"] = (
        "downloads"
    )
    period: Literal["all", "year", "month", "week", "day"] = "all"
    tag: Annotated[
        str | None, pydantic.Field(max_length=64, pattern=r"^\w[\w .-]*$")
    ] = None
    creator: Annotated[
        str | None, pydantic.Field(max_length=64, pattern=r"^[\w.-]+$")
    ] = None
    lora_type: Literal["lora", "locon", "dora"] | None = None
    cursor: Annotated[str | None, pydantic.Field(max_length=400)] = None
    kind: LibraryKind = "lora"
    rating: Annotated[
        list[Literal["pg13", "r", "x", "xxx"]] | None,
        pydantic.Field(min_length=1, max_length=4),
    ] = None


class LibraryLicense(pydantic.BaseModel):
    """A file's licence, in words.

    Attributes:
        terms: What its creator allows, one sentence each.
        base: The licence of each model of its family it runs on.
        spdx: The licence's id, where the source names one.
    """

    terms: list[str] = []
    base: list[str] = []
    spdx: str | None = None


class LibraryRefusal(pydantic.BaseModel):
    """Why Bloom cannot add a file: a stable `code`, and what to do."""

    code: str
    detail: str


class LibraryCard(pydantic.BaseModel):
    """One search result.

    Attributes:
        kind: `lora` or `checkpoint`.
        id: Its version's id at the source.
        url: Its page at the source, for people.
        family: The family it was made for, as the source says.
        bytes: Its size, where the source says it.
        nsfw_level: Its mature-content bits (1 PG, 2 PG-13, 4 R, 8 X).
        thumbnail: A picture of it, for `GET /models/library/thumbnails`.
        blurred: Whether that picture comes blurred.
        trained_words: Words that call it up in a prompt.
        added: The entry it already is, if added.
        downloads: How often it was downloaded: ever on Civitai, in the
            last 30 days on Hugging Face.
        likes: Its likes: thumbs up on Civitai, likes on Hugging Face.
        updated_at: When it last changed: its version's publication on
            Civitai, its last commit on Hugging Face.
    """

    source: LibrarySource
    kind: LibraryKind = "lora"
    id: str
    name: str
    creator: str | None = None
    url: str
    family: str | None = None
    family_name: str | None = None
    bytes: int | None = None
    nsfw_level: int = 1
    thumbnail: str | None = None
    blurred: bool = False
    trained_words: list[str] = []
    added: str | None = None
    downloads: int | None = None
    likes: int | None = None
    updated_at: datetime.datetime | None = None


class LibraryPage(pydantic.BaseModel):
    """A page of search results; `next` is the next page's cursor."""

    items: list[LibraryCard]
    next: str | None = None


class LibraryOffer(LibraryCard):
    """What a person is shown before anything downloads.

    Attributes:
        trained_on: The model it was trained on, as the source names it.
        refusal: Why Bloom cannot add it, if it cannot.
        image: For a checkpoint, how it would draw when a request does not
            say.
        vae_bytes: For an SDXL checkpoint, the shared VAE that adding it
            downloads too, when it is not on disk yet.
    """

    version: str | None = None
    trained_on: str | None = None
    file: str | None = None
    license: LibraryLicense = LibraryLicense()
    disk_free_bytes: int | None = None
    disk_free_after_bytes: int | None = None
    refusal: LibraryRefusal | None = None
    unchecked: str | None = None
    image: ImageDefaults | None = None
    vae_bytes: int | None = None


class LibraryOrigin(pydantic.BaseModel):
    """Where an entry came from."""

    source: LibrarySource
    id: str
    url: str
    download: str


class LibraryEntryOut(pydantic.BaseModel):
    """A LoRA or checkpoint in the library.

    Attributes:
        id: Its id, which requests and Load LoRA nodes name; a
            checkpoint's catalog model and variant have it too.
        family: The family its layers say it was made for.
        covers: The parts of a model it changes: `model`, `text_encoder`.
        in_use: Whether a picture is being drawn with it now; for a
            checkpoint, also whether a role is assigned to it or it is
            loaded.
        trained_on: The base model its source names.
        own_vae: For an SDXL checkpoint, whether it draws with its own VAE.
        learned_mb: For a checkpoint, the most it held on a GPU over its
            first pictures at a full grant.
        learned_pictures: How many of those pictures were measured.
    """

    id: str
    kind: LibraryKind = "lora"
    name: str
    creator: str | None = None
    origin: LibraryOrigin
    sha256: str
    bytes: int
    format: Literal["safetensors", "gguf"] = "safetensors"
    family: str
    license: LibraryLicense = LibraryLicense()
    nsfw_level: int = 1
    covers: list[Literal["model", "text_encoder"]] = ["model"]
    trained_words: list[str] = []
    added_at: datetime.datetime
    trained_on: str | None = None
    own_vae: bool = False
    learned_mb: int | None = None
    learned_pictures: int = 0
    family_name: str
    in_use: bool


class LibraryImport(pydantic.BaseModel):
    """An import of one file, and how far it is."""

    id: str
    source: LibrarySource
    kind: LibraryKind = "lora"
    version: str
    entry: str
    name: str
    status: Literal["running", "completed", "failed"]
    stage: Literal["downloading", "checking"] = "downloading"
    bytes_total: int
    bytes_done: int = 0
    error: LibraryRefusal | None = None
    started_at: datetime.datetime
    finished_at: datetime.datetime | None = None


class LibraryImportIn(_Request):
    """What to add: a version's id at its source.

    Attributes:
        own_vae: For an SDXL checkpoint, draw with the VAE in its file
            rather than the shared one; ignored for anything else.
    """

    source: LibrarySource
    id: str
    own_vae: bool = False


class LibraryFamily(pydantic.BaseModel):
    """A model family, and whether Bloom takes its LoRAs and checkpoints."""

    id: str
    name: str
    loras: bool
    why_not: str | None = None
    checkpoints: bool = False
    why_no_checkpoints: str | None = None
    models: list[str] = []
    logo: str | None = None


LibraryLevel = Literal["pg13", "r", "x", "xxx"]


class LibrarySettingsOut(pydantic.BaseModel):
    """The library's settings, which keys are set, and the families."""

    max_level: LibraryLevel = "pg13"
    allow_real_people: bool = False
    civitai_key: bool
    hf_token: bool
    families: list[LibraryFamily]


class LibrarySettingsIn(_Request):
    """A change to the library's settings; what is left out stays.

    Attributes:
        civitai_key: A Civitai API key; empty removes it.
        hf_token: A Hugging Face read token; empty removes it.
    """

    max_level: LibraryLevel | None = None
    allow_real_people: bool | None = None
    civitai_key: str | None = None
    hf_token: str | None = None


def body(request: pydantic.BaseModel) -> dict[str, Any]:
    """Returns a request as the model manager expects it: only fields set."""
    return request.model_dump(mode="json", exclude_unset=True)
