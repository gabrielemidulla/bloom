"""LoRAs: which model family a file was made for, and how much of it fits.

A LoRA is a set of small weight updates, each named after a layer of the
model it was trained on. Its own tensor names say what it was made for,
whatever a source claims; Bloom never trusts a `baseModel` alone.

Names come in several spellings: kohya's (`lora_unet_input_blocks_4_1_...`
with underscores), diffusers' and PEFT's (`transformer.transformer_blocks.
0.attn.to_q.lora_A.weight`) and each model's own. `module` reduces a name
to its layer, in one spelling: the model's own names, dots made
underscores, under the same prefix-free root. A base model's tensors go
through `base_module` into the same spelling, so a LoRA's **coverage** of a
model is the share of the layers it changes that the model has. Below
`MIN_COVERAGE` it was made for something else (`lora_incompatible`).

Only the diffusion model's layers count: text encoders are spelled
differently by every tool, and a LoRA changes the picture through the
diffusion model. Whether it also changes a text encoder is recorded
(`covers`), because Bloom's engine applies one strength to both.

The spellings here were written from the models' own files (the key names
in their headers), never from another program's tables.
"""

from collections.abc import Iterable, Mapping
import dataclasses
import re
from typing import Literal

from app import tensors

# Below this share of its layers in a model, a LoRA was made for another.
MIN_COVERAGE = 0.9

Part = Literal["model", "text_encoder"]


@dataclasses.dataclass(frozen=True)
class Family:
    """A model family, as LoRAs and checkpoints are made for it.

    Attributes:
        id: Its id in the catalog (`family`).
        name: Its name for people.
        civitai: Civitai's `baseModel` values made for it.
        hf: Hugging Face base repositories (`base_model:adapter:`).
        loras: Whether Bloom offers LoRAs for it: its engine at the pin
            applies them, and Bloom can check a file's fit.
        why_not: Why it takes none, said to people, when it does not.
        checkpoints: Whether Bloom offers single-file checkpoints of it:
            one file holding the diffusion model, its text encoders and
            its VAE, which the engine at the pin runs as it is.
        why_no_checkpoints: Why it offers none, when it does not.
        logo: The mark of its maker that `ModelMark` shows beside it, as a
            catalog model's `logo`; None for a maker without one.
    """

    id: str
    name: str
    civitai: tuple[str, ...] = ()
    hf: tuple[str, ...] = ()
    loras: bool = True
    why_not: str = ""
    checkpoints: bool = False
    why_no_checkpoints: str = (
        "Its checkpoints on Civitai mostly hold the diffusion model alone, "
        "without the text encoders and VAE it needs beside it; Bloom adds "
        "single-file SD 1.5 and SDXL checkpoints for now."
    )
    logo: str | None = None


FAMILIES: dict[str, Family] = {
    family.id: family
    for family in (
        Family(
            "sdxl",
            "SDXL",
            (
                "SDXL 1.0",
                "Pony",
                "Illustrious",
                "NoobAI",
                "SDXL Lightning",
                "SDXL Hyper",
                "SDXL 1.0 LCM",
                "SDXL Distilled",
            ),
            ("stabilityai/stable-diffusion-xl-base-1.0",),
            checkpoints=True,
            logo="stability",
        ),
        Family(
            "flux1",
            "FLUX.1",
            ("Flux.1 D", "Flux.1 S", "Flux.1 Krea"),
            (
                "black-forest-labs/FLUX.1-dev",
                "black-forest-labs/FLUX.1-schnell",
            ),
            logo="bfl",
        ),
        Family(
            "flux2-klein-4b",
            "FLUX.2 klein 4B",
            ("Flux.2 Klein 4B", "Flux.2 Klein 4B-base"),
            (
                "black-forest-labs/FLUX.2-klein-4B",
                "black-forest-labs/FLUX.2-klein-base-4B",
            ),
            logo="bfl",
        ),
        Family(
            "flux2-klein-9b",
            "FLUX.2 klein 9B",
            ("Flux.2 Klein 9B", "Flux.2 Klein 9B-base"),
            (
                "black-forest-labs/FLUX.2-klein-9B",
                "black-forest-labs/FLUX.2-klein-base-9B",
            ),
            logo="bfl",
        ),
        Family(
            "z-image",
            "Z-Image",
            ("ZImageTurbo", "ZImageBase"),
            ("Tongyi-MAI/Z-Image-Turbo", "Tongyi-MAI/Z-Image"),
            logo="alibaba",
        ),
        Family(
            "qwen-image",
            "Qwen Image",
            ("Qwen",),
            ("Qwen/Qwen-Image",),
            logo="qwen",
        ),
        Family("chroma", "Chroma", ("Chroma",), ("lodestones/Chroma1-HD",)),
        Family(
            "sd1",
            "SD 1.5",
            ("SD 1.5", "SD 1.5 LCM", "SD 1.5 Hyper", "SD 1.4"),
            (
                "stable-diffusion-v1-5/stable-diffusion-v1-5",
                "runwayml/stable-diffusion-v1-5",
            ),
            checkpoints=True,
            logo="stability",
        ),
        Family(
            "sdxs",
            "SDXS",
            loras=False,
            why_not="SDXS is a pruned SD 1.5: SD 1.5 LoRAs miss most of the "
            "layers they change.",
            why_no_checkpoints="SDXS is one model, not a family people "
            "make checkpoints of.",
        ),
        Family(
            "sd3",
            "SD 3.5",
            ("SD 3.5 Medium",),
            loras=False,
            why_not="Bloom cannot yet check that a LoRA fits SD 3.5.",
            why_no_checkpoints="Bloom cannot yet check what an SD 3.5 "
            "checkpoint holds.",
            logo="stability",
        ),
    )
}

# Where a name's weight update ends: what follows is the update's own.
_UPDATE = re.compile(
    r"[._](?:lora[._](?:down|up|mid)|lora_(?:down|up|mid|A|B|linear)|alpha"
    r"|dora_scale|hada_[wt]\d.*|lokr_[wt]\d.*|diff(?:_b)?|scale)(?:\..*)?$"
)
_TEXT = (
    "lora_te_",
    "lora_te1_",
    "lora_te2_",
    "lora_te3_",
    "te_",
    "te1.",
    "te2.",
    "text_encoder.",
    "text_encoder_2.",
    "text_encoders.",
    "cond_stage_model.",
    "conditioner.",
)
_MODEL = (
    "lora_unet_",
    "lora_transformer_",
    "model.diffusion_model.",
    "diffusion_model.",
    "transformer.",
    "unet.",
    "lora.",
    "base_model.model.",
)


def module(name: str) -> tuple[Part, str] | None:
    """The layer a LoRA tensor updates, and the part of the model it is in.

    Args:
        name: The tensor's name in the LoRA file.

    Returns:
        The part and the layer, spelt as `base_module` spells it; None for
        a name that is no weight update (metadata, a bias of its own).
    """
    match = _UPDATE.search(name)
    if match is None:
        return None
    layer = name[: match.start()]
    if layer.startswith(_TEXT):
        return "text_encoder", layer
    for prefix in _MODEL:
        if layer.startswith(prefix):
            layer = layer.removeprefix(prefix)
            break
    return "model", _canonical(layer.replace(".", "_"))


# Where a checkpoint's text encoders' tensors are.
_ENCODERS = ("cond_stage_model.", "conditioner.", "text_encoders.")


def base_module(name: str) -> str | None:
    """A base model's diffusion-model tensor, spelt as `module` spells it.

    Args:
        name: The tensor's name in the model's file.

    Returns:
        The layer, or None for a tensor of a text encoder or the VAE.
    """
    if name.startswith((*_ENCODERS, "first_stage_model.", "vae.")):
        return None
    for prefix in ("model.diffusion_model.", "diffusion_model."):
        name = name.removeprefix(prefix)
    for suffix in (".weight", ".bias", ".scale"):
        if name.endswith(suffix):
            name = name.removesuffix(suffix)
            break
    return _canonical(name.replace(".", "_"))


# diffusers' names for SD's UNet blocks and resnet layers, and the
# original ones (`input_blocks`, `in_layers`) both spellings meet in.
_RESNET = {
    "norm1": "in_layers_0",
    "conv1": "in_layers_2",
    "time_emb_proj": "emb_layers_1",
    "norm2": "out_layers_0",
    "conv2": "out_layers_3",
    "conv_shortcut": "skip_connection",
}
_UNET = re.compile(
    r"^(down_blocks|up_blocks)_(\d+)_(attentions|resnets)_(\d+)_(.*)$"
)
_MID = re.compile(r"^mid_block_(attentions|resnets)_(\d+)_(.*)$")
# FLUX in diffusers' spelling, mapped onto the original's (fused q, k, v).
_FLUX_DOUBLE = {
    "attn_to_q": "img_attn_qkv",
    "attn_to_k": "img_attn_qkv",
    "attn_to_v": "img_attn_qkv",
    "attn_add_q_proj": "txt_attn_qkv",
    "attn_add_k_proj": "txt_attn_qkv",
    "attn_add_v_proj": "txt_attn_qkv",
    "attn_to_out_0": "img_attn_proj",
    "attn_to_add_out": "txt_attn_proj",
    "ff_net_0_proj": "img_mlp_0",
    "ff_net_2": "img_mlp_2",
    "ff_context_net_0_proj": "txt_mlp_0",
    "ff_context_net_2": "txt_mlp_2",
    "norm1_linear": "img_mod_lin",
    "norm1_context_linear": "txt_mod_lin",
}
_FLUX_SINGLE = {
    "attn_to_q": "linear1",
    "attn_to_k": "linear1",
    "attn_to_v": "linear1",
    "proj_mlp": "linear1",
    "proj_out": "linear2",
    "norm_linear": "modulation_lin",
}
_BLOCK = re.compile(r"^(single_)?transformer_blocks_(\d+)_(.*)$")


def _canonical(layer: str) -> str:
    """One spelling for a layer: the original UNet's, FLUX's own."""
    if match := _UNET.match(layer):
        kind, block, inner, index, rest = match.groups()
        block_i, index_i = int(block), int(index)
        if kind == "down_blocks":
            layer = f"input_blocks_{3 * block_i + index_i + 1}"
        else:
            layer = f"output_blocks_{3 * block_i + index_i}"
        part = "1" if inner == "attentions" else "0"
        return f"{layer}_{part}_{_resnet(rest) if part == '0' else rest}"
    if match := _MID.match(layer):
        inner, index, rest = match.groups()
        if inner == "attentions":
            return f"middle_block_1_{rest}"
        return f"middle_block_{2 * int(index)}_{_resnet(rest)}"
    return layer


def _resnet(rest: str) -> str:
    for diffusers, original in _RESNET.items():
        if rest == diffusers:
            return original
    return rest


def _flux(layer: str) -> str:
    """FLUX's own name for a layer spelt the diffusers way, if it is one."""
    match = _BLOCK.match(layer)
    if match is None:
        return layer
    single, index, rest = match.groups()
    names = _FLUX_SINGLE if single else _FLUX_DOUBLE
    if rest not in names:
        return layer
    blocks = "single_blocks" if single else "double_blocks"
    return f"{blocks}_{index}_{names[rest]}"


_ATTENTION = re.compile(r"^(.*_attention)_(to_[qkv]|to_out_0)$")


def _fused(layer: str) -> str:
    """Z-Image's own name for an attention layer spelt the diffusers way."""
    match = _ATTENTION.match(layer)
    if match is None:
        return layer
    return (
        f"{match.group(1)}_{'out' if match.group(2) == 'to_out_0' else 'qkv'}"
    )


@dataclasses.dataclass(frozen=True)
class Shape:
    """What a LoRA file changes, from its header alone.

    Attributes:
        layers: The diffusion model's layers it changes.
        covers: The parts of the model it changes.
        widths: The input width of each layer's update (its `down`'s
            columns), which tells a 3,072-wide model from a 4,096-wide one.
    """

    layers: frozenset[str]
    covers: frozenset[Part]
    widths: Mapping[str, int]


def shape(header: tensors.Header) -> Shape:
    """Reads what a LoRA changes from its tensor names and shapes."""
    layers: set[str] = set()
    covers: set[Part] = set()
    widths: dict[str, int] = {}
    for name, tensor in header.tensors.items():
        found = module(name)
        if found is None:
            continue
        part, layer = found
        covers.add(part)
        if part != "model":
            continue
        layers.add(layer)
        down = re.search(r"lora[._](?:down|A)\b", name)
        if down and len(tensor.shape) > 1:
            # PyTorch's (out, in), as safetensors keeps it.
            widths[layer] = tensor.shape[1]
    return Shape(frozenset(layers), frozenset(covers), widths)


# What tells the families apart: SD 1.5's and SDXL's cross-attention widths,
# Qwen Image's block count past FLUX.1's nineteen double blocks, FLUX.2
# klein 9B's width and the two klein sizes' few blocks.
_SD1_CROSS = 768
_SDXL_CROSS = 2048
_FLUX1_DOUBLES = 19
_KLEIN9B_WIDTH = 4096
_KLEIN9B_DOUBLES = 8
_KLEIN4B_DOUBLES = 5
_KLEIN4B_SINGLES = 20


def detect(  # noqa: PLR0911 (one answer per family)
    lora: Shape, hint: str | None = None
) -> str | None:
    """The family a LoRA was made for, from its layers; None if unknown.

    The cross-attention width tells SD 1.5 (768) from SDXL (2,048); block
    counts and widths tell FLUX.1 and the two FLUX.2 klein sizes apart;
    Z-Image and Qwen Image have layers of their own. Chroma is FLUX.1
    without its modulation layers, so a LoRA that changes none of those
    fits both: then `hint`, the family a source claims, decides.

    Args:
        lora: What the LoRA changes.
        hint: The family its source names, if any.
    """
    layers = lora.layers
    joined = " ".join(sorted(layers))
    if not layers:
        return None
    if re.search(r"(^| )((input|output)_blocks|middle_block)_", joined):
        return _unet(lora, joined)
    if "joint_blocks_" in joined:
        return "sd3"
    if re.search(r"(^| )((noise|context)_refiner|layers)_\d+_", joined):
        return "z-image"
    if re.search(r"(^| )transformer_blocks_\d+_(img|txt)_(mod|mlp)", joined):
        return "qwen-image"
    blocks = _indices(layers, "transformer_blocks")
    diffusers_flux = re.search(
        r"single_transformer_blocks_|_ff_context_|_norm1_context_", joined
    )
    if blocks and not diffusers_flux:
        # Qwen Image has sixty blocks of one kind; FLUX.1 nineteen double.
        return "qwen-image" if max(blocks) >= _FLUX1_DOUBLES else None
    flux = {_flux(layer) for layer in layers}
    joined = " ".join(sorted(flux))
    if "double_blocks_" not in joined and "single_blocks_" not in joined:
        return None
    doubles = _indices(flux, "double_blocks")
    singles = _indices(flux, "single_blocks")
    modulated = re.search(r"_mod_lin|modulation_lin", joined)
    if (
        _KLEIN9B_WIDTH in lora.widths.values()
        and max(doubles, default=0) < _KLEIN9B_DOUBLES
    ):
        return "flux2-klein-9b"
    if (
        not modulated
        and max(doubles, default=0) < _KLEIN4B_DOUBLES
        and max(singles, default=0) < _KLEIN4B_SINGLES
    ):
        return "flux2-klein-4b"
    if not modulated and hint == "chroma":
        return "chroma"
    return "flux1"


def _unet(lora: Shape, joined: str) -> str | None:
    cross = {
        width
        for layer, width in lora.widths.items()
        if layer.endswith(("attn2_to_k", "attn2_to_v"))
    }
    if _SDXL_CROSS in cross:
        return "sdxl"
    if _SD1_CROSS in cross:
        return "sd1"
    # Without cross-attention updates: SDXL has ten transformer blocks
    # deep in its middle, SD 1.5 one everywhere.
    if re.search(r"transformer_blocks_[1-9]_", joined):
        return "sdxl"
    return "sd1" if "input_blocks_1_1_" in joined else None


def _indices(layers: Iterable[str], kind: str) -> set[int]:
    pattern = re.compile(rf"(?:^|_){kind}_(\d+)_")
    return {
        int(match.group(1))
        for layer in layers
        if (match := pattern.search(layer))
    }


@dataclasses.dataclass(frozen=True)
class Fit:
    """How a LoRA fits one model.

    Attributes:
        coverage: The share of the layers it changes that the model has.
        missing: Some of the layers the model lacks, for the curious.
        covered_bytes: What the model's layers it changes take in the
            model's file, with its text encoders where it changes them
            and the file holds them: what merging the update may copy.
        at_runtime: Whether `sd-server` applies it as it samples rather
            than merging it into the weights (`tensors.quantized`).
    """

    coverage: float
    missing: tuple[str, ...]
    covered_bytes: int
    at_runtime: bool = False


def fit(lora: Shape, base: Iterable[tensors.Header]) -> Fit:
    """How much of what a LoRA changes a model has.

    Args:
        lora: What the LoRA changes.
        base: The headers of the model's files (diffusion model, or a
            checkpoint holding it).

    Returns:
        Its coverage, and the bytes of the layers it changes.
    """
    sizes: dict[str, int] = {}
    # `sd-server` at the pin (`resolve_lora_mode`, automatic mode) merges a
    # LoRA into the weights unless any weight of the model is quantized:
    # then it applies it as it samples, keeping its file on the device.
    at_runtime = False
    # A LoRA that changes the text encoders may copy them as well, where
    # the model's file holds them (an SDXL checkpoint).
    encoders = 0
    for header in base:
        for name, tensor in header.tensors.items():
            at_runtime = at_runtime or tensors.quantized(tensor)
            layer = base_module(name)
            if layer is not None:
                sizes[layer] = sizes.get(layer, 0) + tensor.nbytes
            elif name.startswith(_ENCODERS):
                encoders += tensor.nbytes
    if "text_encoder" not in lora.covers:
        encoders = 0
    flux = any(layer.startswith("double_blocks_") for layer in sizes)
    fused = any(layer.endswith("_attention_qkv") for layer in sizes)
    wanted = set(lora.layers)
    if flux:
        wanted = {_flux(layer) for layer in wanted}
    if fused:
        wanted = {_fused(layer) for layer in wanted}
    if not wanted:
        return Fit(0.0, (), 0, at_runtime)
    present = wanted & sizes.keys()
    missing = tuple(sorted(wanted - present)[:5])
    return Fit(
        len(present) / len(wanted),
        missing,
        sum(sizes[layer] for layer in present) + encoders,
        at_runtime,
    )
