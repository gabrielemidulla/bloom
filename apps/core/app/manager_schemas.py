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
        component: The part of an image pipeline it is.
        hf_repo: Its own repository, when not the variant's.
        revision: Its own revision, with `hf_repo`.
    """

    path: str
    bytes: int
    sha256: str
    component: Literal["model", "diffusion_model", "llm", "vae"] | None = None
    hf_repo: str | None = None
    revision: str | None = None


class Source(pydantic.BaseModel):
    """A pinned Hugging Face revision a variant's files come from."""

    hf_repo: str
    revision: str
    files: list[SourceFile]


class Memory(pydantic.BaseModel):
    """Prior estimate of the memory a loaded variant needs, in MiB."""

    weights_mb: int
    per_1k_ctx_mb: float = 0
    overhead_mb: int = 0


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
    downloaded: bool
    missing_bytes: int
    fit: VariantFit


class ImageDefaults(pydantic.BaseModel):
    """What an image model draws when a request does not say.

    Attributes:
        size: Side of its native square, in pixels.
        steps: Sampling steps it was made for.
        cfg_scale: Guidance scale it was made for.
    """

    size: int
    steps: int
    cfg_scale: float = 1.0


class Maker(pydantic.BaseModel):
    """Who made a model, e.g. `alibaba`, "Alibaba"."""

    id: str
    name: str


class Model(pydantic.BaseModel):
    """A catalog entry.

    Attributes:
        maker: Who made it; unknown when unset.
        logo: The `BrandLogo` of `@bloom/ui` shown beside it.
        description: One clause for people choosing a model.
        details: The longer description.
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
    """An NVIDIA GPU."""

    index: int
    name: str
    total_mb: int
    free_mb: int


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
    tiers: list[manifest.Tier] = []


class PlanIn(_Request):
    """Slots to resolve, as a dry run."""

    slots: list[SlotIn]


class SlotPlan(pydantic.BaseModel):
    """How one slot resolves.

    Attributes:
        role: The slot's role.
        status: `ok`, or `unsatisfied` when nothing fits.
        source: `admin`, `binding`, `tier` or `default` (the system default
            role, which the slot then shares).
        model: Catalog model id.
        variant: Catalog variant id.
        external: Upstream base URL for an external role.
        device: Device it would load on, e.g. `cuda:0` or `cpu`.
        engine: Engine that runs it.
        downloaded: Whether every file is already in the store.
        download_bytes: Bytes still to download.
        memory_mb: Expected memory use on `device`.
        license: License of the model.
        dimensions: Embedding size, for embed slots.
        required: Copied from the slot.
        reason: A sentence for people: why this choice, or why none.
    """

    role: str
    status: Literal["ok", "unsatisfied"]
    source: Literal["admin", "binding", "tier", "default"] | None = None
    model: str | None = None
    variant: str | None = None
    external: str | None = None
    device: str | None = None
    engine: str | None = None
    downloaded: bool = False
    download_bytes: int = 0
    memory_mb: int | None = None
    license: License | None = None
    dimensions: int | None = None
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


class ExternalIn(_Request):
    """An OpenAI-compatible server to bind a role to.

    Attributes:
        base_url: Base URL up to and including `/v1`.
        model: Model name to send upstream.
        api_key: Bearer token, if the server needs one; never returned.
        dimensions: Embedding size, for embed roles.
    """

    base_url: str
    model: str
    api_key: str | None = None
    dimensions: int | None = None


class RoleIn(_Request):
    """A new binding for a role: one of `model`, `variant` or `external`.

    Attributes:
        model: Catalog model id; its best variant that fits is chosen.
        variant: Catalog variant id.
        external: Upstream server instead of a local model.
        capability: Required with `external`.
        keep_alive: Seconds the instance stays loaded when idle.
        origin: `admin` is always honoured; `auto` re-resolves when it stops
            fitting.
        acknowledge_reindex: Confirms rebinding an embedding role to another
            model, which makes existing vectors useless.
    """

    model: str | None = None
    variant: str | None = None
    external: ExternalIn | None = None
    capability: manifest.Capability | None = None
    keep_alive: int | None = None
    origin: Origin = "admin"
    acknowledge_reindex: bool = False


class ExternalOut(pydantic.BaseModel):
    """An external target, without its key."""

    base_url: str
    model: str
    has_api_key: bool


class BindingOut(pydantic.BaseModel):
    """A role's binding."""

    model: str | None
    variant: str | None
    external: ExternalOut | None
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


class PinIn(_Request):
    """Pin or unpin an instance."""

    pinned: bool = True


class StoredVariant(pydantic.BaseModel):
    """A variant with files in the store."""

    model: str
    variant: str
    bytes: int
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


def body(request: pydantic.BaseModel) -> dict[str, Any]:
    """Returns a request as the model manager expects it: only fields set."""
    return request.model_dump(mode="json", exclude_unset=True)
