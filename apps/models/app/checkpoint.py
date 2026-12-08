"""Single-file checkpoints: what a file is, how it draws, what it needs.

A checkpoint added from the library is one `.safetensors` file holding a
diffusion model with its text encoders and VAE baked in: SD 1.5 and SDXL
(Pony, Illustrious and NoobAI are SDXL). Its own tensors say what it is,
whatever its source claims (`detect`): its family by the width of its
cross-attention (768 for SD 1.5, 2,048 for SDXL), and what it would need
that Bloom does not run yet, which is refused rather than run wrongly:

- an inpainting or instruct-pix2pix UNet (9 or 8 input channels), which
  draws from a picture and a mask, not from a prompt alone;
- the SDXL refiner, which only finishes another model's picture;
- v-prediction (a `v_pred` or `edm_vpred` marker, or the file's own
  `modelspec.prediction_type`), often with a zero-terminal-SNR schedule
  (`ztsnr`) the engine at the pin does not have;
- Playground v2.5's EDM schedule and latent scale (`edm_mean`,
  `edm_std`);
- a file without its text encoders or VAE (a diffusion model alone);
- SD 2.x (1,024-wide cross-attention), a family Bloom has no model of.

How it draws (`profile`) starts from ComfyUI's default workflows: SD 1.5
at 512 pixels, 20 steps, CFG 8, euler, the normal schedule; SDXL at 1,024
pixels, 25 steps, euler, the normal schedule, at CFG 7, the middle of what
Pony, Illustrious and NoobAI's makers recommend. Both take the prompt from
the layer ComfyUI does (SD 1.5 the last, SDXL the penultimate, which is
"CLIP skip 2" for Pony and Illustrious). A distilled checkpoint, as its
source's base model says (Lightning, Hyper, LCM), starts at a few steps
and low CFG, and only an LCM one offers the `lcm` sampler. Civitai's own
"SDXL Turbo" base is not offered: Turbo was distilled at 512 pixels with
no guidance, and was never drawn with here. A Turbo or DMD2 merge filed
under a plain base starts as any, and a request may lower both.

What it needs (`memory`) before it was ever drawn with is its family's
measured curated model scaled: weights are its files, overhead is that
model's times 1.25, and its least is that model's. Then it decodes in
tiles, which `--max-vram` bounds. Its first pictures at a full grant are
measured (`LEARN_PICTURES`), and the want never drops below that peak
plus 10%.
"""

import dataclasses
import fractions
import math

from app import catalog
from app import tensors

# Margins on a family's measured model for a checkpoint never measured, and
# on a checkpoint's own measured peak.
PRIOR_MARGIN = fractions.Fraction(5, 4)
LEARNED_MARGIN = fractions.Fraction(11, 10)
# The pictures at a full grant whose peak is learned.
LEARN_PICTURES = 3

_UNET = "model.diffusion_model."
_INPUT = f"{_UNET}input_blocks.0.0.weight"
_VAE = "first_stage_model.decoder."
# Each family's text encoders, as its checkpoints name them.
_ENCODERS = {
    "sd1": ("cond_stage_model.transformer.",),
    "sdxl": ("conditioner.embedders.0.", "conditioner.embedders.1."),
}
# Cross-attention widths: the text encoder's width the UNet attends to.
_WIDTHS = {768: "sd1", 1024: "sd2", 2048: "sdxl", 1280: "sdxl-refiner"}
_V_PREDICTION = ("v", "v-zsnr", "v_prediction", "v-prediction")


@dataclasses.dataclass(frozen=True)
class Detected:
    """What a checkpoint's tensors say it is.

    Attributes:
        family: Its family, as far as its tensors tell (`sd1`, `sdxl`,
            `sd2`), or None.
        code: Why Bloom cannot add it, as a stable code; None if it can.
        detail: That, in words.
    """

    family: str | None
    code: str | None = None
    detail: str = ""


def detect(header: tensors.Header) -> Detected:  # noqa: PLR0911 (one per kind)
    """What a checkpoint is, from its header alone.

    Args:
        header: The file's tensor table.

    Returns:
        Its family, and why Bloom cannot add it if it cannot.
    """
    names = header.tensors
    found = next(
        (
            tensor
            for name, tensor in names.items()
            if name.startswith(_UNET)
            and name.endswith("attn2.to_k.weight")
            and len(tensor.shape) == 2  # noqa: PLR2004 (a matrix)
        ),
        None,
    )
    if found is None or _INPUT not in names:
        if any(
            name.startswith(("input_blocks.", "down_blocks.")) for name in names
        ):
            return _unsupported(
                None,
                "It holds a diffusion model alone, without its text "
                "encoders and VAE.",
            )
        return Detected(
            None,
            "checkpoint_unrecognized",
            "Bloom cannot tell from its layers that it is an SD 1.5 or "
            "SDXL checkpoint.",
        )
    family = _WIDTHS.get(found.shape[1])
    if family is None:
        return Detected(
            None,
            "checkpoint_unrecognized",
            "Bloom cannot tell from its layers which model it is.",
        )
    if family == "sd2":
        return Detected(
            "sd2",
            "family_unsupported",
            "Its layers are SD 2's, and Bloom has no SD 2 model.",
        )
    if family == "sdxl-refiner":
        return _unsupported(
            "sdxl",
            "It is an SDXL refiner, which only finishes another model's "
            "picture.",
        )
    channels = names[_INPUT].shape[1] if len(names[_INPUT].shape) > 1 else 0
    if channels == 9:  # noqa: PLR2004 (latent, mask and masked picture)
        return _unsupported(
            family,
            "It is an inpainting checkpoint, which repaints a picture "
            "under a mask rather than draw from a prompt.",
        )
    if channels != 4:  # noqa: PLR2004 (a latent's channels)
        return _unsupported(
            family,
            "It is an editing checkpoint (instruct-pix2pix), which "
            "changes a picture rather than draw from a prompt.",
        )
    prediction = header.metadata.get("modelspec.prediction_type", "")
    if (
        "v_pred" in names
        or "ztsnr" in names
        or any(name.startswith("edm_vpred.") for name in names)
        or prediction.lower() in _V_PREDICTION
    ):
        return _unsupported(
            family,
            "It predicts velocity (v-prediction), which Bloom's engine "
            "does not run correctly yet.",
        )
    if "edm_mean" in names or "edm_std" in names:
        return _unsupported(
            family,
            "It draws on the EDM schedule with its own latent scale "
            "(Playground v2.5), which Bloom's engine does not run yet.",
        )
    if not all(
        any(name.startswith(prefix) for name in names)
        for prefix in (*_ENCODERS[family], _VAE)
    ):
        return _unsupported(
            family,
            "It holds the diffusion model without its text encoders or VAE.",
        )
    return Detected(family)


def _unsupported(family: str | None, why: str) -> Detected:
    return Detected(
        family,
        "checkpoint_unsupported",
        f"{why} Bloom adds checkpoints that draw from a prompt, with their "
        "text encoders and VAE in one file.",
    )


# How each family draws, as `profile` describes. Samplers and schedulers
# are those that drew well on SD 1.5 and SDXL base at the pin.
_SD1 = catalog.ImageDefaults(
    size=512,
    steps=20,
    max_steps=50,
    cfg_scale=8,
    max_cfg_scale=15,
    negative_prompt=True,
    samplers=[
        "euler",
        "euler_a",
        "heun",
        "dpm2",
        "dpm++2s_a",
        "dpm++2m",
        "dpm++2mv2",
        "ipndm",
        "ipndm_v",
        "ddim_trailing",
        "tcd",
        "lms",
        "dpm++2m_sde",
        "er_sde",
        "res_multistep",
    ],
    sampler="euler",
    schedulers=[
        "discrete",
        "karras",
        "exponential",
        "ays",
        "gits",
        "sgm_uniform",
        "simple",
        "smoothstep",
        "kl_optimal",
        "beta",
    ],
    scheduler="discrete",
    init_image=True,
    strength=0.75,
    mask=True,
    clip_skip=12,
)
PROFILES = {
    "sd1": _SD1,
    "sdxl": _SD1.model_copy(update={"size": 1024, "steps": 25, "cfg_scale": 7}),
}
# Source base models that are distilled to a few steps, and how they start.
_DISTILLED = {
    "SD 1.5 LCM": "lcm",
    "SDXL 1.0 LCM": "lcm",
    "SD 1.5 Hyper": "euler",
    "SDXL Hyper": "euler",
    "SDXL Lightning": "euler",
    "SDXL Distilled": "euler",
}


def profile(family: str, base_model: str | None) -> catalog.ImageDefaults:
    """How a checkpoint of a family draws when a request does not say.

    Args:
        family: `sd1` or `sdxl`, as its tensors say.
        base_model: The base model its source names: a distilled one
            starts at 8 steps, CFG 2, on the `sgm_uniform` schedule.

    Returns:
        Its settings: ComfyUI's for the family, or a distilled start.
    """
    image = PROFILES[family]
    sampler = _DISTILLED.get(base_model or "")
    if sampler is None:
        return image
    # `lcm` needs a model distilled for it, so only such a one offers it.
    samplers = list(image.samplers or [])
    if sampler not in samplers:
        samplers.append(sampler)
    return image.model_copy(
        update={
            "steps": 8,
            "max_steps": 16,
            "cfg_scale": 2,
            "max_cfg_scale": 4,
            "samplers": samplers,
            "sampler": sampler,
            "scheduler": "sgm_uniform",
        }
    )


def memory(
    prior: catalog.Memory, files_bytes: int, learned_mb: int | None
) -> catalog.Memory:
    """What a checkpoint needs, from its family's measured model.

    Args:
        prior: The memory of the family's curated model, measured.
        files_bytes: The checkpoint's files: itself, and the shared VAE it
            draws with, if any.
        learned_mb: The most it held on a GPU over its first pictures at a
            full grant, if measured.

    Returns:
        Its memory: always decoding in tiles, never below what it was
        seen to hold plus 10%.
    """
    weights = math.ceil(files_bytes / 2**20)
    overhead = math.ceil(prior.overhead_mb * PRIOR_MARGIN)
    if learned_mb is not None:
        overhead = max(
            overhead, math.ceil(learned_mb * LEARNED_MARGIN) - weights
        )
    # More weights than the model measured wait in RAM at the least, and
    # pass through it as they load.
    more = max(0, weights - prior.weights_mb)
    ram = _of64(prior.ram_mb * PRIOR_MARGIN) + more if prior.ram_mb else None
    least_ram = None
    if prior.min_ram_mb is not None and ram is not None:
        own = prior.min_ram_mb - prior.weights_mb
        least_ram = max(
            ram, prior.weights_mb + _of64(own * PRIOR_MARGIN) + more
        )
    return catalog.Memory(
        weights_mb=weights,
        overhead_mb=overhead,
        # Never past the whole want: a far smaller file needs less.
        min_mb=min(prior.min_mb, weights + overhead) if prior.min_mb else None,
        ram_mb=ram,
        min_ram_mb=least_ram,
    )


def _of64(mb: fractions.Fraction | int) -> int:
    return math.ceil(mb / 64) * 64
