"""Image graphs: ComfyUI's classic nodes, compiled to one picture request.

A graph is nodes by id. Each has a `type` and `inputs` by name: literals,
or links `{"from": <node>, "output": <name>}` to another node's output.
What links carry, `model`, `clip`, `vae`, `conditioning` and `latent`, are
handles: they name values inside the one request a graph becomes, and
never leave it.

The compiler is pure and layered. The schema checks each node on its own.
`lower` follows the links back from the graph's one VAE Decode and turns
what it draws into frozen IR values, refusing a link that is broken or
carries the wrong socket (`invalid_graph`). `fold`, back-end B, turns the
IR into the one `images/generations` request it amounts to, or names the
node that request cannot express (`not_expressible`). Every refusal names
its node.
"""

import base64
from collections.abc import Callable, Collection, Mapping
import dataclasses
import io
import math
from typing import Annotated, Any, ClassVar, Literal, override

from PIL import Image
from PIL import ImageChops
from PIL import ImageFilter
from PIL import ImageOps
import pydantic

from app import catalog
from app import library
from app import pictures
from app import problems
from app import schemas
from app.engines import sdcpp

Socket = Literal["model", "clip", "vae", "conditioning", "latent"]
NodeId = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")
]
# Ten times the core pipeline: a graph draws one picture.
MAX_NODES = 50
_NEGATIVE_LENGTH = schemas.NEGATIVE_PROMPT_LENGTH
# `images/generations` takes a prompt of any length; a graph, of up to
# fifty nodes, one as long as a chat model's longest answer.
_Text = Annotated[
    str, pydantic.StringConstraints(max_length=schemas.PROMPT_LENGTH)
]
# The sides a picture may be drawn at, as `images/generations` takes them.
_SIDES = (16, 4096)
_Side = Annotated[int, pydantic.Field(ge=_SIDES[0], le=_SIDES[1])]
_A = {
    "model": "a MODEL",
    "clip": "a CLIP",
    "vae": "a VAE",
    "conditioning": "a CONDITIONING",
    "latent": "a LATENT",
}


class Link(pydantic.BaseModel):
    """An input fed by another node's output: a handle.

    Attributes:
        from_: The node's id, as `from`.
        output: The name of its output.
    """

    model_config = pydantic.ConfigDict(
        extra="forbid", validate_by_name=True, serialize_by_alias=True
    )

    from_: NodeId = pydantic.Field(alias="from")
    output: Annotated[str, pydantic.StringConstraints(max_length=32)]


def _handle(socket: Socket) -> Any:  # noqa: ANN401 (a pydantic field)
    return pydantic.Field(
        description=f"A link to an output that gives {_A[socket]}.",
        json_schema_extra={"x-bloom-socket": socket},
    )


def socket_of(inputs: type[pydantic.BaseModel], name: str) -> Socket | None:
    """The socket an input takes a link of; None for a literal."""
    extra = inputs.model_fields[name].json_schema_extra
    if not isinstance(extra, dict):
        return None
    return extra["x-bloom-socket"]


# The IR: what a graph's handles stand for. Each value keeps the node that
# made it, to name it in a refusal.


@dataclasses.dataclass(frozen=True)
class Applied:
    """A LoRA a Load LoRA node applies to a MODEL or a CLIP."""

    node: str
    title: str
    lora: str
    strength: float


@dataclasses.dataclass(frozen=True)
class Loaded:
    """A MODEL, CLIP or VAE: a part of the role's model, as a node loads it.

    `loras` are the LoRAs applied to it on the way, in order.
    """

    node: str
    part: Literal["model", "clip", "vae"]
    loras: tuple[Applied, ...] = ()


@dataclasses.dataclass(frozen=True)
class ModelSampling:
    """A MODEL whose schedule one of ComfyUI's Model Sampling nodes sets.

    `sd3` and `auraflow` shift a flow's schedule by `shift`; `flux` by
    a shift that grows with `width` × `height` from `base_shift` to
    `shift` (Model Sampling Flux's `max_shift`).
    """

    node: str
    model: "Model"
    kind: Literal["sd3", "auraflow", "flux"]
    shift: float
    base_shift: float = 0.0
    width: int = 0
    height: int = 0


Model = Loaded | ModelSampling


@dataclasses.dataclass(frozen=True)
class ClipLayer:
    """A CLIP that stops at a layer, counted back from the last (-1)."""

    node: str
    clip: "Clip"
    layer: int


Clip = Loaded | ClipLayer


@dataclasses.dataclass(frozen=True)
class Conditioning:
    """A prompt, encoded; empty is none."""

    node: str
    clip: Clip
    text: str


@dataclasses.dataclass(frozen=True)
class Guided:
    """Conditioning with the guidance a distilled model takes as an input."""

    node: str
    conditioning: "Prompt"
    guidance: float


Prompt = Conditioning | Guided


@dataclasses.dataclass(frozen=True)
class EmptyLatent:
    """Noise of a size: one side alone is a square, none the model's own."""

    node: str
    width: int | None
    height: int | None


@dataclasses.dataclass(frozen=True)
class EncodedLatent:
    """A picture, encoded: base64 PNG, JPEG or WebP.

    VAE Encode (for Inpainting) greys the picture under `mask` and
    repaints there, the mask grown by `grow` pixels.
    """

    node: str
    vae: Loaded
    pixels: str
    mask: str | None = None
    grow: int = 0


@dataclasses.dataclass(frozen=True)
class MaskedLatent:
    """A latent repainted only under a mask: base64 PNG, JPEG or WebP."""

    node: str
    samples: "Latent"
    mask: str


@dataclasses.dataclass(frozen=True)
class UpscaledLatent:
    """A latent enlarged: to `width` × `height` pixels, or by `scale_by`.

    Upscale Latent's sides follow ComfyUI's: 0 keeps the other's
    proportion, and each is at least 64.
    """

    node: str
    samples: "Latent"
    method: str
    width: int = 0
    height: int = 0
    crop: str = "disabled"
    scale_by: float | None = None


@dataclasses.dataclass(frozen=True)
class SampledLatent:
    """A latent sampled from another, in ComfyUI's terms.

    It runs `steps` steps of a schedule of `steps / denoise`. A setting
    left unset is the model's own.
    """

    node: str
    model: Model
    positive: Prompt
    negative: Prompt
    latent: "Latent"
    seed: int | None
    steps: int | None
    cfg: float | None
    sampler: str | None
    scheduler: str | None
    denoise: float


Latent = (
    EmptyLatent | EncodedLatent | MaskedLatent | UpscaledLatent | SampledLatent
)


@dataclasses.dataclass(frozen=True)
class Decoded:
    """The picture a graph draws."""

    node: str
    vae: Loaded
    samples: Latent


Value = Model | Clip | Prompt | Latent | Decoded
# Gives the value an input's link names, its socket checked.
Follow = Callable[[str], Any]


class _Inputs(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid")


class _Node(pydantic.BaseModel):
    """A node type: its inputs, the outputs it gives and how it lowers."""

    model_config = pydantic.ConfigDict(extra="forbid")

    title: ClassVar[str]
    outputs: ClassVar[dict[str, Socket]] = {}

    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        """What the node's outputs stand for.

        Args:
            node: Its id.
            follow: Gives the value an input's link names.

        Returns:
            Each output's value, by name.
        """
        raise NotImplementedError


class LoadCheckpointInputs(_Inputs):
    """None: the checkpoint is the role's model."""


class LoadCheckpointNode(_Node):
    """Load Checkpoint: the role's model, as its MODEL, CLIP and VAE."""

    title: ClassVar[str] = "Load Checkpoint"
    outputs: ClassVar[dict[str, Socket]] = {
        "model": "model",
        "clip": "clip",
        "vae": "vae",
    }

    type: Literal["sd.load_checkpoint"]
    inputs: LoadCheckpointInputs = LoadCheckpointInputs()

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        del follow  # It takes no link.
        return {
            "model": Loaded(node, "model"),
            "clip": Loaded(node, "clip"),
            "vae": Loaded(node, "vae"),
        }


# A LoRA's strength, as ComfyUI's Load LoRA takes it.
_STRENGTH = schemas.LORA_STRENGTH
_MOST_LORAS = schemas.MOST_LORAS
_Strength = Annotated[float, pydantic.Field(ge=-_STRENGTH, le=_STRENGTH)]


class LoadLoraInputs(_Inputs):
    """Load LoRA's inputs, as ComfyUI names them.

    Attributes:
        model: The diffusion model to apply it to.
        clip: The text encoder to apply it to.
        lora_name: The LoRA: its library id (`GET /library/entries`).
        strength_model: How strongly it changes the diffusion model.
        strength_clip: How strongly it changes the text encoder. Bloom's
            engine applies one strength to both: for a LoRA that changes
            the text encoder, the two must be equal.
    """

    model: Link = _handle("model")
    clip: Link = _handle("clip")
    lora_name: library.EntryId
    strength_model: _Strength = 1.0
    strength_clip: _Strength = 1.0


class LoadLoraNode(_Node):
    """Load LoRA: a LoRA from the library, applied to a MODEL and a CLIP."""

    title: ClassVar[str] = "Load LoRA"
    outputs: ClassVar[dict[str, Socket]] = {"model": "model", "clip": "clip"}

    type: Literal["sd.load_lora"]
    inputs: LoadLoraInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        given = self.inputs
        on_model = Applied(
            node, self.title, given.lora_name, given.strength_model
        )
        on_clip = Applied(
            node, self.title, given.lora_name, given.strength_clip
        )
        return {
            "model": _with_lora(follow("model"), on_model),
            "clip": _with_lora(follow("clip"), on_clip),
        }


def _with_lora(part: Model | Clip, applied: Applied) -> Model | Clip:
    """A MODEL or CLIP with one more LoRA on the part its wrappers wrap.

    ComfyUI patches the weights under Model Sampling and CLIP Set Last
    Layer, so a LoRA after one is the same as a LoRA before it.
    """
    if isinstance(part, ModelSampling):
        return dataclasses.replace(part, model=_with_lora(part.model, applied))
    if isinstance(part, ClipLayer):
        return dataclasses.replace(part, clip=_with_lora(part.clip, applied))
    return dataclasses.replace(part, loras=(*part.loras, applied))


class LoadLoraModelOnlyInputs(_Inputs):
    """Load LoRA (model only)'s inputs, as ComfyUI names them.

    Attributes:
        model: The diffusion model to apply it to.
        lora_name: The LoRA: its library id.
        strength_model: How strongly it changes the diffusion model.
    """

    model: Link = _handle("model")
    lora_name: library.EntryId
    strength_model: _Strength = 1.0


class LoadLoraModelOnlyNode(_Node):
    """Load LoRA (model only): a LoRA applied to a MODEL alone."""

    title: ClassVar[str] = "Load LoRA (model only)"
    outputs: ClassVar[dict[str, Socket]] = {"model": "model"}

    type: Literal["sd.load_lora_model_only"]
    inputs: LoadLoraModelOnlyInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        given = self.inputs
        applied = Applied(
            node, self.title, given.lora_name, given.strength_model
        )
        return {"model": _with_lora(follow("model"), applied)}


class EncodePromptInputs(_Inputs):
    """CLIP Text Encode's inputs.

    Attributes:
        clip: The text encoder.
        text: The prompt; empty is none.
    """

    clip: Link = _handle("clip")
    text: _Text = ""


class EncodePromptNode(_Node):
    """CLIP Text Encode: a prompt, as conditioning."""

    title: ClassVar[str] = "CLIP Text Encode"
    outputs: ClassVar[dict[str, Socket]] = {"conditioning": "conditioning"}

    type: Literal["sd.encode_prompt"]
    inputs: EncodePromptInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        # As typed, as Generate image sends it: spaces can matter to a
        # T5 or Qwen text encoder.
        text = self.inputs.text
        return {"conditioning": Conditioning(node, follow("clip"), text)}


class EmptyLatentInputs(_Inputs):
    """Empty Latent Image's inputs.

    Attributes:
        width: Width in pixels; alone, the side of a square.
        height: Height in pixels; alone, the side of a square. With
            neither, the model's native square.
    """

    width: _Side | None = None
    height: _Side | None = None


class EmptyLatentNode(_Node):
    """Empty Latent Image: noise the size of the picture."""

    title: ClassVar[str] = "Empty Latent Image"
    outputs: ClassVar[dict[str, Socket]] = {"latent": "latent"}

    type: Literal["sd.empty_latent"]
    inputs: EmptyLatentInputs = EmptyLatentInputs()

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        del follow  # It takes no link.
        width, height = self.inputs.width, self.inputs.height
        return {"latent": EmptyLatent(node, width, height)}


class SamplerInputs(_Inputs):
    """KSampler's inputs, as ComfyUI names them.

    Attributes:
        model: The diffusion model.
        positive: What to draw.
        negative: What to keep out.
        latent_image: What to start from.
        seed: The noise's seed; drawn at random when unset.
        steps: The steps it runs; the model's own when unset.
        cfg: Classifier-free guidance; the model's own when unset.
        sampler_name: A sampling method the model declares.
        scheduler: A sigma scheduler the model declares.
        denoise: The part of the schedule it runs, 0.01 to 1.
    """

    model: Link = _handle("model")
    positive: Link = _handle("conditioning")
    negative: Link = _handle("conditioning")
    latent_image: Link = _handle("latent")
    seed: Annotated[int, pydantic.Field(ge=0, lt=2**31)] | None = None
    steps: Annotated[int, pydantic.Field(ge=1, le=100)] | None = None
    cfg: catalog.Guidance | None = None
    sampler_name: (
        Annotated[str, pydantic.StringConstraints(max_length=40)] | None
    ) = None
    scheduler: (
        Annotated[str, pydantic.StringConstraints(max_length=40)] | None
    ) = None
    denoise: Annotated[float, pydantic.Field(ge=0.01, le=1)] = 1.0


class SamplerNode(_Node):
    """KSampler: samples a latent, guided by a prompt and a negative."""

    title: ClassVar[str] = "KSampler"
    outputs: ClassVar[dict[str, Socket]] = {"latent": "latent"}

    type: Literal["sd.sampler"]
    inputs: SamplerInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        given = self.inputs
        return {
            "latent": SampledLatent(
                node,
                model=follow("model"),
                positive=follow("positive"),
                negative=follow("negative"),
                latent=follow("latent_image"),
                seed=given.seed,
                steps=given.steps,
                cfg=given.cfg,
                sampler=given.sampler_name,
                scheduler=given.scheduler,
                denoise=given.denoise,
            )
        }


class VaeEncodeInputs(_Inputs):
    """VAE Encode's inputs.

    Attributes:
        pixels: The picture: base64 PNG, JPEG or WebP, plain or as a data
            URL, at most 16 MP.
        vae: The VAE.
    """

    pixels: schemas.Picture
    vae: Link = _handle("vae")


class VaeEncodeNode(_Node):
    """VAE Encode: a picture, as a latent to start from."""

    title: ClassVar[str] = "VAE Encode"
    outputs: ClassVar[dict[str, Socket]] = {"latent": "latent"}

    type: Literal["sd.vae_encode"]
    inputs: VaeEncodeInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        pixels = self.inputs.pixels
        return {"latent": EncodedLatent(node, follow("vae"), pixels)}


class VaeEncodeInpaintInputs(_Inputs):
    """VAE Encode (for Inpainting)'s inputs.

    Attributes:
        pixels: The picture, as VAE Encode takes it.
        vae: The VAE.
        mask: Where to repaint: white is repainted, black kept. A base64
            PNG, JPEG or WebP, stretched to the picture.
        grow_mask_by: Pixels the mask grows by, to blend what is
            repainted into the rest.
    """

    pixels: schemas.Picture
    vae: Link = _handle("vae")
    mask: schemas.Picture
    grow_mask_by: Annotated[int, pydantic.Field(ge=0, le=64)] = 6


class VaeEncodeInpaintNode(_Node):
    """VAE Encode (for Inpainting): a picture, greyed where it repaints."""

    title: ClassVar[str] = "VAE Encode (for Inpainting)"
    outputs: ClassVar[dict[str, Socket]] = {"latent": "latent"}

    type: Literal["sd.vae_encode_inpaint"]
    inputs: VaeEncodeInpaintInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        given = self.inputs
        return {
            "latent": EncodedLatent(
                node,
                follow("vae"),
                given.pixels,
                mask=given.mask,
                grow=given.grow_mask_by,
            )
        }


class SetLatentNoiseMaskInputs(_Inputs):
    """Set Latent Noise Mask's inputs.

    Attributes:
        samples: The latent.
        mask: Where to repaint, as VAE Encode (for Inpainting) takes it.
    """

    samples: Link = _handle("latent")
    mask: schemas.Picture


class SetLatentNoiseMaskNode(_Node):
    """Set Latent Noise Mask: a latent sampled only under a mask."""

    title: ClassVar[str] = "Set Latent Noise Mask"
    outputs: ClassVar[dict[str, Socket]] = {"latent": "latent"}

    type: Literal["sd.set_latent_noise_mask"]
    inputs: SetLatentNoiseMaskInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        mask = self.inputs.mask
        return {"latent": MaskedLatent(node, follow("samples"), mask)}


# ComfyUI's ways to enlarge a latent, and its largest side.
_UPSCALE_METHODS = Literal[
    "nearest-exact", "bilinear", "area", "bicubic", "bislerp"
]
_MAX_SIDE = 16384


class LatentUpscaleInputs(_Inputs):
    """Upscale Latent's inputs.

    Attributes:
        samples: The latent.
        upscale_method: How it is enlarged.
        width: Width in pixels; 0 keeps the latent's proportion.
        height: Height in pixels; 0 keeps the latent's proportion.
        crop: `center` crops the latent to the new proportion first.
    """

    samples: Link = _handle("latent")
    upscale_method: _UPSCALE_METHODS = "nearest-exact"
    width: Annotated[int, pydantic.Field(ge=0, le=_MAX_SIDE)] = 512
    height: Annotated[int, pydantic.Field(ge=0, le=_MAX_SIDE)] = 512
    crop: Literal["disabled", "center"] = "disabled"


class LatentUpscaleNode(_Node):
    """Upscale Latent: a latent enlarged to a size."""

    title: ClassVar[str] = "Upscale Latent"
    outputs: ClassVar[dict[str, Socket]] = {"latent": "latent"}

    type: Literal["sd.latent_upscale"]
    inputs: LatentUpscaleInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        given = self.inputs
        return {
            "latent": UpscaledLatent(
                node,
                follow("samples"),
                given.upscale_method,
                width=given.width,
                height=given.height,
                crop=given.crop,
            )
        }


class LatentUpscaleByInputs(_Inputs):
    """Upscale Latent By's inputs.

    Attributes:
        samples: The latent.
        upscale_method: How it is enlarged.
        scale_by: By how much, each side rounded to whole latent pixels.
    """

    samples: Link = _handle("latent")
    upscale_method: _UPSCALE_METHODS = "nearest-exact"
    scale_by: Annotated[float, pydantic.Field(ge=0.01, le=8)] = 1.5


class LatentUpscaleByNode(_Node):
    """Upscale Latent By: a latent enlarged by a factor."""

    title: ClassVar[str] = "Upscale Latent By"
    outputs: ClassVar[dict[str, Socket]] = {"latent": "latent"}

    type: Literal["sd.latent_upscale_by"]
    inputs: LatentUpscaleByInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        given = self.inputs
        return {
            "latent": UpscaledLatent(
                node,
                follow("samples"),
                given.upscale_method,
                scale_by=given.scale_by,
            )
        }


class ClipSetLastLayerInputs(_Inputs):
    """CLIP Set Last Layer's inputs.

    Attributes:
        clip: The text encoder.
        stop_at_clip_layer: The layer the prompt is taken from, counted
            back from the last (-1).
    """

    clip: Link = _handle("clip")
    stop_at_clip_layer: Annotated[int, pydantic.Field(ge=-24, le=-1)] = -1


class ClipSetLastLayerNode(_Node):
    """CLIP Set Last Layer: a CLIP that stops at an earlier layer."""

    title: ClassVar[str] = "CLIP Set Last Layer"
    outputs: ClassVar[dict[str, Socket]] = {"clip": "clip"}

    type: Literal["sd.clip_set_last_layer"]
    inputs: ClipSetLastLayerInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        layer = self.inputs.stop_at_clip_layer
        return {"clip": ClipLayer(node, follow("clip"), layer)}


# A shift of 0 squeezes the whole schedule to no noise.
_Shift = Annotated[float, pydantic.Field(ge=0.01, le=100)]


class ModelSamplingSd3Inputs(_Inputs):
    """Model Sampling SD3's inputs.

    Attributes:
        model: The diffusion model.
        shift: How far its schedule is shifted toward noise.
    """

    model: Link = _handle("model")
    shift: _Shift = 3.0


class ModelSamplingSd3Node(_Node):
    """Model Sampling SD3: a flow schedule shifted, as SD3's is."""

    title: ClassVar[str] = "Model Sampling SD3"
    outputs: ClassVar[dict[str, Socket]] = {"model": "model"}

    type: Literal["sd.model_sampling_sd3"]
    inputs: ModelSamplingSd3Inputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        shift = self.inputs.shift
        return {"model": ModelSampling(node, follow("model"), "sd3", shift)}


class ModelSamplingAuraFlowInputs(_Inputs):
    """Model Sampling AuraFlow's inputs.

    Attributes:
        model: The diffusion model.
        shift: How far its schedule is shifted toward noise.
    """

    model: Link = _handle("model")
    shift: _Shift = 1.73


class ModelSamplingAuraFlowNode(_Node):
    """Model Sampling AuraFlow: a flow schedule shifted, as AuraFlow's is."""

    title: ClassVar[str] = "Model Sampling AuraFlow"
    outputs: ClassVar[dict[str, Socket]] = {"model": "model"}

    type: Literal["sd.model_sampling_auraflow"]
    inputs: ModelSamplingAuraFlowInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        shift = self.inputs.shift
        return {
            "model": ModelSampling(node, follow("model"), "auraflow", shift)
        }


class ModelSamplingFluxInputs(_Inputs):
    """Model Sampling Flux's inputs.

    Attributes:
        model: The diffusion model.
        max_shift: The shift at 4096 latent patches (1024 × 1024).
        base_shift: The shift at 256 (256 × 256).
        width: Width of the picture the shift is for, in pixels.
        height: Its height.
    """

    model: Link = _handle("model")
    max_shift: Annotated[float, pydantic.Field(ge=0, le=100)] = 1.15
    base_shift: Annotated[float, pydantic.Field(ge=0, le=100)] = 0.5
    width: Annotated[int, pydantic.Field(ge=16, le=_MAX_SIDE)] = 1024
    height: Annotated[int, pydantic.Field(ge=16, le=_MAX_SIDE)] = 1024


class ModelSamplingFluxNode(_Node):
    """Model Sampling Flux: a flow schedule shifted by a picture's size."""

    title: ClassVar[str] = "Model Sampling Flux"
    outputs: ClassVar[dict[str, Socket]] = {"model": "model"}

    type: Literal["sd.model_sampling_flux"]
    inputs: ModelSamplingFluxInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        given = self.inputs
        return {
            "model": ModelSampling(
                node,
                follow("model"),
                "flux",
                given.max_shift,
                base_shift=given.base_shift,
                width=given.width,
                height=given.height,
            )
        }


class FluxGuidanceInputs(_Inputs):
    """Flux Guidance's inputs.

    Attributes:
        conditioning: The encoded prompt.
        guidance: The guidance a distilled model takes as an input.
    """

    conditioning: Link = _handle("conditioning")
    guidance: Annotated[float, pydantic.Field(ge=0, le=100)] = 3.5


class FluxGuidanceNode(_Node):
    """Flux Guidance: conditioning with a distilled model's guidance."""

    title: ClassVar[str] = "Flux Guidance"
    outputs: ClassVar[dict[str, Socket]] = {"conditioning": "conditioning"}

    type: Literal["sd.flux_guidance"]
    inputs: FluxGuidanceInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        guidance = self.inputs.guidance
        return {"conditioning": Guided(node, follow("conditioning"), guidance)}


class VaeDecodeInputs(_Inputs):
    """VAE Decode's inputs.

    Attributes:
        samples: The latent to decode.
        vae: The VAE.
    """

    samples: Link = _handle("latent")
    vae: Link = _handle("vae")


class VaeDecodeNode(_Node):
    """VAE Decode: the latent, as the picture the graph draws."""

    title: ClassVar[str] = "VAE Decode"

    type: Literal["sd.vae_decode"]
    inputs: VaeDecodeInputs

    @override
    def lower(self, node: str, follow: Follow) -> dict[str, Value]:
        return {"image": Decoded(node, follow("vae"), follow("samples"))}


Node = Annotated[
    LoadCheckpointNode
    | LoadLoraNode
    | LoadLoraModelOnlyNode
    | EncodePromptNode
    | EmptyLatentNode
    | SamplerNode
    | VaeEncodeNode
    | VaeEncodeInpaintNode
    | SetLatentNoiseMaskNode
    | LatentUpscaleNode
    | LatentUpscaleByNode
    | ClipSetLastLayerNode
    | ModelSamplingSd3Node
    | ModelSamplingAuraFlowNode
    | ModelSamplingFluxNode
    | FluxGuidanceNode
    | VaeDecodeNode,
    pydantic.Field(discriminator="type"),
]


class ImageGraphIn(pydantic.BaseModel):
    """A picture, as a graph of ComfyUI's classic nodes.

    Attributes:
        model: The image role to draw with.
        nodes: The nodes, by id: exactly one VAE Decode, and what it takes
            from. Nodes it does not take from are left out.
        stream: Answer with server-sent events, as `images/generations`
            does.
        previews: With `stream`, also previews while it samples, as
            `images/generations` sends them.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    model: str
    nodes: Annotated[
        dict[NodeId, Node], pydantic.Field(min_length=1, max_length=MAX_NODES)
    ]
    stream: bool = False
    previews: bool = False


def _refusal(
    code: str, title: str, node: str, detail: str
) -> problems.ProblemError:
    return problems.ProblemError(400, code, title, detail, node=node)


def _invalid(node: str, detail: str) -> problems.ProblemError:
    return _refusal("invalid_graph", "Graph cannot run", node, detail)


def _inexpressible(node: str, detail: str) -> problems.ProblemError:
    return _refusal("not_expressible", "Not expressible", node, detail)


def lower(graph: ImageGraphIn) -> Decoded:
    """Follows a graph's links from its VAE Decode into the IR.

    Args:
        graph: The graph, each node checked by the schema.

    Returns:
        The picture its VAE Decode draws.

    Raises:
        problems.ProblemError: `invalid_graph`, naming the node: there is
            not exactly one VAE Decode, or a link is broken, loops, or
            carries the wrong socket.
    """
    decodes = [
        node
        for node, each in graph.nodes.items()
        if isinstance(each, VaeDecodeNode)
    ]
    if len(decodes) != 1:
        raise _invalid(
            decodes[1] if decodes else _where_a_decode_goes(graph),
            "A graph draws one picture, so it needs exactly one VAE Decode "
            f"(this one has {len(decodes)}). Send each picture as a graph "
            "of its own.",
        )
    lowered: dict[str, dict[str, Value]] = {}
    lowering: set[str] = set()

    def outputs(node: str) -> dict[str, Value]:
        if node not in lowered:
            if node in lowering:
                raise _invalid(
                    node,
                    f"“{node}” takes from itself through other nodes. Remove "
                    "one of the links in the loop.",
                )
            lowering.add(node)
            each = graph.nodes[node]
            lowered[node] = each.lower(node, lambda name: follow(node, name))
            lowering.discard(node)
        return lowered[node]

    def follow(node: str, name: str) -> Value:
        each = graph.nodes[node]
        link: Link = getattr(each.inputs, name)
        socket = socket_of(type(each.inputs), name)
        assert socket is not None
        what = f"{each.title} “{node}”"
        source = graph.nodes.get(link.from_)
        if source is None:
            raise _invalid(
                node,
                f"{what} takes its {name} from “{link.from_}”, which is not "
                "in the graph. Link it again.",
            )
        given = source.outputs.get(link.output)
        if given is None and isinstance(source, VaeDecodeNode):
            raise _invalid(
                node,
                f"{what} takes {_A[socket]} as its {name}, and “{link.from_}” "
                "is a VAE Decode: it gives the graph's picture, not a handle. "
                "To start from that picture, send it to a VAE Encode in "
                "another graph.",
            )
        if given is None:
            raise _invalid(
                node,
                f"{what} takes its {name} from output “{link.output}” of "
                f"“{link.from_}”, which has no such output. Link it again.",
            )
        if given != socket:
            raise _invalid(
                node,
                f"{what} takes {_A[socket]} as its {name}, and “{link.from_}” "
                f"gives {_A[given]}. Link another output.",
            )
        return outputs(link.from_)[link.output]

    return outputs(decodes[0])["image"]


def _where_a_decode_goes(graph: ImageGraphIn) -> str:
    """The node a graph with no VAE Decode most likely misses one after.

    A KSampler nothing takes from, else any node nothing takes from.
    """
    taken = {
        value.from_
        for each in graph.nodes.values()
        for value in dict(each.inputs).values()
        if isinstance(value, Link)
    }
    ends = [node for node in graph.nodes if node not in taken]
    samplers = [n for n in ends if isinstance(graph.nodes[n], SamplerNode)]
    return (samplers or ends or list(graph.nodes))[0]


@dataclasses.dataclass(frozen=True)
class _Passes:
    """What a graph samples, in the shapes one request can say.

    Attributes:
        first: The KSampler that samples `start`.
        start: Where it starts.
        mask: What masks `start`: the outermost Set Latent Noise Mask,
            else a VAE Encode (for Inpainting); None for none.
        second: A KSampler that samples again what `first` made: a hires
            fix's second pass.
        upscale: What enlarges `first`'s latent for `second`.
    """

    first: SampledLatent
    start: EmptyLatent | EncodedLatent
    mask: MaskedLatent | EncodedLatent | None
    second: SampledLatent | None = None
    upscale: UpscaledLatent | None = None


def _passes(picture: Decoded) -> _Passes:
    """The passes a graph's VAE Decode draws, or the node no request says."""
    last = picture.samples
    if not isinstance(last, SampledLatent):
        raise _inexpressible(
            picture.node,
            f"VAE Decode “{picture.node}” decodes a latent no KSampler "
            f"made (“{last.node}”). Put a KSampler between them.",
        )
    first, second, upscale = last, None, None
    source = last.latent
    if isinstance(source, UpscaledLatent) and isinstance(
        source.samples, SampledLatent
    ):
        upscale, source = source, source.samples
    if isinstance(source, SampledLatent):
        first, second = source, last
    start, mask = first.latent, None
    while isinstance(start, MaskedLatent):
        mask = mask or start
        start = start.samples
    if isinstance(start, SampledLatent) or (
        isinstance(start, UpscaledLatent)
        and isinstance(start.samples, SampledLatent)
    ):
        if second is not None:
            raise _inexpressible(
                last.node,
                f"KSampler “{last.node}” samples a third time what other "
                "KSamplers made, and Bloom’s engine samples a picture at most "
                "twice. Remove a KSampler, or put a VAE Decode and a VAE "
                "Encode between two of them.",
            )
        assert mask is not None  # Else `start` is a second pass's.
        raise _mask_between(mask, last)
    if isinstance(start, UpscaledLatent):
        raise _enlarged_start(start, last)
    if isinstance(start, EncodedLatent) and start.mask is not None:
        mask = mask or start
    if isinstance(start, EmptyLatent) and mask is not None:
        raise _inexpressible(
            mask.node,
            f"Set Latent Noise Mask “{mask.node}” masks an Empty Latent "
            "Image, and Bloom’s engine repaints only over a picture. Start "
            "from a VAE Encode.",
        )
    return _Passes(first, start, mask, second, upscale)


def _enlarged_start(
    start: UpscaledLatent, last: SampledLatent
) -> problems.ProblemError:
    """The refusal of a first pass that starts from an enlarged latent."""
    # What it enlarges, under any masks or other enlargements.
    below, inner_mask, inner_upscale = start.samples, None, None
    while isinstance(below, MaskedLatent | UpscaledLatent):
        if isinstance(below, MaskedLatent):
            inner_mask = inner_mask or below
        else:
            inner_upscale = inner_upscale or below
        below = below.samples
    if isinstance(below, SampledLatent) and inner_mask is not None:
        return _mask_between(inner_mask, last)
    if isinstance(below, SampledLatent) and inner_upscale is not None:
        return _inexpressible(
            start.node,
            f"{_upscale_title(start)} “{start.node}” enlarges again what "
            f"{_upscale_title(inner_upscale)} “{inner_upscale.node}” "
            "enlarged, and Bloom’s engine enlarges once between two "
            "KSamplers. Use one Upscale Latent.",
        )
    what, instead = {
        EmptyLatent: (
            "an Empty Latent Image",
            "Set the Empty Latent Image’s size instead.",
        ),
        EncodedLatent: (
            "a picture’s latent",
            "Scale the picture before it is encoded instead.",
        ),
    }.get(
        type(start.samples),
        ("a latent no KSampler made", "Enlarge between two KSamplers."),
    )
    return _inexpressible(
        start.node,
        f"{_upscale_title(start)} “{start.node}” enlarges {what}, and "
        f"Bloom’s engine enlarges only between two KSamplers. {instead}",
    )


def _first_drawn(
    request: dict[str, Any],
    size: tuple[int, int],
    image: catalog.ImageDefaults,
) -> tuple[int, int]:
    """The size the first pass is drawn: smaller under a large second."""
    if "hires" not in request:
        return size
    first, _ = sdcpp.fit_hires(
        request["size"], request["hires"]["size"], image.size
    )
    return first


def _mask_between(
    mask: MaskedLatent, last: SampledLatent
) -> problems.ProblemError:
    """The refusal of a mask set between a hires fix's two passes."""
    return _inexpressible(
        mask.node,
        f"Set Latent Noise Mask “{mask.node}” masks what a KSampler made for "
        f"KSampler “{last.node}” to sample again, and Bloom’s engine keeps "
        "the first pass’s mask in the second. Set the mask before the first "
        "KSampler.",
    )


def fold(
    picture: Decoded,
    image: catalog.ImageDefaults,
    *,
    name: str,
    role: str,
    stream: bool = False,
    previews: bool = False,
    covers: Mapping[str, Collection[str]] | None = None,
) -> schemas.ImagesIn:
    """Back-end B: the one picture request a lowered graph amounts to.

    CLIP Text Encode is the prompt or the negative prompt, Empty Latent
    Image the size, VAE Encode the picture to start from at its own
    proportions, and KSampler the rest. Either size is scaled down to the
    model's native area and rounded to 16, as `images/generations` does.
    A KSampler at `denoise` below 1 runs the last `steps` steps of a
    schedule of `int(steps / denoise)` (ComfyUI's meaning): the request
    asks for that schedule, with a strength that keeps exactly `steps`
    of it. A second KSampler that samples again what the first made,
    enlarged or not, is `hires`; a mask is `mask_image`; CLIP Set Last
    Layer is `clip_skip`, Flux Guidance `guidance`, and a Model Sampling
    node `flow_shift` where the model's schedule is shifted as it says.
    Load LoRA chains fold into `loras` (`_chain`).

    Args:
        picture: What the graph's VAE Decode draws.
        image: What the role's model declares.
        name: The model's name, for the sentence of a refusal.
        role: The role, the request's `model`.
        stream: The request streams.
        previews: The stream carries previews.
        covers: The parts of a model each library LoRA changes, by id.

    Returns:
        The request; `images/generations` checks it against the model.

    Raises:
        problems.ProblemError: Naming the node: `not_expressible` (one
            request cannot say this), `invalid_graph` (no prompt, or one
            too long), `invalid_image` (a picture or mask cannot be read),
            or `parameter_out_of_range` (the schedule is too long for the
            model); `lora_not_found` naming the Load LoRA.
    """
    passes = _passes(picture)
    first, start = passes.first, passes.start
    positive, guided = _prompt(first.positive)
    negative, negative_guided = _prompt(first.negative)
    if not positive.text.strip():
        raise _invalid(
            positive.node,
            f"CLIP Text Encode “{positive.node}” is the prompt of KSampler "
            f"“{first.node}” and has no text. Write what to draw.",
        )
    if len(negative.text) > _NEGATIVE_LENGTH:
        raise _invalid(
            negative.node,
            f"CLIP Text Encode “{negative.node}” is a negative prompt, "
            f"which may be at most {_NEGATIVE_LENGTH:,} characters. Shorten "
            "it.",
        )
    layer = _clip_layer(positive.clip)
    # The negative, when sampled, must take the same layer: see below.
    _within_encoder(layer, image, name)
    # Below a CFG scale of 1 the negative is never sampled, as in ComfyUI.
    if _cfg(first, image) > 1:
        negative_layer = _clip_layer(negative.clip)
        if _layer_of(negative_layer) != _layer_of(layer):
            raise _inexpressible(
                (negative_layer or layer or positive).node,
                f"KSampler “{first.node}” takes its prompt from "
                f"{_layer_name(layer)} of the text encoder and its negative "
                f"from {_layer_name(negative_layer)}, and Bloom’s engine "
                "takes both from one. Give both CLIP Text Encodes the same "
                "CLIP.",
            )
        if _guidance_of(negative_guided, image) != _guidance_of(guided, image):
            raise _inexpressible(
                (negative_guided or guided or positive).node,
                f"KSampler “{first.node}” guides its prompt and its negative "
                "with different Flux Guidance, and Bloom’s engine guides "
                "both alike. Give both the same guidance.",
            )
    request: dict[str, Any] = {
        "model": role,
        "prompt": positive.text,
        "negative_prompt": negative.text or None,
        "seed": first.seed,
        "steps": first.steps,
        "cfg_scale": first.cfg,
        "sampler": first.sampler,
        "scheduler": first.scheduler,
        "clip_skip": -layer.layer if layer else None,
        "guidance": guided.guidance if guided else None,
        "stream": stream,
        "previews": previews,
        "loras": [
            {"id": lora, "strength": strength}
            for lora, strength in _chain(first, covers or {})
        ],
    }
    if isinstance(start, EmptyLatent):
        if first.denoise != 1:
            raise _inexpressible(
                first.node,
                f"KSampler “{first.node}” runs {first.denoise:g} of its "
                "schedule from an Empty Latent Image, which Bloom’s engine "
                "does only from a picture. Set denoise to 1, or start from "
                "a VAE Encode.",
            )
        side = start.width or start.height
        if side:
            request["size"] = f"{start.width or side}x{start.height or side}"
        native = side or image.size
        latent = ((start.width or native) // 8, (start.height or native) // 8)
        width, height = sdcpp.fit_size(request.get("size", "auto"), image.size)
    else:
        given = _size_of(start)
        latent = (given[0] // 8, given[1] // 8)
        width, height = sdcpp.fit_size("x".join(map(str, given)), image.size)
        if not (
            _SIDES[0] <= min(width, height) <= max(width, height) <= _SIDES[1]
        ):
            raise problems.ProblemError(
                400,
                "invalid_image",
                "Picture cannot be drawn",
                f"{_encode_title(start)} “{start.node}” was given a picture "
                f"too long and thin to draw: fitted to the model it would be "
                f"{width} × {height}, and each side must be {_SIDES[0]} to "
                f"{_SIDES[1]} pixels. Give it a picture closer to a square.",
                node=start.node,
            )
        request["size"] = f"{width}x{height}"
        request["init_image"] = start.pixels
        request["steps"], request["strength"] = _schedule(first, image)
    if passes.second is not None:
        request["seed"], request["hires"] = _hires(passes, latent, image)
    if passes.mask is not None:
        assert isinstance(start, EncodedLatent)
        request["init_image"], request["mask_image"] = _masked(
            start, passes.mask, _first_drawn(request, (width, height), image)
        )
    request["flow_shift"] = _flow_shift(
        _sampling(first.model),
        image,
        name=name,
        drawn=(width, height),
        hires=passes.second is not None,
    )
    return schemas.ImagesIn(
        **{key: value for key, value in request.items() if value is not None}
    )


def places(picture: Decoded) -> dict[str, str]:
    """The node each field of the request `fold` makes comes from."""
    try:
        passes = _passes(picture)
    except problems.ProblemError:
        return {}
    first = passes.first
    positive, guided = _prompt(first.positive)
    # Only the fields a check of the request refuses with a `field`.
    at = {
        "negative_prompt": _prompt(first.negative)[0].node,
        "init_image": passes.start.node,
    }
    for field in ("steps", "cfg_scale", "sampler", "scheduler"):
        at[field] = first.node
    for field, value in (
        ("mask_image", passes.mask),
        ("guidance", guided),
        ("clip_skip", _clip_layer(positive.clip)),
        ("flow_shift", _sampling(first.model)),
        ("hires", passes.second),
    ):
        if value is not None:
            at[field] = value.node
    for index, applied in enumerate(_applied(first)):
        at[f"loras.{index}"] = applied.node
    return at


def _root(part: Model | Clip) -> Loaded:
    """The part a chain of Model Sampling or CLIP Set Last Layer wraps."""
    while not isinstance(part, Loaded):
        part = part.model if isinstance(part, ModelSampling) else part.clip
    return part


def _applied(sampled: SampledLatent) -> list[Applied]:
    """The first Load LoRA of each LoRA a KSampler's chains apply."""
    first: dict[str, Applied] = {}
    clip = _prompt(sampled.positive)[0].clip
    for applied in (*_root(sampled.model).loras, *_root(clip).loras):
        first.setdefault(applied.lora, applied)
    return list(first.values())


def _sums(applied: Collection[Applied]) -> dict[str, float]:
    """The strength a chain applies each LoRA at: ComfyUI adds them."""
    sums: dict[str, float] = {}
    for one in applied:
        sums[one.lora] = sums.get(one.lora, 0.0) + one.strength
    return sums


def _loras_of(sampled: SampledLatent) -> tuple[dict[str, float], ...]:
    """The LoRAs a KSampler samples with, as far as two passes can differ."""
    clip = _prompt(sampled.positive)[0].clip
    return _sums(_root(sampled.model).loras), _sums(_root(clip).loras)


def _chain(
    sampled: SampledLatent, covers: Mapping[str, Collection[str]]
) -> list[tuple[str, float]]:
    """The LoRAs a KSampler's chains apply: id and strength.

    ComfyUI adds what each Load LoRA applies to the model and to the text
    encoder; so does Bloom's engine, at one strength for both parts of a
    file. So a LoRA whose two sums differ cannot be said, unless it
    changes the model alone: then its CLIP strength does nothing.
    The prompt and the negative prompt are encoded by one text encoder.

    Raises:
        problems.ProblemError: `lora_not_found` or `not_expressible`,
            naming the Load LoRA.
    """
    positive = _root(_prompt(sampled.positive)[0].clip).loras
    negative_prompt = _prompt(sampled.negative)[0]
    negative = _root(negative_prompt.clip).loras
    if negative != positive and negative_prompt.text:
        node = (negative or positive)[-1].node
        raise _inexpressible(
            node,
            f"The prompt and the negative prompt of KSampler "
            f"“{sampled.node}” go through different LoRAs, and Bloom’s "
            "engine encodes both with the same ones. Link both CLIP Text "
            "Encodes to the same CLIP.",
        )
    model, clip = _loras_of(sampled)
    found = []
    for applied in _applied(sampled):
        parts = covers.get(applied.lora)
        what = f"{applied.title} “{applied.node}”"
        if parts is None:
            raise problems.ProblemError(
                400,
                "lora_not_found",
                "LoRA not found",
                f"{what} names {applied.lora!r}, which is not in the "
                "library. Choose a LoRA it has.",
                node=applied.node,
            )
        on_model = model.get(applied.lora, 0.0)
        on_clip = clip.get(applied.lora, 0.0)
        if "text_encoder" in parts and not math.isclose(
            on_model, on_clip, abs_tol=1e-9
        ):
            raise _inexpressible(
                applied.node,
                f"{what} applies {applied.lora!r} at {on_model:g} to the "
                f"model and {on_clip:g} to the text encoder. It changes "
                "both, and Bloom’s engine applies it to both at one "
                "strength. Use Load LoRA with its two strengths equal.",
            )
        strength = on_model if "model" in parts else on_clip
        if not strength or not parts:
            continue
        if not -_STRENGTH <= strength <= _STRENGTH:
            raise _inexpressible(
                applied.node,
                f"The Load LoRAs from {what} on apply {applied.lora!r} at "
                f"{strength:g} in all, and Bloom’s engine applies a LoRA at "
                f"−{_STRENGTH:g} to {_STRENGTH:g}. Lower their strengths.",
            )
        found.append((applied, strength))
    if len(found) > _MOST_LORAS:
        applied = found[_MOST_LORAS][0]
        raise _inexpressible(
            applied.node,
            f"{applied.title} “{applied.node}” is the "
            f"{_MOST_LORAS + 1}th LoRA KSampler “{sampled.node}” draws "
            f"with, and Bloom’s engine draws with at most {_MOST_LORAS}. "
            "Remove a Load LoRA.",
        )
    return [(applied.lora, strength) for applied, strength in found]


def _prompt(prompt: Prompt) -> tuple[Conditioning, Guided | None]:
    """The encoded prompt, and the Flux Guidance that guides it last."""
    guided = None
    while isinstance(prompt, Guided):
        guided = guided or prompt
        prompt = prompt.conditioning
    return prompt, guided


def _clip_layer(clip: Clip) -> ClipLayer | None:
    """The CLIP Set Last Layer applied last, which ComfyUI keeps."""
    return clip if isinstance(clip, ClipLayer) else None


def _within_encoder(
    layer: ClipLayer | None, image: catalog.ImageDefaults, name: str
) -> None:
    """Refuses a CLIP layer deeper than the model's text encoder."""
    if layer and image.clip_skip and -layer.layer > image.clip_skip:
        raise problems.ProblemError(
            400,
            "parameter_out_of_range",
            "Setting out of range",
            f"CLIP Set Last Layer “{layer.node}” takes layer {layer.layer}, "
            f"and {name}’s text encoder has {image.clip_skip} layers. Choose "
            f"−1 to −{image.clip_skip}.",
            node=layer.node,
        )


def _sampling(model: Model) -> ModelSampling | None:
    """The Model Sampling node applied last, which ComfyUI keeps."""
    return model if isinstance(model, ModelSampling) else None


def _layer_of(layer: ClipLayer | None) -> int | None:
    return layer.layer if layer else None


def _layer_name(layer: ClipLayer | None) -> str:
    return f"layer {layer.layer}" if layer else "the model’s own layer"


def _guidance_of(
    guided: Guided | None, image: catalog.ImageDefaults
) -> float | None:
    return guided.guidance if guided else image.guidance


def _cfg(sampled: SampledLatent, image: catalog.ImageDefaults) -> float:
    return sampled.cfg if sampled.cfg is not None else image.cfg_scale


def _meaning(
    sampled: SampledLatent, image: catalog.ImageDefaults
) -> tuple[Any, ...]:
    """What a KSampler samples with, as far as a second pass can differ."""
    prompts = [sampled.positive]
    if _cfg(sampled, image) > 1:
        prompts.append(sampled.negative)
    encoded = []
    for prompt in prompts:
        conditioning, guided = _prompt(prompt)
        layer = _clip_layer(conditioning.clip)
        encoded.append(
            (
                conditioning.text,
                _layer_of(layer),
                _guidance_of(guided, image),
            )
        )
    return tuple(encoded)


def _schedule_of(model: Model) -> tuple[Any, ...] | None:
    sampling = _sampling(model)
    if sampling is None:
        return None
    return (
        sampling.kind,
        sampling.shift,
        sampling.base_shift,
        sampling.width,
        sampling.height,
    )


# How ComfyUI's ways to enlarge a latent are named by `sd-server`.
_UPSCALERS = {
    "nearest-exact": "latent_nearest_exact",
    "bilinear": "latent",
    "bicubic": "latent_bicubic",
}


def _hires(
    passes: _Passes, latent: tuple[int, int], image: catalog.ImageDefaults
) -> tuple[int | None, dict[str, Any]]:
    """The seed and the `hires` of a graph that samples twice.

    Args:
        passes: The graph's passes, with a second.
        latent: The first pass's latent size, in ComfyUI's eighths of a
            pixel.
        image: What the role's model declares.

    Returns:
        The seed of both passes, and the second.
    """
    first, second, upscale = passes.first, passes.second, passes.upscale
    assert second is not None
    for what, mine, theirs, instead in (
        (
            "another model",
            _schedule_of(second.model),
            _schedule_of(first.model),
            "Give both the same model.",
        ),
        (
            "other LoRAs",
            _loras_of(second),
            _loras_of(first),
            "Give both the same Load LoRAs.",
        ),
        (
            "another CFG scale",
            _cfg(second, image),
            _cfg(first, image),
            "Give both the same cfg.",
        ),
        (
            "another sampler",
            second.sampler or image.sampler,
            first.sampler or image.sampler,
            "Give both the same sampler_name.",
        ),
        (
            "another scheduler",
            second.scheduler or image.scheduler,
            first.scheduler or image.scheduler,
            "Give both the same scheduler.",
        ),
        (
            "other prompts",
            _meaning(second, image),
            _meaning(first, image),
            "Give both the same CLIP Text Encodes.",
        ),
    ):
        if mine != theirs:
            raise _inexpressible(
                second.node,
                f"KSampler “{second.node}” samples again what KSampler "
                f"“{first.node}” made, with {what}, and Bloom’s engine "
                f"samples the second pass as the first. {instead}",
            )
    if None not in (first.seed, second.seed) and first.seed != second.seed:
        raise _inexpressible(
            second.node,
            f"KSampler “{second.node}” has seed {second.seed} and KSampler "
            f"“{first.node}” seed {first.seed}, and Bloom’s engine seeds "
            "both passes alike. Give both the same seed.",
        )
    width, height = latent
    method = "nearest-exact"
    if upscale is not None:
        method = upscale.method
        width, height = _upscaled(upscale, latent)
    if method not in _UPSCALERS:
        assert upscale is not None
        raise _inexpressible(
            upscale.node,
            f"{_upscale_title(upscale)} “{upscale.node}” enlarges by "
            f"{method}, which Bloom’s engine does not do. Choose "
            "nearest-exact, bilinear or bicubic.",
        )
    width, height = width * 8, height * 8
    if not _SIDES[0] <= min(width, height) <= max(width, height) <= _SIDES[1]:
        where = upscale or second
        raise _inexpressible(
            where.node,
            f"“{where.node}” makes a latent of {width} × {height} pixels, and "
            f"Bloom’s engine draws sides of {_SIDES[0]} to {_SIDES[1]}. "
            "Enlarge it less.",
        )
    seed = first.seed if first.seed is not None else second.seed
    return seed, {
        "size": f"{width}x{height}",
        "steps": second.steps or image.steps,
        "denoise": second.denoise,
        "upscaler": _UPSCALERS[method],
    }


def _upscaled(
    upscale: UpscaledLatent, latent: tuple[int, int]
) -> tuple[int, int]:
    """The size a latent is enlarged to, in eighths, as ComfyUI does."""
    old_width, old_height = latent
    if upscale.scale_by is not None:
        return (
            round(old_width * upscale.scale_by),
            round(old_height * upscale.scale_by),
        )
    width, height = upscale.width, upscale.height
    if width == height == 0:
        return latent
    if width == 0:
        height = max(64, height)
        width = max(64, round(old_width * height / old_height))
    elif height == 0:
        width = max(64, width)
        height = max(64, round(old_height * width / old_width))
    else:
        width, height = max(64, width), max(64, height)
    width, height = width // 8, height // 8
    if upscale.crop == "center" and _cropped(latent, (width, height)):
        raise _inexpressible(
            upscale.node,
            f"Upscale Latent “{upscale.node}” crops the latent to the "
            "proportion it enlarges to, which Bloom’s engine does not do. "
            "Set crop to disabled, or keep the latent’s proportion.",
        )
    return width, height


def _cropped(old: tuple[int, int], new: tuple[int, int]) -> bool:
    """Whether ComfyUI's center crop cuts anything off `old` for `new`."""
    old_aspect, new_aspect = old[0] / old[1], new[0] / new[1]
    if old_aspect > new_aspect:
        return round((old[0] - old[0] * (new_aspect / old_aspect)) / 2) > 0
    if old_aspect < new_aspect:
        return round((old[1] - old[1] * (old_aspect / new_aspect)) / 2) > 0
    return False


_SAMPLING_TITLES = {
    "sd3": "Model Sampling SD3",
    "auraflow": "Model Sampling AuraFlow",
    "flux": "Model Sampling Flux",
}
# The shifts sd-server's FLUX schedule grows between, for 256 to 4096
# latent patches: Model Sampling Flux's defaults.
_FLUX_SHIFTS = (0.5, 1.15)


def _flow_shift(
    sampling: ModelSampling | None,
    image: catalog.ImageDefaults,
    *,
    name: str,
    drawn: tuple[int, int],
    hires: bool,
) -> float | None:
    """The `flow_shift` that shifts a schedule as a Model Sampling node does.

    Args:
        sampling: The node, if any.
        image: What the role's model declares.
        name: The model's name, for the sentence of a refusal.
        drawn: The size the first pass draws.
        hires: Whether a second pass follows.

    Returns:
        The shift; None for the engine's own.

    Raises:
        problems.ProblemError: `not_expressible`, naming the node.
    """
    if sampling is None:
        return None
    title = _SAMPLING_TITLES[sampling.kind]
    kind = image.model_sampling
    if sampling.kind == kind and kind in {"sd3", "auraflow"}:
        return sampling.shift
    if sampling.kind == "flux" and kind == "auraflow":
        # ComfyUI's flux shift is the logarithm of a flow's shift.
        slope = (sampling.shift - sampling.base_shift) / (4096 - 256)
        patches = sampling.width * sampling.height / (16 * 16)
        return math.exp(patches * slope + sampling.base_shift - slope * 256)
    if sampling.kind == "flux" and kind == "flux":
        if hires:
            instead = (
                "and Bloom’s engine shifts each pass by the size it draws. "
                "Remove it: the engine shifts by the size already."
            )
        elif (sampling.base_shift, sampling.shift) != _FLUX_SHIFTS or (
            sampling.width * sampling.height != drawn[0] * drawn[1]
        ):
            instead = (
                "and Bloom’s engine shifts it from 0.5 to 1.15 for the size "
                f"drawn, {drawn[0]} × {drawn[1]}. Set those, or remove it."
            )
        else:
            return None
        raise _inexpressible(
            sampling.node,
            f"{title} “{sampling.node}” shifts {name}’s schedule from "
            f"{sampling.base_shift:g} to {sampling.shift:g} for "
            f"{sampling.width} × {sampling.height}, {instead}",
        )
    if kind is None:
        instead = (
            f"and Bloom’s engine runs {name}’s schedule as it is, unshifted. "
            "Remove the node."
        )
    elif kind == "flux":
        instead = (
            f"and Bloom’s engine sets {name}’s schedule itself, by the size "
            "drawn. Remove the node."
        )
    else:
        instead = (
            f"and {name}’s schedule is shifted as {_SAMPLING_TITLES[kind]} "
            "shifts it. Use that node instead."
        )
    raise _inexpressible(
        sampling.node,
        f"{title} “{sampling.node}” shifts the schedule its way, {instead}",
    )


# Where ComfyUI rounds a mask up to white, half to even (0.5 is black); and
# its grey, 0.5.
_WHITE = 128


def _masked(
    start: EncodedLatent,
    mask: MaskedLatent | EncodedLatent,
    size: tuple[int, int],
) -> tuple[str, str]:
    """The picture to start from and the mask, for a masked start.

    Each mask is stretched to its picture, as ComfyUI stretches it to the
    latent, then cropped to the size drawn as the picture is. VAE Encode
    (for Inpainting) greys the picture where its mask, rounded, is white,
    and repaints there with the mask grown by `grow`.

    Args:
        start: The picture's VAE Encode.
        mask: The outermost mask.
        size: The size drawn.

    Returns:
        The picture, and the mask, as base64 PNGs.
    """
    pixels = start.pixels
    if start.mask is not None:
        picture = _read(pixels, "RGB", start.node, "init_image")
        drawn = ImageOps.fit(picture, size)
        rounded = _stretched(start.mask, picture.size, start.node, size)
        rounded = rounded.point(lambda value: 255 * (value >= _WHITE))
        grey = Image.new("RGB", size, (_WHITE,) * 3)
        pixels = pictures.png(Image.composite(grey, drawn, rounded))
        if mask is start:
            return pixels, pictures.png(_grown(rounded, start.grow))
        size_of = picture.size
    else:
        size_of = _size_of(start)
    assert isinstance(mask, MaskedLatent)
    noise = _stretched(mask.mask, size_of, mask.node, size)
    return pixels, pictures.png(noise)


def _stretched(
    sent: str, picture: tuple[int, int], node: str, size: tuple[int, int]
) -> Image.Image:
    """A mask stretched to its picture, then cropped to the size drawn."""
    mask = _read(sent, "L", node, "mask_image")
    return ImageOps.fit(mask.resize(picture, Image.Resampling.BILINEAR), size)


def _grown(mask: Image.Image, by: int) -> Image.Image:
    """A mask of 0 and 255 grown as VAE Encode (for Inpainting) grows it.

    ComfyUI convolves it with a `by` × `by` square of ones padded by
    `ceil((by - 1) / 2)`: each pixel becomes the most of the square that
    many pixels before it, an odd square centred, an even one reaching a
    pixel further back. Repeated 3 × 3 squares grow it in linear time.
    """
    for _ in range((by - 1) // 2):
        mask = mask.filter(ImageFilter.MaxFilter(3))
    if by and by % 2 == 0:
        for offset in ((1, 0), (0, 1)):
            behind = Image.new("L", mask.size)
            behind.paste(mask, offset)
            mask = ImageChops.lighter(mask, behind)
    return mask


def _read(sent: str, mode: str, node: str, field: str) -> Image.Image:
    """A picture a node was given; a refusal names the node."""
    try:
        return pictures.decode(sent, mode, field)
    except problems.ProblemError as error:
        error.problem.node = node
        raise


def _upscale_title(upscale: UpscaledLatent) -> str:
    if upscale.scale_by is not None:
        return LatentUpscaleByNode.title
    return LatentUpscaleNode.title


def _encode_title(start: EncodedLatent) -> str:
    if start.mask is not None:
        return VaeEncodeInpaintNode.title
    return VaeEncodeNode.title


def _schedule(
    sampled: SampledLatent, image: catalog.ImageDefaults
) -> tuple[int, float]:
    """The steps and strength that run a KSampler's part of a schedule."""
    steps = sampled.steps or image.steps
    # ComfyUI's KSampler: `int(steps / denoise)`, truncated as Python does.
    total = int(steps / sampled.denoise)
    most = min(image.max_steps or image.steps, 100)
    if total > most:
        raise problems.ProblemError(
            400,
            "parameter_out_of_range",
            "Setting out of range",
            f"KSampler “{sampled.node}” runs {steps} steps of a schedule of "
            f"{total} at denoise {sampled.denoise:g}, and the model takes at "
            f"most {most}. Lower its steps, or raise its denoise.",
            node=sampled.node,
        )
    if steps >= total:
        return total, 1.0
    # sd-server's templates (image_helpers.dgl at the pin) keep the last
    # min(floor(total × strength) + 1, total) steps, in float32. Three
    # quarters of a step less than `steps` floors to `steps - 1` however
    # float32 rounds it, so exactly `steps` are kept.
    return total, (steps - 0.75) / total


def _size_of(start: EncodedLatent) -> tuple[int, int]:
    """A picture's width and height, from its header."""
    sent = start.pixels
    if sent.startswith("data:"):
        sent = sent.partition(",")[2]
    try:
        raw = base64.b64decode(sent, validate=True)
        with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as it:
            return it.size
    except (ValueError, OSError, Image.DecompressionBombError) as error:
        raise problems.ProblemError(
            400,
            "invalid_image",
            "Not a picture",
            f"VAE Encode “{start.node}” was given something that is not a "
            "base64 PNG, JPEG or WebP of at most 16 MP. Give it another "
            "picture.",
            node=start.node,
        ) from error
