"""Request and response bodies of the API."""

import datetime
from typing import Annotated, Any, Literal, Self

import pydantic

from app import catalog
from app import resolve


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
        models: Every catalog model.
        roles: How each system role picks a model when unbound.
    """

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


class ExternalIn(pydantic.BaseModel):
    """An OpenAI-compatible server to bind a role to.

    Attributes:
        base_url: Base URL up to and including `/v1`.
        model: Model name to send upstream.
        api_key: Bearer token, if the server needs one; never returned.
        dimensions: Embedding size, for embed roles.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    base_url: pydantic.HttpUrl
    model: str
    api_key: pydantic.SecretStr | None = None
    dimensions: pydantic.PositiveInt | None = None


class RoleIn(pydantic.BaseModel):
    """A new binding for a role.

    Give `variant` (a catalog variant), `model` (its best variant that fits
    this machine is chosen), or `external` with `capability`.

    Attributes:
        model: Catalog model id.
        variant: Catalog variant id.
        external: Upstream server instead of a local model.
        capability: Required with `external`; derived from the catalog
            otherwise.
        keep_alive: Seconds the instance stays loaded when idle.
        origin: `admin` (default) is always honoured; `auto` records a
            resolution's choice, which re-resolves when it stops fitting.
        acknowledge_reindex: Confirms rebinding an embedding role to another
            model, which makes existing vectors useless.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    model: str | None = None
    variant: str | None = None
    external: ExternalIn | None = None
    capability: catalog.Capability | None = None
    keep_alive: pydantic.NonNegativeInt | None = None
    origin: Literal["admin", "auto"] = "admin"
    acknowledge_reindex: bool = False

    @pydantic.model_validator(mode="after")
    def _one_target(self) -> Self:
        local = self.model is not None or self.variant is not None
        if local == (self.external is not None):
            raise ValueError("give `model`/`variant` or `external`, not both")
        if self.external is not None and self.capability is None:
            raise ValueError("`capability` is required with `external`")
        return self


class ExternalOut(pydantic.BaseModel):
    """An external target, without its key."""

    base_url: str
    model: str
    has_api_key: bool


class BindingOut(pydantic.BaseModel):
    """A role's binding as returned by the API.

    Attributes:
        model: Catalog model id (local roles).
        variant: Catalog variant id (local roles).
        external: Upstream server (external roles).
        dimensions: Embedding size (embed roles).
        keep_alive: Seconds the instance stays loaded when idle.
        origin: `admin` or `auto`.
        updated_at: When it last changed.
    """

    model: str | None
    variant: str | None
    external: ExternalOut | None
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


class Loaded(pydantic.BaseModel):
    """A loaded (or loading) instance.

    Attributes:
        id: Instance id: the variant id, or `external-<role>`.
        model: Catalog model id.
        variant: Catalog variant id.
        engine: Engine running it.
        device: Device it runs on.
        state: `loading`, `ready` or `stopping`.
        estimate_mb: Memory expected before loading.
        measured_mb: Memory measured after loading.
        reserved_mb: Memory held in the ledger.
        pinned: Never unloaded automatically.
        busy: Requests in flight.
        keep_alive: Seconds it stays loaded when idle.
        unloads_in: Seconds until the keep-alive unloads it, if idle.
        loaded_at: When it became ready.
        roles: Roles bound to it.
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
        complete: Whether every file is present.
        roles: Roles bound to it.
        reclaimable: Whether `POST /storage/reclaim` would delete it: it is
            neither bound, loaded nor being downloaded.
    """

    model: str
    variant: str
    bytes: int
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
        response_format: Only `b64_json`: Bloom keeps no pictures.
        stream: Answer with server-sent events: `image_generation.progress`
            while it works, one `image_generation.completed` per picture,
            or an `error`.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    model: str
    prompt: Annotated[str, pydantic.StringConstraints(min_length=1)]
    n: Annotated[int, pydantic.Field(ge=1, le=4)] = 1
    size: Annotated[
        str, pydantic.StringConstraints(pattern=r"^(auto|\d{2,4}x\d{2,4})$")
    ] = "auto"
    seed: Annotated[int, pydantic.Field(ge=0, lt=2**31)] | None = None
    steps: Annotated[int, pydantic.Field(ge=1, le=100)] | None = None
    response_format: Literal["b64_json"] = "b64_json"
    stream: bool = False


class ImageOut(pydantic.BaseModel):
    """One generated picture.

    Attributes:
        b64_json: The PNG, base64-encoded.
        seed: The seed that makes it again.
    """

    b64_json: str
    seed: int


class ImagesOut(pydantic.BaseModel):
    """OpenAI image generation response, with what was used.

    Attributes:
        created: Unix time.
        data: The pictures, in order.
        output_format: Always `png`.
        size: The size generated, `WxH`.
        steps: The sampling steps used.
        model: The catalog model, or the external server's model name.
    """

    created: int
    data: list[ImageOut]
    output_format: Literal["png"] = "png"
    size: str
    steps: int
    model: str
