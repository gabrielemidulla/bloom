"""Workflows: Bloom's own graph format, the node types and the validator.

A workflow is versioned JSON, inputs by name:

    {"bloom_workflow": 1, "name": "Portrait",
     "nodes": {"idea": {"type": "lab.text", "version": 1,
                        "inputs": {"text": "a portrait"},
                        "ui": {"x": 40, "y": 80}},
               "draw": {"type": "model.generate_image", "version": 1,
                        "inputs": {"prompt": {"from": "idea",
                                              "output": "text"}}}}}

An input holds a literal or a link to another node's output. Nodes are
model slots, Lab ops or classic nodes; `NODE_TYPES` lists them all, with
their sockets and how a person edits each literal. A classic node's
sockets are handles: a VAE Decode and the nodes feeding it through them
are one segment, which the executor sends to the model manager whole.
"""

from collections.abc import Callable, Iterator
import dataclasses
import math
import re
from typing import Annotated, Literal

import pydantic

FORMAT = 1
MAX_SEED = 2**31 - 1
# The Lab's own limits. A model's settings are the model manager's to
# check: the Lab passes its refusal on.
MAX_NODES = 200
# The most characters a literal may have.
MAX_TEXT = 20_000
# The most characters a saved workflow may have, every literal included.
MAX_DOCUMENT = 1_000_000
# The most characters a node's text output may have.
MAX_MADE_TEXT = 100_000
# The most model nodes one run may ask: each holds the one GPU for up to
# about a minute, so 16 keep a person's run to a quarter of an hour.
MAX_MODEL_NODES = 16

Name = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")
]
NodeId = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")
]
PictureId = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[0-9a-f]{64}$")
]
Socket = Literal[
    "text",
    "number",
    "image",
    "mask",
    "model",
    "clip",
    "vae",
    "conditioning",
    "latent",
]
# Sockets that name a value inside one model manager call: never data.
HANDLES: frozenset[Socket] = frozenset(
    {"model", "clip", "vae", "conditioning", "latent"}
)
# A placeholder of a template: `{subject}`.
FIELD = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
_PICTURE = re.compile(r"^[0-9a-f]{64}$")
_NODE_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


class Link(pydantic.BaseModel):
    """An input fed by another node's output.

    Attributes:
        from_: The node's id, as `from`.
        output: The name of its output.
    """

    model_config = pydantic.ConfigDict(
        extra="forbid", validate_by_name=True, serialize_by_alias=True
    )

    from_: NodeId = pydantic.Field(alias="from")
    output: Name


Value = Link | str | float | None


class Position(pydantic.BaseModel):
    """Where a node sits on the canvas, in canvas pixels."""

    model_config = pydantic.ConfigDict(extra="forbid")

    x: float = 0
    y: float = 0


class Node(pydantic.BaseModel):
    """A node of a workflow.

    Attributes:
        type: Its type, e.g. `model.chat`; see `GET /node-types`.
        version: The version of its type it was made with.
        inputs: Its inputs by name: a literal, or a link to an output.
        ui: Where it sits on the canvas.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    type: Annotated[str, pydantic.StringConstraints(max_length=80)]
    version: Annotated[int, pydantic.Field(ge=1)] = 1
    inputs: dict[str, Value] = {}
    ui: Position = Position()


class WorkflowIn(pydantic.BaseModel):
    """A workflow, as saved: its name and its nodes.

    Attributes:
        bloom_workflow: The format's version, 1.
        name: Its name, for people.
        nodes: Its nodes, by id.
    """

    model_config = pydantic.ConfigDict(extra="forbid")

    bloom_workflow: Literal[1] = FORMAT
    name: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, min_length=1, max_length=200
        ),
    ]
    nodes: dict[str, Node] = {}


class Choice(pydantic.BaseModel):
    """One of a field's choices: what is saved, and what people read."""

    value: str
    label: str


class Field(pydantic.BaseModel):
    """How a person sets an input's literal.

    Attributes:
        kind: `text` (one line), `long_text`, `number`, `choice`,
            `picture` (one the person uploaded) or `lora` (the id of a
            LoRA in the library, one the painter's model takes; see
            `GET /loras`).
        default: What it is when left empty, if anything.
        minimum: The least a number may be.
        maximum: The most a number may be.
        integer: A number must be whole.
        choices: What a `choice` may be. Empty for `sampler` and
            `scheduler`, whose choices are the painter's model's.
        placeholder: Shown in it while empty.
        max_length: The most characters a text may have.
    """

    kind: Literal["text", "long_text", "number", "choice", "picture", "lora"]
    default: str | float | None = None
    minimum: float | None = None
    maximum: float | None = None
    integer: bool = False
    choices: list[Choice] = []
    placeholder: str | None = None
    max_length: int | None = None


class InputSpec(pydantic.BaseModel):
    """An input of a node type.

    Attributes:
        name: Its name in a workflow.
        label: Its name for people.
        type: The socket an output may feed it through; null if it takes
            a literal only.
        field: How a person sets its literal; null if it is fed only.
        required: A run needs it.
        feature: The painter's model feature it needs, e.g. `steps`;
            the canvas shows it only where the model declares it.
    """

    name: str
    label: str
    type: Socket | None = None
    field: Field | None = None
    required: bool = False
    feature: str | None = None


class OutputSpec(pydantic.BaseModel):
    """An output of a node type: its name, label and socket."""

    name: str
    label: str
    type: Socket


class NodeType(pydantic.BaseModel):
    """What a node of this type takes, makes and means.

    Attributes:
        type: Its id: `lab.*` for Lab ops, `model.*` for model nodes,
            `sd.*` for ComfyUI's classic nodes.
        version: Its current version.
        title: Its name for people.
        category: Where the menu lists it.
        description: What it does, in a sentence.
        inputs: Its inputs.
        outputs: Its outputs.
        slot: The model slot a model node uses.
        template_fields: Each `{field}` of its `template` input becomes
            a `text` input of that name.
        aliases: Other names it is found by: ComfyUI's for its nodes.
        cached: Its result is kept, and reused while what it takes is the
            same; the rest cost less than a lookup, or act each time.
        seeded: It is asked again each run unless given a seed.
        advanced: It is one of ComfyUI's classic, latent-level nodes; the
            menu lists it apart from the rest.
    """

    type: str
    version: int = 1
    title: str
    category: Literal[
        "Text",
        "Numbers",
        "Pictures",
        "Masks",
        "Models",
        "Loaders",
        "Conditioning",
        "Sampling",
        "Latent",
    ]
    description: str
    inputs: list[InputSpec] = []
    outputs: list[OutputSpec] = []
    slot: str | None = None
    template_fields: bool = False
    aliases: list[str] = []
    cached: bool = False
    seeded: bool = False
    advanced: bool = False

    @pydantic.computed_field
    @property
    def folded(self) -> bool:
        """It gives handles only: it runs in the calls they reach."""
        outputs = self.outputs
        return bool(outputs) and all(o.type in HANDLES for o in outputs)


def _number(
    minimum: float | None = None,
    maximum: float | None = None,
    *,
    integer: bool = False,
    default: float | None = None,
    placeholder: str | None = None,
) -> Field:
    return Field(
        kind="number",
        minimum=minimum,
        maximum=maximum,
        integer=integer,
        default=default,
        placeholder=placeholder,
    )


def _text(placeholder: str | None = None) -> Field:
    return Field(kind="long_text", placeholder=placeholder, max_length=MAX_TEXT)


def _choice(*values: str) -> Field:
    """A choice of ComfyUI's values, as it shows them; the first first."""
    return Field(
        kind="choice",
        default=values[0],
        choices=[Choice(value=value, label=value) for value in values],
    )


def _whole(name: str, label: str, default: int, least: int) -> InputSpec:
    """A whole number of pixels, up to ComfyUI's largest."""
    return InputSpec(
        name=name,
        label=label,
        type="number",
        field=_number(least, MAX_RESOLUTION, integer=True, default=default),
        required=True,
    )


def _picture_in(name: str) -> InputSpec:
    return InputSpec(name=name, label="Picture", type="image", required=True)


def _mask_in(name: str, label: str = "Mask") -> InputSpec:
    return InputSpec(name=name, label=label, type="mask", required=True)


def _shift(default: float) -> InputSpec:
    return InputSpec(
        name="shift",
        label="Shift",
        type="number",
        field=_number(minimum=0.01, maximum=100, default=default),
    )


# ComfyUI's largest side; what the Lab makes is held to `media`'s pixels.
MAX_RESOLUTION = 16384
_PICTURE_OUT = OutputSpec(name="image", label="Picture", type="image")
_MASK_OUT = OutputSpec(name="mask", label="Mask", type="mask")
_LATENT_IN = InputSpec(
    name="samples", label="Latent", type="latent", required=True
)
_LATENT_OUT = OutputSpec(name="latent", label="Latent", type="latent")
_LATENT_METHOD = InputSpec(
    name="upscale_method",
    label="Method",
    field=_choice("nearest-exact", "bilinear", "area", "bicubic", "bislerp"),
)
_MODEL_IN = InputSpec(name="model", label="Model", type="model", required=True)
_MODEL_OUT = OutputSpec(name="model", label="Model", type="model")
_CONDITIONING_OUT = OutputSpec(
    name="conditioning", label="Conditioning", type="conditioning"
)
_MODELS_OWN = "Model’s own"
_SIDE = _number(integer=True, placeholder=_MODELS_OWN)
_LATENT_SIDE = _number(16, 4096, integer=True, placeholder=_MODELS_OWN)
# As ComfyUI's Load LoRA: 1 as trained, 0 not at all, below 0 the
# opposite way.
_STRENGTH = _number(-100, 100, default=1)
_LORA = InputSpec(
    name="lora_name",
    label="LoRA",
    # A library entry's id, as the model manager names it.
    field=Field(kind="lora", max_length=64),
    required=True,
)
_REFERENCES = [
    InputSpec(
        name=f"reference_{index}",
        label=f"Reference {index}",
        type="image",
        feature="ref_images",
    )
    for index in range(1, 5)
]

NODE_TYPES: list[NodeType] = [
    NodeType(
        type="lab.text",
        title="Text",
        category="Text",
        description="A piece of text you write.",
        inputs=[
            InputSpec(
                name="text",
                label="Text",
                field=_text("Write something"),
                required=True,
            )
        ],
        outputs=[OutputSpec(name="text", label="Text", type="text")],
    ),
    NodeType(
        type="lab.template",
        title="Template",
        category="Text",
        description=(
            "Text with fields: each {name} in it becomes an input, "
            "filled in when it runs."
        ),
        inputs=[
            InputSpec(
                name="template",
                label="Template",
                field=_text("A {subject} in the style of {style}"),
                required=True,
            )
        ],
        outputs=[OutputSpec(name="text", label="Text", type="text")],
        template_fields=True,
    ),
    NodeType(
        type="lab.number",
        title="Number",
        category="Numbers",
        description="A number you choose.",
        inputs=[
            InputSpec(
                name="value",
                label="Number",
                field=_number(default=0),
                required=True,
            )
        ],
        outputs=[OutputSpec(name="number", label="Number", type="number")],
    ),
    NodeType(
        type="lab.seed",
        title="Seed",
        category="Numbers",
        description=(
            "A seed for pictures: the one you set, or a new one at each "
            "run when left empty."
        ),
        inputs=[
            InputSpec(
                name="seed",
                label="Seed",
                field=_number(
                    0, MAX_SEED, integer=True, placeholder="New each run"
                ),
            )
        ],
        outputs=[OutputSpec(name="seed", label="Seed", type="number")],
    ),
    NodeType(
        type="lab.picture",
        title="Picture",
        category="Pictures",
        description="A picture you upload.",
        inputs=[
            InputSpec(
                name="picture",
                label="Picture",
                field=Field(kind="picture"),
                required=True,
            )
        ],
        outputs=[OutputSpec(name="image", label="Picture", type="image")],
        aliases=["Load Image", "LoadImage"],
    ),
    NodeType(
        type="lab.resize",
        cached=True,
        title="Resize",
        category="Pictures",
        description=(
            "Makes a picture a given size: fits it inside, fills it and "
            "crops the rest, or stretches it."
        ),
        inputs=[
            InputSpec(
                name="image", label="Picture", type="image", required=True
            ),
            InputSpec(
                name="width",
                label="Width",
                type="number",
                field=_number(16, 4096, integer=True, default=1024),
                required=True,
            ),
            InputSpec(
                name="height",
                label="Height",
                type="number",
                field=_number(16, 4096, integer=True, default=1024),
                required=True,
            ),
            InputSpec(
                name="mode",
                label="How",
                field=Field(
                    kind="choice",
                    default="fill",
                    choices=[
                        Choice(value="fill", label="Fill and crop"),
                        Choice(value="fit", label="Fit inside"),
                        Choice(value="stretch", label="Stretch"),
                    ],
                ),
            ),
        ],
        outputs=[OutputSpec(name="image", label="Picture", type="image")],
        aliases=["Upscale Image", "ImageScale"],
    ),
    NodeType(
        type="lab.save_image",
        version=2,
        title="Save to gallery",
        category="Pictures",
        description="Keeps a picture in the Lab’s gallery.",
        inputs=[
            InputSpec(
                name="images", label="Picture", type="image", required=True
            )
        ],
        aliases=["Save Image", "SaveImage"],
    ),
    NodeType(
        type="lab.preview_image",
        title="Preview",
        category="Pictures",
        description="Shows a picture here, without keeping it.",
        inputs=[
            InputSpec(
                name="images", label="Picture", type="image", required=True
            )
        ],
        aliases=["Preview Image", "PreviewImage"],
    ),
    NodeType(
        type="lab.crop",
        cached=True,
        title="Crop Image",
        category="Pictures",
        description=(
            "A part of a picture: its size, from its top-left corner. What "
            "runs off the picture is left out."
        ),
        inputs=[
            _picture_in("image"),
            _whole("width", "Width", 512, 1),
            _whole("height", "Height", 512, 1),
            _whole("x", "X", 0, 0),
            _whole("y", "Y", 0, 0),
        ],
        outputs=[_PICTURE_OUT],
        aliases=["ImageCrop", "Trim"],
    ),
    NodeType(
        type="lab.scale_by",
        cached=True,
        title="Upscale Image By",
        category="Pictures",
        description="A picture with each side times a factor, rounded.",
        inputs=[
            _picture_in("image"),
            InputSpec(
                name="upscale_method",
                label="Method",
                field=_choice(
                    "nearest-exact", "bilinear", "area", "bicubic", "lanczos"
                ),
            ),
            InputSpec(
                name="scale_by",
                label="Scale by",
                type="number",
                field=_number(0.01, 8, default=1),
                required=True,
            ),
        ],
        outputs=[_PICTURE_OUT],
        aliases=["ImageScaleBy", "Scale By"],
    ),
    NodeType(
        type="lab.invert",
        cached=True,
        title="Invert Image Colors",
        category="Pictures",
        description="A picture's negative: each colour turned around.",
        inputs=[_picture_in("image")],
        outputs=[_PICTURE_OUT],
        aliases=["ImageInvert", "Image Invert"],
    ),
    NodeType(
        type="lab.blend",
        cached=True,
        title="Blend Images",
        category="Pictures",
        description=(
            "The second picture over the first, part of the way. A second "
            "of another size is fitted to the first's, cropped from the "
            "centre."
        ),
        inputs=[
            InputSpec(
                name="image1", label="Picture", type="image", required=True
            ),
            InputSpec(
                name="image2", label="Over it", type="image", required=True
            ),
            InputSpec(
                name="blend_factor",
                label="Factor",
                type="number",
                field=_number(0, 1, default=0.5),
                required=True,
            ),
            InputSpec(
                name="blend_mode",
                label="Mode",
                field=_choice(
                    "normal",
                    "multiply",
                    "screen",
                    "overlay",
                    "soft_light",
                    "difference",
                ),
            ),
        ],
        outputs=[_PICTURE_OUT],
        aliases=["ImageBlend", "Mix images"],
    ),
    NodeType(
        type="lab.pad_for_outpaint",
        cached=True,
        title="Pad Image for Outpainting",
        category="Pictures",
        description=(
            "Grey margins around a picture, and a mask over them to paint "
            "them in, feathered into the picture."
        ),
        inputs=[
            _picture_in("image"),
            _whole("left", "Left", 0, 0),
            _whole("top", "Top", 0, 0),
            _whole("right", "Right", 0, 0),
            _whole("bottom", "Bottom", 0, 0),
            _whole("feathering", "Feather", 40, 0),
        ],
        outputs=[_PICTURE_OUT, _MASK_OUT],
        aliases=["ImagePadForOutpaint", "Outpaint"],
    ),
    NodeType(
        type="lab.solid_mask",
        cached=True,
        title="Create Solid Mask",
        category="Masks",
        description="A mask of one value everywhere: 1 is white, 0 black.",
        inputs=[
            InputSpec(
                name="value",
                label="Value",
                type="number",
                field=_number(0, 1, default=1),
                required=True,
            ),
            _whole("width", "Width", 512, 1),
            _whole("height", "Height", 512, 1),
        ],
        outputs=[_MASK_OUT],
        aliases=["SolidMask", "Solid Mask"],
    ),
    NodeType(
        type="lab.invert_mask",
        cached=True,
        title="Invert Mask",
        category="Masks",
        description="A mask turned around: white becomes black.",
        inputs=[_mask_in("mask")],
        outputs=[_MASK_OUT],
        aliases=["InvertMask", "Reverse mask"],
    ),
    NodeType(
        type="lab.grow_mask",
        cached=True,
        title="Grow Mask",
        category="Masks",
        description=(
            "A mask grown by some pixels, or shrunk when negative; with "
            "tapered corners it grows round rather than square."
        ),
        inputs=[
            _mask_in("mask"),
            InputSpec(
                name="expand",
                label="Expand",
                type="number",
                field=_number(
                    -MAX_RESOLUTION, MAX_RESOLUTION, integer=True, default=0
                ),
                required=True,
            ),
            InputSpec(
                name="tapered_corners",
                label="Tapered",
                field=Field(
                    kind="choice",
                    default="true",
                    choices=[
                        Choice(value="true", label="Yes"),
                        Choice(value="false", label="No"),
                    ],
                ),
            ),
        ],
        outputs=[_MASK_OUT],
        aliases=["GrowMask", "Expand mask", "Shrink mask"],
    ),
    NodeType(
        type="lab.feather_mask",
        cached=True,
        title="Feather Mask",
        category="Masks",
        description="A mask fading to black over some pixels at each edge.",
        inputs=[
            _mask_in("mask"),
            _whole("left", "Left", 0, 0),
            _whole("top", "Top", 0, 0),
            _whole("right", "Right", 0, 0),
            _whole("bottom", "Bottom", 0, 0),
        ],
        outputs=[_MASK_OUT],
        aliases=["FeatherMask", "Soft edge mask"],
    ),
    NodeType(
        type="lab.composite_masks",
        cached=True,
        title="Combine Masks",
        category="Masks",
        description=(
            "A mask placed on another and combined with what is under it; "
            "the result is the size of the one under."
        ),
        inputs=[
            _mask_in("destination", "Under"),
            _mask_in("source", "Over"),
            _whole("x", "X", 0, 0),
            _whole("y", "Y", 0, 0),
            InputSpec(
                name="operation",
                label="Operation",
                field=_choice(
                    "multiply", "add", "subtract", "and", "or", "xor"
                ),
            ),
        ],
        outputs=[_MASK_OUT],
        aliases=["MaskComposite", "Mask Composite"],
    ),
    NodeType(
        type="lab.threshold_mask",
        cached=True,
        title="Threshold Mask",
        category="Masks",
        description="A mask made black and white: white above a value.",
        inputs=[
            _mask_in("mask"),
            InputSpec(
                name="value",
                label="Value",
                type="number",
                field=_number(0, 1, default=0.5),
                required=True,
            ),
        ],
        outputs=[_MASK_OUT],
        aliases=["ThresholdMask", "Binary mask"],
    ),
    NodeType(
        type="lab.image_to_mask",
        cached=True,
        title="Convert Image to Mask",
        category="Masks",
        description="One of a picture's colours, as a mask.",
        inputs=[
            _picture_in("image"),
            InputSpec(
                name="channel",
                label="Channel",
                field=_choice("red", "green", "blue"),
            ),
        ],
        outputs=[_MASK_OUT],
        aliases=["ImageToMask", "Image To Mask"],
    ),
    NodeType(
        type="lab.mask_to_image",
        cached=True,
        title="Convert Mask to Image",
        category="Masks",
        description="A mask as a grey picture.",
        inputs=[_mask_in("mask")],
        outputs=[_PICTURE_OUT],
        aliases=["MaskToImage", "Mask To Image"],
    ),
    NodeType(
        type="model.chat",
        cached=True,
        seeded=True,
        title="Chat",
        category="Models",
        description=(
            "Asks the Lab’s chat model and gives its answer, without "
            "thinking first. With a seed, the same question gets the same "
            "answer."
        ),
        inputs=[
            InputSpec(
                name="prompt",
                label="Prompt",
                type="text",
                field=_text("What to ask"),
                required=True,
            ),
            InputSpec(
                name="instructions",
                label="Instructions",
                type="text",
                field=_text("How to answer, e.g. in one short paragraph"),
            ),
            InputSpec(
                name="seed",
                label="Seed",
                type="number",
                field=_number(0, MAX_SEED, integer=True, placeholder="Random"),
            ),
        ],
        outputs=[OutputSpec(name="text", label="Answer", type="text")],
        slot="writer",
    ),
    NodeType(
        type="model.generate_image",
        cached=True,
        seeded=True,
        title="Generate image",
        category="Models",
        description=(
            "Draws a picture with the Lab’s image model, with the "
            "settings that model takes."
        ),
        inputs=[
            InputSpec(
                name="prompt",
                label="Prompt",
                type="text",
                field=_text("What to draw"),
                required=True,
            ),
            InputSpec(
                name="negative_prompt",
                label="Avoid",
                type="text",
                field=_text("What to keep out"),
                feature="negative_prompt",
            ),
            InputSpec(name="width", label="Width", type="number", field=_SIDE),
            InputSpec(
                name="height", label="Height", type="number", field=_SIDE
            ),
            InputSpec(
                name="seed",
                label="Seed",
                type="number",
                field=_number(0, MAX_SEED, integer=True, placeholder="Random"),
            ),
            InputSpec(
                name="steps",
                label="Steps",
                type="number",
                field=_number(integer=True, placeholder=_MODELS_OWN),
                feature="steps",
            ),
            InputSpec(
                name="cfg_scale",
                label="CFG scale",
                type="number",
                field=_number(placeholder=_MODELS_OWN),
                feature="cfg_scale",
            ),
            InputSpec(
                name="guidance",
                label="Guidance",
                type="number",
                field=_number(placeholder=_MODELS_OWN),
                feature="guidance",
            ),
            InputSpec(
                name="sampler",
                label="Sampler",
                field=Field(kind="choice"),
                feature="sampler",
            ),
            InputSpec(
                name="scheduler",
                label="Scheduler",
                field=Field(kind="choice"),
                feature="scheduler",
            ),
            InputSpec(
                name="init_image",
                label="Starting picture",
                type="image",
                feature="init_image",
            ),
            InputSpec(
                name="strength",
                label="Strength",
                type="number",
                field=_number(placeholder=_MODELS_OWN),
                feature="init_image",
            ),
            *_REFERENCES,
        ],
        outputs=[
            OutputSpec(name="image", label="Picture", type="image"),
            OutputSpec(name="seed", label="Seed", type="number"),
        ],
        slot="painter",
    ),
    NodeType(
        type="sd.load_checkpoint",
        advanced=True,
        title="Load Checkpoint",
        category="Loaders",
        description=(
            "The Lab’s image model, as its diffusion model, text encoder "
            "and VAE."
        ),
        outputs=[
            OutputSpec(name="model", label="Model", type="model"),
            OutputSpec(name="clip", label="CLIP", type="clip"),
            OutputSpec(name="vae", label="VAE", type="vae"),
        ],
        aliases=["CheckpointLoaderSimple"],
    ),
    NodeType(
        type="sd.load_lora",
        advanced=True,
        title="Load LoRA",
        category="Loaders",
        description=(
            "Changes the model and its text encoder with a LoRA from the "
            "library. Chain several to draw with each."
        ),
        inputs=[
            InputSpec(name="model", label="Model", type="model", required=True),
            InputSpec(name="clip", label="CLIP", type="clip", required=True),
            _LORA,
            InputSpec(
                name="strength_model",
                label="Model strength",
                type="number",
                field=_STRENGTH,
            ),
            InputSpec(
                name="strength_clip",
                label="CLIP strength",
                type="number",
                field=_STRENGTH,
            ),
        ],
        outputs=[
            OutputSpec(name="model", label="Model", type="model"),
            OutputSpec(name="clip", label="CLIP", type="clip"),
        ],
        aliases=["LoraLoader"],
    ),
    NodeType(
        type="sd.load_lora_model_only",
        advanced=True,
        title="Load LoRA (model only)",
        category="Loaders",
        description=(
            "Changes the model, and not its text encoder, with a LoRA from "
            "the library."
        ),
        inputs=[
            InputSpec(name="model", label="Model", type="model", required=True),
            _LORA,
            InputSpec(
                name="strength_model",
                label="Strength",
                type="number",
                field=_STRENGTH,
            ),
        ],
        outputs=[OutputSpec(name="model", label="Model", type="model")],
        aliases=["LoraLoaderModelOnly"],
    ),
    NodeType(
        type="sd.encode_prompt",
        advanced=True,
        title="CLIP Text Encode",
        category="Conditioning",
        description=(
            "A prompt for a KSampler: what to draw, or what to keep out. "
            "Empty is none."
        ),
        inputs=[
            InputSpec(name="clip", label="CLIP", type="clip", required=True),
            InputSpec(
                name="text",
                label="Text",
                type="text",
                field=_text("What to draw, or what to keep out"),
            ),
        ],
        outputs=[
            OutputSpec(
                name="conditioning", label="Conditioning", type="conditioning"
            )
        ],
        aliases=["CLIPTextEncode", "Prompt"],
    ),
    NodeType(
        type="sd.empty_latent",
        advanced=True,
        title="Empty Latent Image",
        category="Latent",
        description=(
            "Noise the size of the picture, for a KSampler to start from. "
            "One side alone makes a square."
        ),
        inputs=[
            InputSpec(
                name="width", label="Width", type="number", field=_LATENT_SIDE
            ),
            InputSpec(
                name="height", label="Height", type="number", field=_LATENT_SIDE
            ),
        ],
        outputs=[OutputSpec(name="latent", label="Latent", type="latent")],
        aliases=["EmptyLatentImage", "EmptySD3LatentImage"],
    ),
    NodeType(
        type="sd.sampler",
        advanced=True,
        seeded=True,
        title="KSampler",
        category="Sampling",
        description=(
            "Samples a latent from noise or a picture, guided by a prompt "
            "and a negative. Below 1, denoise runs that part of a longer "
            "schedule."
        ),
        inputs=[
            InputSpec(name="model", label="Model", type="model", required=True),
            InputSpec(
                name="positive",
                label="Positive",
                type="conditioning",
                required=True,
            ),
            InputSpec(
                name="negative",
                label="Negative",
                type="conditioning",
                required=True,
            ),
            InputSpec(
                name="latent_image",
                label="Latent",
                type="latent",
                required=True,
            ),
            InputSpec(
                name="seed",
                label="Seed",
                type="number",
                field=_number(0, MAX_SEED, integer=True, placeholder="Random"),
            ),
            InputSpec(
                name="steps",
                label="Steps",
                type="number",
                field=_number(1, 100, integer=True, placeholder=_MODELS_OWN),
                feature="steps",
            ),
            InputSpec(
                name="cfg",
                label="CFG",
                type="number",
                field=_number(1, 30, placeholder=_MODELS_OWN),
                feature="cfg_scale",
            ),
            InputSpec(
                name="sampler_name",
                label="Sampler",
                field=Field(kind="choice"),
                feature="sampler",
            ),
            InputSpec(
                name="scheduler",
                label="Scheduler",
                field=Field(kind="choice"),
                feature="scheduler",
            ),
            InputSpec(
                name="denoise",
                label="Denoise",
                type="number",
                field=_number(0.01, 1, default=1),
            ),
        ],
        outputs=[OutputSpec(name="latent", label="Latent", type="latent")],
        aliases=["KSampler"],
    ),
    NodeType(
        type="sd.vae_encode",
        advanced=True,
        title="VAE Encode",
        category="Latent",
        description="A picture as a latent, for a KSampler to start from.",
        inputs=[
            InputSpec(
                name="pixels", label="Picture", type="image", required=True
            ),
            InputSpec(name="vae", label="VAE", type="vae", required=True),
        ],
        outputs=[OutputSpec(name="latent", label="Latent", type="latent")],
        aliases=["VAEEncode"],
    ),
    NodeType(
        type="sd.vae_encode_inpaint",
        advanced=True,
        title="VAE Encode (for Inpainting)",
        category="Latent",
        description=(
            "A picture as a latent to repaint where the mask is white: "
            "greyed there first, and the mask grown to blend it in."
        ),
        inputs=[
            InputSpec(
                name="pixels", label="Picture", type="image", required=True
            ),
            InputSpec(name="vae", label="VAE", type="vae", required=True),
            _mask_in("mask"),
            InputSpec(
                name="grow_mask_by",
                label="Grow by",
                type="number",
                field=_number(0, 64, integer=True, default=6),
            ),
        ],
        outputs=[_LATENT_OUT],
        aliases=["VAEEncodeForInpaint", "Inpaint"],
    ),
    NodeType(
        type="sd.set_latent_noise_mask",
        advanced=True,
        title="Set Latent Noise Mask",
        category="Latent",
        description=(
            "A latent a KSampler changes only where the mask is white, "
            "keeping the rest."
        ),
        inputs=[_LATENT_IN, _mask_in("mask")],
        outputs=[_LATENT_OUT],
        aliases=["SetLatentNoiseMask", "Inpaint"],
    ),
    NodeType(
        type="sd.latent_upscale",
        advanced=True,
        title="Upscale Latent",
        category="Latent",
        description=(
            "A latent enlarged to a size, for a second KSampler to finish. "
            "A side of 0 keeps the proportion."
        ),
        inputs=[
            _LATENT_IN,
            _LATENT_METHOD,
            InputSpec(
                name="width",
                label="Width",
                type="number",
                field=_number(0, MAX_RESOLUTION, integer=True, default=512),
            ),
            InputSpec(
                name="height",
                label="Height",
                type="number",
                field=_number(0, MAX_RESOLUTION, integer=True, default=512),
            ),
            InputSpec(
                name="crop",
                label="Crop",
                field=_choice("disabled", "center"),
            ),
        ],
        outputs=[_LATENT_OUT],
        aliases=["LatentUpscale", "Hires fix"],
    ),
    NodeType(
        type="sd.latent_upscale_by",
        advanced=True,
        title="Upscale Latent By",
        category="Latent",
        description=(
            "A latent with each side times a factor, for a second KSampler "
            "to finish."
        ),
        inputs=[
            _LATENT_IN,
            _LATENT_METHOD,
            InputSpec(
                name="scale_by",
                label="Scale by",
                type="number",
                field=_number(0.01, 8, default=1.5),
            ),
        ],
        outputs=[_LATENT_OUT],
        aliases=["LatentUpscaleBy", "Hires fix"],
    ),
    NodeType(
        type="sd.clip_set_last_layer",
        advanced=True,
        title="CLIP Set Last Layer",
        category="Conditioning",
        description=(
            "A text encoder that stops at an earlier layer: -2 is the "
            "one before the last, as many models expect."
        ),
        inputs=[
            InputSpec(name="clip", label="CLIP", type="clip", required=True),
            InputSpec(
                name="stop_at_clip_layer",
                label="Layer",
                type="number",
                field=_number(-24, -1, integer=True, default=-1),
            ),
        ],
        outputs=[OutputSpec(name="clip", label="CLIP", type="clip")],
        aliases=["CLIPSetLastLayer", "Clip skip"],
    ),
    NodeType(
        type="sd.model_sampling_sd3",
        advanced=True,
        title="Model Sampling SD3",
        category="Sampling",
        description=(
            "A model whose schedule is shifted toward noise, as SD3’s is. "
            "Only for a model that samples that way."
        ),
        inputs=[_MODEL_IN, _shift(3)],
        outputs=[_MODEL_OUT],
        aliases=["ModelSamplingSD3", "Shift"],
    ),
    NodeType(
        type="sd.model_sampling_auraflow",
        advanced=True,
        title="Model Sampling AuraFlow",
        category="Sampling",
        description=(
            "A model whose schedule is shifted toward noise, as "
            "AuraFlow’s is. Only for a model that samples that way."
        ),
        inputs=[_MODEL_IN, _shift(1.73)],
        outputs=[_MODEL_OUT],
        aliases=["ModelSamplingAuraFlow", "Shift"],
    ),
    NodeType(
        type="sd.model_sampling_flux",
        advanced=True,
        title="Model Sampling Flux",
        category="Sampling",
        description=(
            "A model whose schedule is shifted by the picture’s size, as "
            "Flux’s is. Only for a model that samples that way."
        ),
        inputs=[
            _MODEL_IN,
            InputSpec(
                name="max_shift",
                label="Max",
                type="number",
                field=_number(0, 100, default=1.15),
            ),
            InputSpec(
                name="base_shift",
                label="Base",
                type="number",
                field=_number(0, 100, default=0.5),
            ),
            InputSpec(
                name="width",
                label="Width",
                type="number",
                field=_number(16, MAX_RESOLUTION, integer=True, default=1024),
            ),
            InputSpec(
                name="height",
                label="Height",
                type="number",
                field=_number(16, MAX_RESOLUTION, integer=True, default=1024),
            ),
        ],
        outputs=[_MODEL_OUT],
        aliases=["ModelSamplingFlux", "Shift"],
    ),
    NodeType(
        type="sd.flux_guidance",
        advanced=True,
        title="Flux Guidance",
        category="Conditioning",
        description=(
            "A prompt with the guidance a distilled model such as Flux "
            "takes in place of a CFG scale."
        ),
        inputs=[
            InputSpec(
                name="conditioning",
                label="Conditioning",
                type="conditioning",
                required=True,
            ),
            InputSpec(
                name="guidance",
                label="Guidance",
                type="number",
                field=_number(0, 100, default=3.5),
            ),
        ],
        outputs=[_CONDITIONING_OUT],
        aliases=["FluxGuidance"],
    ),
    NodeType(
        type="sd.vae_decode",
        advanced=True,
        cached=True,
        title="VAE Decode",
        category="Latent",
        description=(
            "Draws the picture the nodes feeding it describe, with the "
            "Lab’s image model."
        ),
        inputs=[
            InputSpec(
                name="samples", label="Latent", type="latent", required=True
            ),
            InputSpec(name="vae", label="VAE", type="vae", required=True),
        ],
        outputs=[OutputSpec(name="image", label="Picture", type="image")],
        slot="painter",
        aliases=["VAEDecode"],
    ),
]
TYPES: dict[str, NodeType] = {spec.type: spec for spec in NODE_TYPES}
# The step from each version of a type to the next, by type and version:
# a workflow saved before is read as if made now.
MIGRATIONS: dict[tuple[str, int], Callable[[Node], Node]] = {
    # ComfyUI's name for Save Image's input, so its workflows map by name.
    ("lab.save_image", 1): lambda node: _renamed(node, image="images"),
}


def _renamed(node: Node, **names: str) -> Node:
    """A node with inputs renamed, `old="new"`.

    An input whose new name is taken keeps its old one, so it is not lost:
    `validate` then names it as an input the type no longer has.
    """
    inputs = {
        name if names.get(name) in node.inputs else names.get(name, name): value
        for name, value in node.inputs.items()
    }
    return node.model_copy(update={"inputs": inputs})


def migrate(document: WorkflowIn) -> WorkflowIn:
    """A workflow with each node brought to its type's current version.

    A node of an unknown type, or of a newer version than the Lab knows,
    is left as it is: `validate` says so.
    """
    nodes = {}
    for node_id, saved in document.nodes.items():
        node, spec = saved, TYPES.get(saved.type)
        while spec and node.version < spec.version:
            step = MIGRATIONS[(node.type, node.version)]
            node = step(node).model_copy(update={"version": node.version + 1})
        nodes[node_id] = node
    return document.model_copy(update={"nodes": nodes})


def template_fields(template: object) -> list[str]:
    """The fields a template names, in order, each once."""
    if not isinstance(template, str):
        return []
    return list(dict.fromkeys(FIELD.findall(template)))


def inputs_of(node: Node) -> dict[str, InputSpec]:
    """A node's inputs by name, its template's fields included.

    A field named as a declared input is not one: `validate` says so.
    """
    spec = TYPES[node.type]
    found = {each.name: each for each in spec.inputs}
    if spec.template_fields:
        for name in template_fields(node.inputs.get("template")):
            found.setdefault(
                name,
                InputSpec(name=name, label=name, type="text", required=True),
            )
    return found


def connects(output: Socket, into: Socket) -> bool:
    """Whether an output of one socket may feed an input of another."""
    return output == into or (output, into) == ("number", "text")


class Problem(pydantic.BaseModel):
    """What is wrong with a workflow, at one node.

    Attributes:
        node: The node's id.
        input: The input's name, when it is about one.
        code: A stable code, e.g. `type_mismatch`.
        detail: What is wrong and what to do, for people.
    """

    node: str
    input: str | None = None
    code: str
    detail: str


@dataclasses.dataclass
class _Check:
    workflow: WorkflowIn
    complete: bool
    problems: list[Problem] = dataclasses.field(default_factory=list)

    def add(self, node: str, code: str, detail: str, name: str | None = None):
        self.problems.append(
            Problem(node=node, input=name, code=code, detail=detail)
        )


def validate(workflow: WorkflowIn, *, complete: bool) -> list[Problem]:
    """Says what is wrong with a workflow, node by node.

    Args:
        workflow: The workflow.
        complete: It is about to run: every required input must be set.

    Returns:
        Its problems, in node order; empty when there are none.
    """
    check = _Check(workflow, complete)
    if len(workflow.nodes) > MAX_NODES:
        check.add(
            "",
            "too_large",
            f"A workflow may have at most {MAX_NODES} nodes. Split it in two.",
        )
        return check.problems
    if len(workflow.model_dump_json()) > MAX_DOCUMENT:
        check.add(
            "",
            "too_large",
            f"A workflow may have at most {MAX_DOCUMENT:,} characters, "
            "every text in it included. Shorten its longest texts.",
        )
        return check.problems
    for node_id, node in workflow.nodes.items():
        if _NODE_ID.match(node_id):
            _check_node(check, node_id, node)
        else:
            check.add(
                node_id[:40],
                "invalid_node_id",
                "A node’s id is up to 40 lowercase letters, digits and _, "
                "starting with a letter. Rename it.",
            )
    if not check.problems:
        for node_id in _cycle(workflow):
            check.add(
                node_id,
                "cycle",
                "This node feeds itself through others. Remove one of the "
                "connections in the loop.",
            )
    return check.problems


def _check_node(check: _Check, node_id: str, node: Node) -> None:
    spec = TYPES.get(node.type)
    if spec is None or node.version > spec.version:
        check.add(
            node_id,
            "unknown_node_type",
            f"This Lab has no node “{node.type}”"
            + (" of this version" if spec else "")
            + ". Remove it, or update Bloom.",
        )
        return
    inputs = inputs_of(node)
    if spec.template_fields:
        declared = {each.name for each in spec.inputs}
        for name in template_fields(node.inputs.get("template")):
            if name in declared:
                check.add(
                    node_id,
                    "invalid_value",
                    f"A template’s field may not be called {{{name}}}. "
                    "Rename it.",
                    name,
                )
    for name, value in node.inputs.items():
        each = inputs.get(name)
        if each is None:
            check.add(
                node_id,
                "unknown_input",
                f"“{spec.title}” has no input “{name}”. Remove it.",
                name,
            )
        elif isinstance(value, Link):
            _check_link(check, node_id, each, value)
        elif value is not None:
            _check_literal(check, node_id, each, value)
    if check.complete:
        for each in inputs.values():
            if each.required and _unset(node.inputs.get(each.name), each):
                check.add(
                    node_id,
                    "missing_input",
                    f"“{spec.title}” needs its {_within(each.label)}"
                    + (" connected." if each.field is None else "."),
                    each.name,
                )


def _unset(value: Value, spec: InputSpec) -> bool:
    if value is None or value == "":
        return spec.field is None or spec.field.default is None
    return False


def _check_link(
    check: _Check, node_id: str, spec: InputSpec, link: Link
) -> None:
    source = check.workflow.nodes.get(link.from_)
    if spec.type is None:
        check.add(
            node_id,
            "invalid_value",
            f"{spec.label} cannot be connected; set it on the node.",
            spec.name,
        )
        return
    if source is None:
        check.add(
            node_id,
            "missing_node",
            f"{spec.label} is connected to “{link.from_}”, which is not "
            "in this workflow. Connect it again.",
            spec.name,
        )
        return
    source_type = TYPES.get(source.type)
    if source_type is None:
        return  # Said at that node.
    output = next(
        (each for each in source_type.outputs if each.name == link.output),
        None,
    )
    if output is None:
        check.add(
            node_id,
            "unknown_output",
            f"“{link.from_}” has no output “{link.output}”. Connect "
            f"{_within(spec.label)} again.",
            spec.name,
        )
    elif not connects(output.type, spec.type):
        check.add(
            node_id,
            "type_mismatch",
            f"{spec.label} takes {_A[spec.type]}, and “{link.from_}” gives "
            f"{_A[output.type]}. Connect another output.",
            spec.name,
        )


def _within(label: str) -> str:
    """A label inside a sentence: lowercase, but CLIP, VAE, LoRA kept."""
    first = label.split(" ", 1)[0]
    if any(letter.isupper() for letter in first[1:]):
        return label
    return label[:1].lower() + label[1:]


_A: dict[Socket, str] = {
    "text": "text",
    "number": "a number",
    "image": "a picture",
    "mask": "a mask",
    "model": "a model",
    "clip": "a CLIP",
    "vae": "a VAE",
    "conditioning": "a conditioning",
    "latent": "a latent",
}


def _check_literal(
    check: _Check, node_id: str, spec: InputSpec, value: str | float
) -> None:
    def bad(detail: str) -> None:
        check.add(node_id, "invalid_value", detail, spec.name)

    field = spec.field
    if field is None:
        bad(f"{spec.label} must be connected to {_A[spec.type or 'text']}.")
    elif field.kind in ("text", "long_text", "choice", "lora"):
        if not isinstance(value, str):
            bad(f"{spec.label} must be text.")
        elif len(value) > (most := field.max_length or MAX_TEXT):
            bad(f"{spec.label} may be at most {most:,} characters.")
        elif field.choices and value not in {c.value for c in field.choices}:
            names = ", ".join(c.label for c in field.choices)
            bad(f"{spec.label} must be one of: {names}.")
    elif field.kind == "picture":
        if not isinstance(value, str) or not _PICTURE.match(value):
            bad("Upload the picture again.")
    elif isinstance(value, str | bool) or not math.isfinite(value):
        bad(f"{spec.label} must be a number.")
    elif field.integer and value != int(value):
        bad(f"{spec.label} must be a whole number.")
    elif (field.minimum is not None and value < field.minimum) or (
        field.maximum is not None and value > field.maximum
    ):
        bad(f"{spec.label} must be {_range(field)}.")


def _range(field: Field) -> str:
    def shown(number: float | None) -> str:
        return f"{number:,.0f}" if number == int(number) else f"{number:g}"

    if field.maximum is None:
        return f"at least {shown(field.minimum)}"
    if field.minimum is None:
        return f"at most {shown(field.maximum)}"
    return f"from {shown(field.minimum)} to {shown(field.maximum)}"


def links(node: Node) -> Iterator[tuple[str, Link]]:
    """A node's inputs fed by links: their names and links."""
    for name, value in node.inputs.items():
        if isinstance(value, Link):
            yield name, value


def segment(workflow: WorkflowIn, node_id: str) -> list[str]:
    """The nodes one model manager call of a node is made of.

    Args:
        workflow: A workflow without problems.
        node_id: The node: a VAE Decode, or one that takes no handle.

    Returns:
        The node and those feeding it through handles, each after those
        it takes from, in an order its links alone decide; just the node
        when it takes no handle.
    """
    done: list[str] = []

    def visit(at: str) -> None:
        if at in done:
            return
        node = workflow.nodes[at]
        inputs = inputs_of(node)
        for name, link in sorted(links(node)):
            if inputs[name].type in HANDLES:
                visit(link.from_)
        done.append(at)

    visit(node_id)
    return done


def _cycle(workflow: WorkflowIn) -> list[str]:
    """The nodes on a loop of links, if there is one."""
    marks: dict[str, int] = {}  # 1 while being visited, 2 once done.
    path: list[str] = []

    def visit(node_id: str) -> list[str]:
        marks[node_id] = 1
        path.append(node_id)
        for _, link in links(workflow.nodes[node_id]):
            if marks.get(link.from_) == 1:
                return path[path.index(link.from_) :]
            if link.from_ not in marks:
                loop = visit(link.from_)
                if loop:
                    return loop
        marks[node_id] = 2
        path.pop()
        return []

    for node_id in workflow.nodes:
        if node_id not in marks:
            loop = visit(node_id)
            if loop:
                return loop
    return []


def order(workflow: WorkflowIn, target: str | None = None) -> list[str]:
    """The nodes to run, each after those feeding it.

    Args:
        workflow: A workflow without problems.
        target: Only this node and those it needs; all when None.

    Returns:
        Node ids in an order where every link points backwards.
    """
    done: list[str] = []
    seen: set[str] = set()

    def visit(node_id: str) -> None:
        if node_id in seen:
            return
        seen.add(node_id)
        for _, link in sorted(links(workflow.nodes[node_id])):
            visit(link.from_)
        done.append(node_id)

    for node_id in [target] if target else workflow.nodes:
        visit(node_id)
    return done
