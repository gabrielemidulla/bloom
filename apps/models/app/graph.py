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
from typing import Annotated, Any, ClassVar, Literal, override

from PIL import Image
import pydantic

from app import catalog
from app import library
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
class Conditioning:
    """A prompt, encoded; empty is none."""

    node: str
    clip: Loaded
    text: str


@dataclasses.dataclass(frozen=True)
class EmptyLatent:
    """Noise of a size: one side alone is a square, none the model's own."""

    node: str
    width: int | None
    height: int | None


@dataclasses.dataclass(frozen=True)
class EncodedLatent:
    """A picture, encoded: base64 PNG, JPEG or WebP."""

    node: str
    vae: Loaded
    pixels: str


@dataclasses.dataclass(frozen=True)
class SampledLatent:
    """A latent sampled from another, in ComfyUI's terms.

    It runs `steps` steps of a schedule of `steps / denoise`. A setting
    left unset is the model's own.
    """

    node: str
    model: Loaded
    positive: Conditioning
    negative: Conditioning
    latent: "Latent"
    seed: int | None
    steps: int | None
    cfg: float | None
    sampler: str | None
    scheduler: str | None
    denoise: float


Latent = EmptyLatent | EncodedLatent | SampledLatent


@dataclasses.dataclass(frozen=True)
class Decoded:
    """The picture a graph draws."""

    node: str
    vae: Loaded
    samples: Latent


Value = Loaded | Conditioning | Latent | Decoded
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
_Strength = Annotated[float, pydantic.Field(ge=-100, le=100)]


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
        model: Loaded = follow("model")
        clip: Loaded = follow("clip")
        return {
            "model": dataclasses.replace(
                model,
                node=node,
                loras=(
                    *model.loras,
                    Applied(
                        node,
                        self.title,
                        given.lora_name,
                        given.strength_model,
                    ),
                ),
            ),
            "clip": dataclasses.replace(
                clip,
                node=node,
                loras=(
                    *clip.loras,
                    Applied(
                        node,
                        self.title,
                        given.lora_name,
                        given.strength_clip,
                    ),
                ),
            ),
        }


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
        model: Loaded = follow("model")
        applied = Applied(
            node, self.title, given.lora_name, given.strength_model
        )
        return {
            "model": dataclasses.replace(
                model, node=node, loras=(*model.loras, applied)
            )
        }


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
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    model: str
    nodes: Annotated[
        dict[NodeId, Node], pydantic.Field(min_length=1, max_length=MAX_NODES)
    ]
    stream: bool = False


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


def fold(
    picture: Decoded,
    image: catalog.ImageDefaults,
    *,
    role: str,
    stream: bool = False,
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
    of it. Load LoRA chains fold into `loras` (`_chain`).

    Args:
        picture: What the graph's VAE Decode draws.
        image: What the role's model declares.
        role: The role, the request's `model`.
        stream: The request streams.
        covers: The parts of a model each library LoRA changes, by id.

    Returns:
        The request; `images/generations` checks it against the model.

    Raises:
        problems.ProblemError: Naming the node: `not_expressible` (one
            request cannot say this), `invalid_graph` (no prompt, or one
            too long), `invalid_image` (VAE Encode's picture cannot be
            read), or `parameter_out_of_range` (the schedule is too long
            for the model).
    """
    sampled = picture.samples
    if not isinstance(sampled, SampledLatent):
        raise _inexpressible(
            picture.node,
            f"VAE Decode “{picture.node}” decodes a latent no KSampler "
            f"made (“{sampled.node}”). Put a KSampler between them.",
        )
    start = sampled.latent
    if isinstance(start, SampledLatent):
        raise _inexpressible(
            sampled.node,
            f"KSampler “{sampled.node}” samples again what KSampler "
            f"“{start.node}” made, which Bloom’s engine cannot do yet. Put a "
            "VAE Decode and a VAE Encode between them.",
        )
    positive, negative = sampled.positive, sampled.negative
    if not positive.text.strip():
        raise _invalid(
            positive.node,
            f"CLIP Text Encode “{positive.node}” is the prompt of KSampler "
            f"“{sampled.node}” and has no text. Write what to draw.",
        )
    if len(negative.text) > _NEGATIVE_LENGTH:
        raise _invalid(
            negative.node,
            f"CLIP Text Encode “{negative.node}” is a negative prompt, "
            f"which may be at most {_NEGATIVE_LENGTH:,} characters. Shorten "
            "it.",
        )
    request: dict[str, Any] = {
        "model": role,
        "prompt": positive.text,
        "negative_prompt": negative.text or None,
        "seed": sampled.seed,
        "steps": sampled.steps,
        "cfg_scale": sampled.cfg,
        "sampler": sampled.sampler,
        "scheduler": sampled.scheduler,
        "stream": stream,
        "loras": [
            {"id": lora, "strength": strength}
            for _, lora, strength in _chain(sampled, covers or {})
        ],
    }
    if isinstance(start, EmptyLatent):
        if sampled.denoise != 1:
            raise _inexpressible(
                sampled.node,
                f"KSampler “{sampled.node}” runs {sampled.denoise:g} of its "
                "schedule from an Empty Latent Image, which Bloom’s engine "
                "does only from a picture. Set denoise to 1, or start from "
                "a VAE Encode.",
            )
        side = start.width or start.height
        if side:
            request["size"] = f"{start.width or side}x{start.height or side}"
    else:
        width, height = sdcpp.fit_size(
            "x".join(map(str, _size_of(start))), image.size
        )
        if not (
            _SIDES[0] <= min(width, height) <= max(width, height) <= _SIDES[1]
        ):
            raise problems.ProblemError(
                400,
                "invalid_image",
                "Picture cannot be drawn",
                f"VAE Encode “{start.node}” was given a picture too long and "
                f"thin to draw: fitted to the model it would be {width} × "
                f"{height}, and each side must be {_SIDES[0]} to {_SIDES[1]} "
                "pixels. Give it a picture closer to a square.",
                node=start.node,
            )
        request["size"] = f"{width}x{height}"
        request["init_image"] = start.pixels
        request["steps"], request["strength"] = _schedule(sampled, image)
    return schemas.ImagesIn(**request)


def places(picture: Decoded) -> dict[str, str]:
    """The node each field of the request `fold` makes comes from."""
    sampled = picture.samples
    if not isinstance(sampled, SampledLatent):
        return {}
    # Only the fields a check of the request refuses with a `field`.
    at = {
        "negative_prompt": sampled.negative.node,
        "init_image": sampled.latent.node,
    }
    for field in ("steps", "cfg_scale", "sampler", "scheduler"):
        at[field] = sampled.node
    for index, applied in enumerate(_applied(sampled)):
        at[f"loras.{index}"] = applied.node
    return at


def _applied(sampled: SampledLatent) -> list[Applied]:
    """The first Load LoRA of each LoRA a KSampler's chains apply."""
    first: dict[str, Applied] = {}
    for applied in (*sampled.model.loras, *sampled.positive.clip.loras):
        first.setdefault(applied.lora, applied)
    return list(first.values())


def _chain(
    sampled: SampledLatent, covers: Mapping[str, Collection[str]]
) -> list[tuple[str, str, float]]:
    """The LoRAs a KSampler's chains apply: node, id and strength.

    ComfyUI adds what each Load LoRA applies to the model and to the text
    encoder; so does Bloom's engine, at one strength for both parts of a
    file. So a LoRA whose two sums differ cannot be said, unless it
    changes the model alone: then its CLIP strength does nothing.
    The prompt and the negative prompt are encoded by one text encoder.

    Raises:
        problems.ProblemError: `lora_not_found` or `not_expressible`,
            naming the Load LoRA.
    """
    positive, negative = sampled.positive.clip, sampled.negative.clip
    if negative.loras != positive.loras and sampled.negative.text:
        node = (negative.loras or positive.loras)[-1].node
        raise _inexpressible(
            node,
            f"The prompt and the negative prompt of KSampler "
            f"“{sampled.node}” go through different LoRAs, and Bloom’s "
            "engine encodes both with the same ones. Link both CLIP Text "
            "Encodes to the same CLIP.",
        )
    model: dict[str, float] = {}
    clip: dict[str, float] = {}
    for applied in sampled.model.loras:
        model[applied.lora] = model.get(applied.lora, 0) + applied.strength
    for applied in positive.loras:
        clip[applied.lora] = clip.get(applied.lora, 0) + applied.strength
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
        if "text_encoder" in parts and on_model != on_clip:
            raise _inexpressible(
                applied.node,
                f"{what} applies {applied.lora!r} at {on_model:g} to the "
                f"model and {on_clip:g} to the text encoder. It changes "
                "both, and Bloom’s engine applies it to both at one "
                "strength. Use Load LoRA with its two strengths equal.",
            )
        if "model" in parts and on_model:
            found.append((applied.node, applied.lora, on_model))
        elif on_clip and "text_encoder" in parts:
            found.append((applied.node, applied.lora, on_clip))
    return found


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
