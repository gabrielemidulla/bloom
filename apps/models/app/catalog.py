"""The model catalog: what can be downloaded and how to run it.

The catalog is a directory of YAML files. A file may hold `models` (catalog
entries) and `roles` (how system roles pick a model on a given machine):

    models:
      - id: qwen3.5-0.8b
        capability: chat
        ...
    roles:
      chat.default:
        capability: chat
        tiers: [{device: cpu, model: qwen3.5-0.8b}]
"""

import contextlib
import enum
import math
import pathlib
from typing import Annotated, Literal, Self

import pydantic
import yaml

Id = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]*$")
]
RoleName = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z][a-z0-9-]*\.[a-z0-9_-]+$")
]
Sha256 = Annotated[str, pydantic.StringConstraints(pattern=r"^[0-9a-f]{64}$")]
HfRepo = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[\w.-]+/[\w.-]+$")
]
Revision = Annotated[str, pydantic.StringConstraints(pattern=r"^[0-9a-f]{40}$")]


class Capability(enum.StrEnum):
    """What a model does."""

    CHAT = "chat"
    EMBED = "embed"
    STT = "stt"
    TTS = "tts"
    IMAGE = "image"


class DeviceKind(enum.StrEnum):
    """Kinds of device a variant can run on."""

    CUDA = "cuda"
    METAL = "metal"
    CPU = "cpu"


class _Strict(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid", frozen=True)


class License(_Strict):
    """License terms of a model, shown before download.

    Attributes:
        spdx: SPDX identifier, or `LicenseRef-<name>` for custom licenses.
        commercial: Whether commercial use is allowed.
        gated: Whether the repository needs an accepted agreement and token.
    """

    spdx: str
    commercial: bool
    gated: bool = False


class SourceFile(_Strict):
    """One file of a variant, verified by hash after download.

    Attributes:
        path: Path in the repository.
        bytes: Size.
        sha256: Hash.
        component: For an image model, the part of its pipeline the file
            is: the whole checkpoint (`model`) or one of its parts, the
            diffusion model, a text encoder (`llm`, `clip_l`, `clip_g`,
            `t5xxl`) or the `vae`. For a
            `llamacpp` model, `mmproj` marks its vision projector; its
            other files are the model, in one file or several shards.
        hf_repo: The repository, when not the variant's: an image model's
            text encoder or VAE often comes from another one.
        revision: The commit of `hf_repo`; given with it.
    """

    path: str
    bytes: pydantic.PositiveInt
    sha256: Sha256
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
    hf_repo: HfRepo | None = None
    revision: Revision | None = None

    @pydantic.field_validator("path")
    @classmethod
    def _relative(cls, path: str) -> str:
        if path.startswith("/") or ".." in pathlib.PurePosixPath(path).parts:
            raise ValueError("must be a relative path inside the repository")
        return path

    @pydantic.model_validator(mode="after")
    def _repo_with_revision(self) -> Self:
        if (self.hf_repo is None) != (self.revision is None):
            raise ValueError("give `hf_repo` and `revision` together")
        return self


class Source(_Strict):
    """Where a variant's files come from: a pinned Hugging Face revision.

    A model added from the library (`Model.origin`) names none: its file
    came from its source through the library, and only a shared file it
    takes from the catalog (an SDXL VAE) names its own.
    """

    hf_repo: HfRepo | None = None
    revision: Revision | None = None
    files: Annotated[list[SourceFile], pydantic.Field(min_length=1)]

    @pydantic.model_validator(mode="after")
    def _repo_with_revision(self) -> Self:
        if (self.hf_repo is None) != (self.revision is None):
            raise ValueError("give `hf_repo` and `revision` together")
        return self


class Experts(_Strict):
    """The expert layers of a mixture-of-experts model a GPU may hand off.

    Attributes:
        layers: How many layers' experts may run from RAM instead.
        layer_mb: What one layer's experts take on the GPU.
    """

    layers: pydantic.PositiveInt
    layer_mb: pydantic.PositiveInt


class Memory(_Strict):
    """Prior estimate of the memory a loaded variant needs, in MiB.

    Total = weights + per_1k_ctx * context / 1000 + overhead: what a
    request at the native size holds at its peak at full speed and quality,
    its want. What llama-server holds after a load replaces it on the next,
    within bounds; other engines' memory after a load is less than a
    request needs, so they keep it.

    Attributes:
        weights_mb: The weights.
        per_1k_ctx_mb: Grows with the context, per 1000 tokens.
        overhead_mb: Compute buffers and the engine's own.
        min_mb: `sdcpp` only: the least it runs in on a GPU, more slowly;
            absent when it cannot run in less than its want.
        one_piece: `sdcpp` only: whether `overhead_mb` was measured for a
            picture decoded in one piece. Only then is one granted its want
            decoded in one piece; otherwise always in tiles.
        ref_first_mb: `sdcpp` only: what the first reference picture adds
            to `min_mb`, where it needs more than a picture without one.
        ref_mb: `sdcpp` only: what each reference picture past the first
            adds to `min_mb`, for a request that sends them: each adds its
            own tokens to what the model attends to.
        experts: `llamacpp` only: expert layers that may run from RAM, so
            that on a GPU it runs, more slowly, in its total less theirs.
        ram_mb: The RAM it holds next to a GPU, where the engine's default
            is too small: for `llamacpp`, besides its prompt cache, its
            projector and its experts (the process and the tensors it
            keeps in RAM); for `sdcpp`, granted all it wants.
        min_ram_mb: `sdcpp` only: the RAM it holds granted `min_mb`, when
            its budget leaves most of its weights in RAM; granted more, it
            is reserved on a straight line from this to `ram_mb` at its
            want (`ledger.Need.min_ram_mb`).
        encoder_in_ram: `sdcpp` only: its text encoders' weights stay in
            RAM, copied to the GPU only to encode a prompt. `weights_mb`
            then leaves them out and `ram_mb` holds them; on the CPU their
            files' size is added back.
    """

    weights_mb: pydantic.NonNegativeInt
    per_1k_ctx_mb: pydantic.NonNegativeFloat = 0
    overhead_mb: pydantic.NonNegativeInt = 0
    min_mb: pydantic.PositiveInt | None = None
    one_piece: bool = False
    ref_first_mb: pydantic.NonNegativeInt = 0
    ref_mb: pydantic.NonNegativeInt = 0
    experts: Experts | None = None
    ram_mb: pydantic.PositiveInt | None = None
    min_ram_mb: pydantic.PositiveInt | None = None
    encoder_in_ram: bool = False

    @pydantic.model_validator(mode="after")
    def _least_below_total(self) -> Self:
        if self.min_mb is not None and self.min_mb > self.estimate_mb(0):
            raise ValueError("`min_mb` is more than the whole estimate")
        if self.min_ram_mb is not None and self.min_mb is None:
            raise ValueError("`min_ram_mb` is the RAM at `min_mb`: give both")
        experts = self.experts
        if experts and experts.layers * experts.layer_mb >= self.estimate_mb(0):
            raise ValueError("`experts` take more than the whole estimate")
        return self

    def estimate_mb(self, context: int) -> int:
        """Returns the estimated MiB for a context of `context` tokens."""
        kv = self.per_1k_ctx_mb * context / 1000
        return math.ceil(self.weights_mb + kv + self.overhead_mb)


class Variant(_Strict):
    """One runnable form of a model (a quantization, a file format).

    Attributes:
        id: Unique across the whole catalog.
        engine: The engine that runs it.
        source: Files to download.
        memory: Memory estimate.
        devices: Device kinds it can run on, preferred first.
        quality: Higher is better; ranks the variants of one model.
        context: `llamacpp` only: the context window it always runs with,
            in tokens, in place of Bloom's setting; one request at a time
            has all of it. It is never shrunk to fit: where it does not
            fit, the variant does not load.
        kv_cache: `llamacpp` only: the type its KV cache is quantized to.
    """

    id: Id
    engine: Literal["llamacpp", "speech", "sdcpp"]
    source: Source
    memory: Memory
    devices: Annotated[list[DeviceKind], pydantic.Field(min_length=1)]
    quality: int
    context: pydantic.PositiveInt | None = None
    kv_cache: Literal["q4_0"] | None = None

    @pydantic.model_validator(mode="after")
    def _for_its_engine(self) -> Self:
        if self.engine != "sdcpp" and (
            self.memory.min_mb is not None
            or self.memory.one_piece
            or self.memory.ref_first_mb
            or self.memory.ref_mb
            or self.memory.min_ram_mb
            or self.memory.encoder_in_ram
        ):
            raise ValueError(
                "only `sdcpp` takes `memory.min_mb`, `memory.one_piece`, "
                "`memory.ref_first_mb`, `memory.ref_mb`, `memory.min_ram_mb` "
                f"and `memory.encoder_in_ram`: `{self.engine}` runs in "
                "nothing less than its whole estimate"
            )
        given = [
            name
            for name, value in (
                ("context", self.context),
                ("kv_cache", self.kv_cache),
                ("memory.experts", self.memory.experts),
            )
            if value
        ]
        if self.engine != "sdcpp" and self.memory.ram_mb:
            given.append("memory.ram_mb")
        if self.engine != "llamacpp" and given:
            raise ValueError(
                f"only `llamacpp` takes `{given[0]}`: `{self.engine}` "
                "ignores it"
            )
        named = [f.component for f in self.source.files if f.component]
        if self.engine == "llamacpp":
            if named not in ([], ["mmproj"]):
                raise ValueError(
                    "a `llamacpp` file names no `component` but `mmproj`, once"
                )
            if len(named) == len(self.source.files):
                raise ValueError("a `llamacpp` variant needs a model file")
        elif self.engine == "sdcpp":
            if len(named) != len(self.source.files) or len(set(named)) != len(
                named
            ):
                raise ValueError(
                    "each `sdcpp` file names a different `component`"
                )
            if "model" not in named and "diffusion_model" not in named:
                raise ValueError("an `sdcpp` variant needs a `model` file")
        elif named:
            raise ValueError(f"`{self.engine}` files name no `component`")
        return self

    @property
    def bytes(self) -> int:
        """Total download size."""
        return sum(file.bytes for file in self.source.files)


# The names `sd-server` takes for `sample_method` and `scheduler`, as
# `sd-server --help` of the pinned build (f036d77) lists them.
SAMPLERS = frozenset(
    [
        "euler",
        "euler_a",
        "heun",
        "dpm2",
        "dpm++2s_a",
        "dpm++2m",
        "dpm++2mv2",
        "ipndm",
        "ipndm_v",
        "lcm",
        "ddim_trailing",
        "tcd",
        "res_multistep",
        "res_2s",
        "er_sde",
        "euler_cfg_pp",
        "euler_a_cfg_pp",
        "euler_ge",
        "dpm++2m_sde",
        "dpm++2m_sde_bt",
        "lms",
    ]
)
SCHEDULERS = frozenset(
    [
        "discrete",
        "karras",
        "exponential",
        "ays",
        "gits",
        "sgm_uniform",
        "simple",
        "smoothstep",
        "kl_optimal",
        "lcm",
        "bong_tangent",
        "ltx2",
        "logit_normal",
        "flux2",
        "flux",
        "beta",
        "llada_image",
    ]
)
Guidance = Annotated[float, pydantic.Field(ge=1, le=30)]


class ImageDefaults(_Strict):
    """What an image model can do, and what a request that does not say gets.

    A setting it does not declare is fixed: a request that sets it is
    refused, never silently ignored. Every model takes a seed.

    Attributes:
        size: Side of its native square, in pixels; larger requests are
            scaled down to this area.
        steps: Sampling steps.
        max_steps: The most steps worth asking for; without it, `steps`
            is fixed.
        cfg_scale: Classifier-free guidance; 1 (none) for distilled models.
        max_cfg_scale: The most guidance worth asking for; without it,
            `cfg_scale` is fixed.
        guidance: The guidance a guidance-distilled model (FLUX.1 dev)
            takes as an input, if it takes one.
        max_guidance: The most of it worth asking for; without it,
            `guidance` is fixed.
        negative_prompt: Whether a negative prompt does something: only
            with classifier-free guidance above 1, so only where
            `max_cfg_scale` lets a request raise it.
        samplers: Sampling methods a request may choose.
        sampler: The one used when a request does not choose; the
            engine's own default for the architecture when unset.
        schedulers: Sigma schedulers a request may choose.
        scheduler: The one used when a request does not choose; the
            engine's own default for the architecture when unset.
        init_image: Whether it starts from a picture (`init_image` and
            `strength`): image to image.
        strength: How far it moves from a picture to start from when a
            request does not say, above 0 up to 1; with `init_image` only.
        mask: Whether it repaints only the white of a mask over the
            starting picture: inpainting, which needs `init_image`.
        ref_images: How many reference pictures it takes as conditioning
            (FLUX.2, Kontext-style editing), up to 4; 0 for none.
        clip_skip: How many layers its text encoders have, where they are
            CLIP and a request may choose the layer the prompt is taken
            from (`clip_skip`, 1 to this); the fewest where it has two.
            Unset where a request may not.
        model_sampling: Which of ComfyUI's Model Sampling nodes describes
            its schedule: `sd3` or `auraflow`, a flow a request may shift
            (`flow_shift`); `flux`, a flow shifted by the size drawn,
            which a request cannot change; unset for the rest.
    """

    size: Annotated[int, pydantic.Field(ge=256, le=2048, multiple_of=16)]
    steps: Annotated[int, pydantic.Field(ge=1, le=100)]
    max_steps: Annotated[int, pydantic.Field(ge=1, le=100)] | None = None
    cfg_scale: Guidance = 1.0
    max_cfg_scale: Guidance | None = None
    guidance: Annotated[float, pydantic.Field(ge=0, le=30)] | None = None
    max_guidance: Annotated[float, pydantic.Field(ge=0, le=30)] | None = None
    negative_prompt: bool = False
    samplers: list[str] = []
    sampler: str | None = None
    schedulers: list[str] = []
    scheduler: str | None = None
    init_image: bool = False
    strength: Annotated[float, pydantic.Field(gt=0, le=1)] | None = None
    mask: bool = False
    ref_images: Annotated[int, pydantic.Field(ge=0, le=4)] = 0
    clip_skip: Annotated[int, pydantic.Field(ge=1, le=48)] | None = None
    model_sampling: Literal["sd3", "auraflow", "flux"] | None = None

    @pydantic.model_validator(mode="after")
    def _coherent(self) -> Self:
        for name, default, most in (
            ("steps", self.steps, self.max_steps),
            ("cfg_scale", self.cfg_scale, self.max_cfg_scale),
            ("guidance", self.guidance, self.max_guidance),
        ):
            if most is None:
                continue
            if default is None:
                raise ValueError(f"`max_{name}` needs `{name}`")
            if most < default:
                raise ValueError(f"`max_{name}` is below `{name}`")
        if self.negative_prompt and (self.max_cfg_scale or 1) <= 1:
            raise ValueError(
                "`negative_prompt` does nothing without `max_cfg_scale` "
                "above 1: it steers only classifier-free guidance"
            )
        if self.init_image != (self.strength is not None):
            raise ValueError(
                "`init_image` and `strength` go together: say how far it "
                "moves from a picture it starts from"
            )
        if self.mask and not self.init_image:
            raise ValueError(
                "`mask` repaints a starting picture: it needs `init_image`"
            )
        for kind, known, offered, default in (
            ("sampler", SAMPLERS, self.samplers, self.sampler),
            ("scheduler", SCHEDULERS, self.schedulers, self.scheduler),
        ):
            unknown = sorted(set(offered) - known)
            if unknown:
                raise ValueError(f"`sd-server` knows no {kind} {unknown[0]!r}")
            if default is not None and default not in offered:
                raise ValueError(f"`{kind}` is not one of the `{kind}s`")
        return self


class Sampler(_Strict):
    """Sampling settings, as llama-server's chat completions take them."""

    temperature: pydantic.NonNegativeFloat | None = None
    top_p: Annotated[float, pydantic.Field(gt=0, le=1)] | None = None
    top_k: pydantic.NonNegativeInt | None = None
    min_p: Annotated[float, pydantic.Field(ge=0, le=1)] | None = None
    presence_penalty: float | None = None
    repeat_penalty: pydantic.NonNegativeFloat | None = None


class Sampling(_Strict):
    """How a chat model samples when a request does not say.

    Attributes:
        thinking: When it may think first (a request that does not say
            whether leaves that to the model, which thinks).
        non_thinking: When a request asks it not to think.
    """

    thinking: Sampler
    non_thinking: Sampler


class Maker(_Strict):
    """Who made a model.

    Attributes:
        id: A stable id, e.g. `alibaba`.
        name: Its name for people, e.g. `Alibaba`.
    """

    id: Id
    name: str


class Origin(_Strict):
    """Where a checkpoint added from the library came from.

    Attributes:
        source: `civitai` or `hf`.
        url: Its page there, for people.
        entry: Its library entry, which deleting the model deletes.
    """

    source: Literal["civitai", "hf"]
    url: str
    entry: str


class Model(_Strict):
    """A catalog entry.

    Attributes:
        id: Unique model id, referenced by tiers.
        name: Display name.
        maker: Who made it; unknown when unset.
        logo: The mark shown beside it: a `BrandLogo` name of `@bloom/ui`
            (the family's mark, else its maker's), `huggingface` otherwise.
        capability: What it does.
        features: Optional abilities, e.g. `tools`, `json_schema`.
        license: License terms.
        context_max: Longest context it supports, in tokens.
        dimensions: Embedding size; required for `embed` models.
        image: Generation defaults; required for `image` models.
        family: `image` only: its architecture, one of `lora.FAMILIES`:
            the LoRAs it takes, and the memory and settings a checkpoint
            of the family added from the library starts from.
        sampling: Sampling a chat model's publisher recommends, used for
            what a request does not set.
        description: One clause for people choosing a model, at most 70
            characters, without hardware advice (the fit says that).
        details: The longer description, shown with its builds.
        variants: Runnable forms, at least one.
        origin: For a checkpoint added from the library, where it came
            from; None for the catalog's own models.
    """

    id: Id
    name: str
    maker: Maker | None = None
    logo: Id = "huggingface"
    capability: Capability
    features: list[str] = []
    license: License
    context_max: pydantic.PositiveInt | None = None
    dimensions: pydantic.PositiveInt | None = None
    image: ImageDefaults | None = None
    family: Id | None = None
    sampling: Sampling | None = None
    description: str
    details: str | None = None
    variants: Annotated[list[Variant], pydantic.Field(min_length=1)]
    origin: Origin | None = None

    @pydantic.model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.capability == Capability.EMBED) != (
            self.dimensions is not None
        ):
            raise ValueError("`dimensions` is required for embed models only")
        if self.capability in (Capability.CHAT, Capability.EMBED) and (
            self.context_max is None
        ):
            raise ValueError("`context_max` is required for chat and embed")
        windows = [v.context for v in self.variants if v.context]
        if windows and max(windows) > (self.context_max or 0):
            raise ValueError("a variant's `context` is past `context_max`")
        if self.sampling is not None and self.capability != Capability.CHAT:
            raise ValueError("`sampling` is for chat models only")
        image = self.capability == Capability.IMAGE
        if image != (self.image is not None):
            raise ValueError("`image` is required for image models only")
        if self.family is not None and not image:
            raise ValueError("`family` is for image models only")
        if image != all(v.engine == "sdcpp" for v in self.variants):
            raise ValueError("image models, and only they, run on `sdcpp`")
        return self


class Tier(_Strict):
    """A machine class and the model to use on it.

    Attributes:
        min_vram_gb: Smallest total VRAM of the largest GPU.
        min_ram_gb: Smallest total RAM.
        device: Device kind to run on; any when unset.
        model: Model id.
    """

    min_vram_gb: pydantic.NonNegativeFloat | None = None
    min_ram_gb: pydantic.NonNegativeFloat | None = None
    device: DeviceKind | None = None
    model: Id


class RoleDefault(_Strict):
    """How a system role picks its model when nobody has bound it."""

    capability: Capability
    features: list[str] = []
    tiers: Annotated[list[Tier], pydantic.Field(min_length=1)]


class _File(_Strict):
    models: list[Model] = []
    roles: dict[RoleName, RoleDefault] = {}

    @pydantic.model_validator(mode="after")
    def _from_hugging_face(self) -> Self:
        # Only the library adds a model from elsewhere: a catalog file's
        # every file downloads from a pinned Hugging Face revision.
        for model in self.models:
            if model.origin is not None:
                raise ValueError(f"{model.id}: `origin` is the library's")
            for variant in model.variants:
                if any(
                    not (file.hf_repo or variant.source.hf_repo)
                    for file in variant.source.files
                ):
                    raise ValueError(
                        f"{variant.id}: give `source.hf_repo` and "
                        "`source.revision`"
                    )
        return self


class CatalogError(Exception):
    """The catalog cannot be loaded; the message names the file and field."""


class Catalog:
    """All catalog entries and system role defaults, indexed by id.

    Attributes:
        models: Models by id.
        roles: System role defaults by role name.
    """

    def __init__(
        self, models: list[Model], roles: dict[str, RoleDefault]
    ) -> None:
        self.models: dict[str, Model] = {}
        self._variants: dict[str, tuple[Model, Variant]] = {}
        for model in models:
            if model.id in self.models:
                raise CatalogError(f"Model id {model.id!r} is defined twice.")
            self.models[model.id] = model
            for variant in model.variants:
                if variant.id in self._variants:
                    raise CatalogError(
                        f"Variant id {variant.id!r} is defined twice."
                    )
                self._variants[variant.id] = (model, variant)
        self.roles = roles
        for role, default in roles.items():
            for tier in default.tiers:
                model = self.models.get(tier.model)
                if model is None:
                    raise CatalogError(
                        f"Role {role!r} names unknown model {tier.model!r}."
                    )
                if model.capability != default.capability:
                    raise CatalogError(
                        f"Role {role!r} needs {default.capability} but "
                        f"{tier.model!r} is {model.capability}."
                    )

    def variant(self, variant_id: str) -> tuple[Model, Variant] | None:
        """Returns the model and variant with this variant id, if any."""
        return self._variants.get(variant_id)

    def put(self, model: Model) -> None:
        """Adds a checkpoint from the library, or replaces it.

        Raises:
            CatalogError: Its id, or a variant's, is another model's.
        """
        known = self.models.get(model.id)
        if known is not None and known.origin is None:
            raise CatalogError(f"Model id {model.id!r} is the catalog's.")
        for variant in model.variants:
            found = self._variants.get(variant.id)
            if found is not None and found[0].id != model.id:
                raise CatalogError(f"Variant id {variant.id!r} is taken.")
        if known is not None:
            self.drop(model.id)
        self.models[model.id] = model
        for variant in model.variants:
            self._variants[variant.id] = (model, variant)

    def drop(self, model_id: str) -> None:
        """Removes a checkpoint the library added; nothing if not there."""
        model = self.models.get(model_id)
        if model is None or model.origin is None:
            return
        del self.models[model_id]
        for variant in model.variants:
            self._variants.pop(variant.id, None)


def load(directories: list[pathlib.Path]) -> Catalog:
    """Loads and validates every `*.yaml` file of the given directories.

    Missing directories are skipped, so the admin's local catalog is optional.

    Args:
        directories: Catalog directories, in order.

    Returns:
        The merged catalog.

    Raises:
        CatalogError: A file is not valid YAML, breaks the schema, or reuses
            an id. The message says which file and which field.
    """
    models: list[Model] = []
    roles: dict[str, RoleDefault] = {}
    for directory in directories:
        for path in sorted(directory.glob("*.yaml")):
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                parsed = _File.model_validate(raw)
            except yaml.YAMLError as error:
                raise CatalogError(f"{path}: not valid YAML: {error}") from None
            except pydantic.ValidationError as error:
                raise CatalogError(f"{path}: {_describe(error, raw)}") from None
            models.extend(parsed.models)
            for role, default in parsed.roles.items():
                if role in roles:
                    raise CatalogError(f"{path}: role {role!r} defined twice.")
                roles[role] = default
    return Catalog(models, roles)


def _describe(error: pydantic.ValidationError, raw: object) -> str:
    """Turns a validation error into `models[qwen].variants.0.id: ...`."""
    lines = []
    for item in error.errors():
        location = [str(part) for part in item["loc"]]
        with contextlib.suppress(LookupError, TypeError):
            # Name the model by id rather than by position when possible.
            model_id = raw["models"][item["loc"][1]]["id"]  # type: ignore[index]
            if location[0] == "models":
                location[:2] = [f"models[{model_id}]"]
        lines.append(f"{'.'.join(location)}: {item['msg']}")
    return "; ".join(lines)
