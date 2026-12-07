"""The model manager's request and response bodies, as core serves them.

These mirror `apps/models/openapi.json` field for field, so the dashboard
gets typed models endpoints from core's own schema. Requests are validated
loosely here: the model manager has the last word and its problems are
passed through. Only `Device`, which core already uses for paired devices,
is renamed (`ComputeDevice`).
"""

import datetime
from typing import Any, Literal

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
    """A pinned Hugging Face revision a variant's files come from."""

    hf_repo: str
    revision: str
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


class Model(pydantic.BaseModel):
    """A catalog entry.

    Attributes:
        maker: Who made it; unknown when unset.
        logo: The mark `ModelMark` shows beside it; `huggingface`
            for an open-weight model whose maker has none.
        description: One clause for people choosing a model.
        details: The longer description.
        sampling: Sampling for what a request does not set.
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
    description: str
    details: str | None = None
    sampling: Sampling | None = None
    variants: list[Variant]


class RoleDefault(pydantic.BaseModel):
    """How a system role picks its model when nobody has bound it."""

    capability: manifest.Capability
    features: list[str] = []
    tiers: list[manifest.Tier]


class CatalogOut(pydantic.BaseModel):
    """The catalog; each variant says whether it is downloaded.

    Attributes:
        models: Every catalog model.
        roles: How each system role picks a model when unbound.
    """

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
    "openai", "gemini", "openrouter", "anthropic", "openai_compatible"
]


class Remote(pydantic.BaseModel):
    """A cloud provider's model: what it is sent leaves this machine.

    Attributes:
        provider: The provider's id.
        provider_name: Its name for people.
        kind: Its kind.
        model: The provider's id for the model.
        name: The model's name for people.
        host: Where requests go.
        logo: A maker mark of `ModelMark`, or `cloud` for a letter.
        features: Its declared abilities.
        context: Its context window, in tokens, if known.
    """

    provider: str
    provider_name: str
    kind: ProviderKind
    model: str
    name: str
    host: str
    logo: str
    features: list[str]
    context: int | None = None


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
    """A cloud provider to add; it is tested before it is saved.

    Attributes:
        kind: What kind of API it is.
        name: Its name for people; the kind's name when unset.
        base_url: Up to and including the API version; required for
            `openai_compatible`. `https`, except on this machine or a private
            network.
        api_key: Sent as a bearer token; never returned.
    """

    kind: ProviderKind
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None


class ProviderUpdate(_Request):
    """Changes to a provider; a new URL or key is tested before it is kept.

    Attributes:
        name: Its name for people.
        base_url: A new base URL (`openai_compatible` only).
        api_key: A new key; an empty one removes it.
    """

    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None


class RemoteModelOut(pydantic.BaseModel):
    """A model a provider offers to roles, or could.

    Attributes:
        variant: What roles are bound to: `<provider>:<model>`.
        model: The provider's id for it.
        name: Its name for people.
        features: Declared abilities.
        context: Longest context, in tokens, if known.
        exposed: Whether roles may be bound to it.
        roles: Roles bound to it.
    """

    variant: str
    model: str
    name: str
    features: list[str]
    context: int | None
    exposed: bool
    roles: list[str]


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
        status: `ok`, `key_rejected` or `unreachable`, as last learnt.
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
    status: Literal["ok", "key_rejected", "unreachable"]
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


def body(request: pydantic.BaseModel) -> dict[str, Any]:
    """Returns a request as the model manager expects it: only fields set."""
    return request.model_dump(mode="json", exclude_unset=True)
