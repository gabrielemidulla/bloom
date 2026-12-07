"""Tests of the classic nodes that change a pass: hires, masks, shifts.

Each graph a request can say is folded into the exact request it says;
each it cannot is refused naming the node to change.
"""

import base64
import io
import math
import random
from typing import Any

from fastapi import testclient
from PIL import Image
import pytest

from app import catalog
from app import graph
from app import problems
from app import schemas
from tests import conftest
from tests import test_graph

_link = test_graph._link
_chain = test_graph._chain
_picture = test_graph._picture
_IMAGE = test_graph._IMAGE
_ROLE = "image.default"


def _compile(
    body: dict[str, Any], image: catalog.ImageDefaults = _IMAGE
) -> schemas.ImagesIn:
    return graph.fold(
        graph.lower(graph.ImageGraphIn.model_validate(body)),
        image,
        name="Painter",
        role=_ROLE,
    )


def _refusal(
    body: dict[str, Any], image: catalog.ImageDefaults = _IMAGE
) -> problems.Problem:
    with pytest.raises(problems.ProblemError) as caught:
        _compile(body, image)
    return caught.value.problem


def _request(**fields: Any) -> schemas.ImagesIn:  # noqa: ANN401
    return schemas.ImagesIn(model=_ROLE, prompt="a fox", **fields)


def _node(kind: str, **inputs: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"type": f"sd.{kind}", "inputs": inputs}


def _sampler(latent: str, **settings: Any) -> dict[str, Any]:  # noqa: ANN401
    return _node(
        "sampler",
        model=_link("checkpoint", "model"),
        positive=_link("positive", "conditioning"),
        negative=_link("negative", "conditioning"),
        latent_image=_link(latent, "latent"),
        **settings,
    )


def _hires(
    upscale: dict[str, Any] | None = None,
    first: dict[str, Any] | None = None,
    second: dict[str, Any] | None = None,
    **chain: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Text to image, then a second KSampler over the first's latent.

    `upscale` is a node between them, as `up`; `first` and `second` are
    each KSampler's settings.
    """
    body = _chain(
        {"prompt": "a fox", "width": 512, "height": 512, "seed": 7, **chain}
    )
    nodes = body["nodes"]
    nodes["sampler"]["inputs"].update(first or {})
    source = "sampler"
    if upscale is not None:
        nodes["up"] = upscale
        upscale["inputs"]["samples"] = _link("sampler", "latent")
        source = "up"
    nodes["second"] = _sampler(source, **({"denoise": 0.5} | (second or {})))
    nodes["decode"]["inputs"]["samples"] = _link("second", "latent")
    return body


def _hires_request(**hires: Any) -> schemas.ImagesIn:  # noqa: ANN401
    return _request(
        size="512x512",
        seed=7,
        hires={"steps": 4, "denoise": 0.5, **hires},
    )


@pytest.mark.parametrize(
    ("upscale", "hires"),
    [
        (None, {"size": "512x512", "upscaler": "latent_nearest_exact"}),
        (
            _node("latent_upscale_by", upscale_method="bilinear"),
            {"size": "768x768", "upscaler": "latent"},
        ),
        (
            _node("latent_upscale_by", upscale_method="bicubic", scale_by=1.33),
            # 64 × 1.33 latent pixels is 85.12, rounded.
            {"size": "680x680", "upscaler": "latent_bicubic"},
        ),
        (
            _node("latent_upscale_by", scale_by=1.3203125),
            # 84.5: ComfyUI rounds half to even.
            {"size": "672x672", "upscaler": "latent_nearest_exact"},
        ),
        (
            _node("latent_upscale", width=1024, height=768),
            {"size": "1024x768", "upscaler": "latent_nearest_exact"},
        ),
        (
            _node("latent_upscale", width=1020, height=772),
            # Each side in whole latent pixels, eighths of the picture.
            {"size": "1016x768", "upscaler": "latent_nearest_exact"},
        ),
        (
            _node("latent_upscale", width=0, height=1024),
            {"size": "1024x1024", "upscaler": "latent_nearest_exact"},
        ),
        (
            _node("latent_upscale", width=40, height=0),
            # At least 64 pixels a side.
            {"size": "64x64", "upscaler": "latent_nearest_exact"},
        ),
        (
            _node("latent_upscale", width=0, height=0),
            {"size": "512x512", "upscaler": "latent_nearest_exact"},
        ),
        (
            _node("latent_upscale", width=1024, height=1024, crop="center"),
            # The proportion kept, the crop cuts nothing.
            {"size": "1024x1024", "upscaler": "latent_nearest_exact"},
        ),
    ],
)
def test_a_second_kssampler_is_a_second_pass(
    upscale: dict[str, Any] | None, hires: dict[str, Any]
) -> None:
    assert _compile(_hires(upscale)) == _hires_request(**hires)


def test_a_second_pass_takes_its_own_steps_and_denoise() -> None:
    body = _hires(
        _node("latent_upscale_by"),
        first={"steps": 6, "cfg": 3},
        second={"steps": 8, "denoise": 0.25, "cfg": 3},
        negative_prompt="blur",
    )

    assert _compile(body) == _request(
        size="512x512",
        seed=7,
        steps=6,
        cfg_scale=3,
        negative_prompt="blur",
        hires={
            "size": "768x768",
            "steps": 8,
            "denoise": 0.25,
            "upscaler": "latent_nearest_exact",
        },
    )


def test_a_second_pass_takes_the_seed_either_sampler_has() -> None:
    body = _hires(first={"seed": None}, second={"seed": 9})

    assert _compile(body).seed == 9


def test_a_second_pass_over_a_picture_keeps_its_schedule() -> None:
    body = _hires(_node("latent_upscale_by", scale_by=2))
    body["nodes"]["start"] = _node(
        "vae_encode", pixels=_picture(256, 192), vae=_link("checkpoint", "vae")
    )
    body["nodes"]["sampler"]["inputs"].update(steps=4, denoise=0.5)

    assert _compile(body) == _request(
        size="256x192",
        seed=7,
        steps=8,
        strength=3.25 / 8,
        init_image=_picture(256, 192),
        hires={
            "size": "512x384",
            "steps": 4,
            "denoise": 0.5,
            "upscaler": "latent_nearest_exact",
        },
    )


def _three_passes() -> dict[str, Any]:
    body = _hires()
    body["nodes"]["third"] = _sampler("second")
    body["nodes"]["decode"]["inputs"]["samples"] = _link("third", "latent")
    return body


def _upscaled_start(start: dict[str, Any]) -> dict[str, Any]:
    body = _chain({"prompt": "a fox"})
    body["nodes"]["first"] = start
    body["nodes"]["up"] = _node(
        "latent_upscale_by", samples=_link("first", "latent")
    )
    body["nodes"]["sampler"]["inputs"]["latent_image"] = _link("up", "latent")
    return body


def _upscaled_last() -> dict[str, Any]:
    body = _chain({"prompt": "a fox"})
    body["nodes"]["up"] = _node(
        "latent_upscale_by", samples=_link("sampler", "latent")
    )
    body["nodes"]["decode"]["inputs"]["samples"] = _link("up", "latent")
    return body


def _masked_then_upscaled() -> dict[str, Any]:
    body = _hires(_node("latent_upscale_by"))
    body["nodes"]["mask"] = _node(
        "set_latent_noise_mask",
        samples=_link("sampler", "latent"),
        mask=_picture(8, 8),
    )
    body["nodes"]["up"]["inputs"]["samples"] = _link("mask", "latent")
    return body


def _upscaled_twice() -> dict[str, Any]:
    body = _hires(_node("latent_upscale_by"))
    body["nodes"]["again"] = _node(
        "latent_upscale_by", samples=_link("up", "latent")
    )
    body["nodes"]["second"]["inputs"]["latent_image"] = _link("again", "latent")
    return body


def _masked_second() -> dict[str, Any]:
    body = _hires()
    body["nodes"]["mask"] = _node(
        "set_latent_noise_mask",
        samples=_link("sampler", "latent"),
        mask=_picture(8, 8),
    )
    body["nodes"]["second"]["inputs"]["latent_image"] = _link("mask", "latent")
    return body


@pytest.mark.parametrize(
    ("body", "node", "says"),
    [
        (_three_passes(), "third", "samples a third time"),
        (
            _hires(second={"cfg": 5}),
            "second",
            "with another CFG scale, and Bloom’s engine samples the second "
            "pass as the first. Give both the same cfg.",
        ),
        (_hires(second={"sampler_name": "euler_a"}), "second", "sampler"),
        (_hires(second={"scheduler": "karras"}), "second", "scheduler"),
        (_hires(second={"seed": 8}), "second", "seed 8"),
        (
            _hires(
                _node("latent_upscale_by", upscale_method="area"),
            ),
            "up",
            "enlarges by area, which Bloom’s engine does not do. Choose "
            "nearest-exact, bilinear or bicubic.",
        ),
        (
            _hires(_node("latent_upscale_by", upscale_method="bislerp")),
            "up",
            "bislerp",
        ),
        (
            _hires(
                _node("latent_upscale", width=1024, height=512, crop="center")
            ),
            "up",
            "Set crop to disabled",
        ),
        (
            _hires(_node("latent_upscale_by", scale_by=8.0), width=1024),
            "up",
            "8192 × 4096 pixels",
        ),
        (
            _upscaled_start(_node("empty_latent", width=512, height=512)),
            "up",
            "Set the Empty Latent Image’s size instead.",
        ),
        (
            _upscaled_start(
                _node(
                    "vae_encode",
                    pixels=_picture(64, 64),
                    vae=_link("checkpoint", "vae"),
                )
            ),
            "up",
            "Scale the picture before it is encoded instead.",
        ),
        (_upscaled_last(), "decode", "decodes a latent no KSampler made"),
        (_masked_second(), "mask", "Set the mask before the first KSampler."),
        (
            _masked_then_upscaled(),
            "mask",
            "masks what a KSampler made for KSampler “second” to sample "
            "again, and Bloom’s engine keeps the first pass’s mask in the "
            "second. Set the mask before the first KSampler.",
        ),
        (
            _upscaled_twice(),
            "again",
            "Upscale Latent By “again” enlarges again what Upscale Latent By "
            "“up” enlarged, and Bloom’s engine enlarges once between two "
            "KSamplers. Use one Upscale Latent.",
        ),
    ],
)
def test_a_second_pass_the_engine_cannot_run_names_the_node(
    body: dict[str, Any], node: str, says: str
) -> None:
    problem = _refusal(body)

    assert (problem.code, problem.node) == ("not_expressible", node)
    assert says in problem.detail


def test_a_second_pass_with_another_prompt_names_the_second_sampler() -> None:
    body = _hires()
    body["nodes"]["other"] = _node(
        "encode_prompt", clip=_link("checkpoint", "clip"), text="a cat"
    )
    body["nodes"]["second"]["inputs"]["positive"] = _link(
        "other", "conditioning"
    )

    problem = _refusal(body)

    assert problem.node == "second"
    assert "with other prompts" in problem.detail


def test_a_second_pass_with_the_same_prompt_twice_over_is_one() -> None:
    body = _hires()
    body["nodes"]["again"] = _node(
        "encode_prompt", clip=_link("checkpoint", "clip"), text="a fox"
    )
    body["nodes"]["second"]["inputs"]["positive"] = _link(
        "again", "conditioning"
    )

    assert _compile(body) == _hires_request(
        size="512x512", upscaler="latent_nearest_exact"
    )


# Masks.


def _png(picture: Image.Image) -> str:
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode()


def _read(sent: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(sent)))


def _mask(size: tuple[int, int], box: tuple[int, int, int, int]) -> str:
    picture = Image.new("L", size)
    picture.paste(255, box)
    return _png(picture)


def _inpaint(**inputs: Any) -> dict[str, Any]:  # noqa: ANN401
    body = _chain({"prompt": "a fox", "seed": 1})
    body["nodes"]["start"] = _node(
        "vae_encode_inpaint", vae=_link("checkpoint", "vae"), **inputs
    )
    return body


def _noise_mask(mask: str, **chain: Any) -> dict[str, Any]:  # noqa: ANN401
    body = _chain({"prompt": "a fox", "seed": 1, **chain})
    body["nodes"]["mask"] = _node(
        "set_latent_noise_mask", samples=_link("start", "latent"), mask=mask
    )
    body["nodes"]["sampler"]["inputs"]["latent_image"] = _link("mask", "latent")
    return body


def test_set_latent_noise_mask_repaints_under_its_mask() -> None:
    mask = _mask((64, 48), (8, 8, 24, 40))
    body = _noise_mask(mask, pixels=_picture(64, 48))

    request = _compile(body)

    assert request.model_copy(update={"mask_image": None}) == _request(
        size="64x48",
        seed=1,
        steps=4,
        strength=1.0,
        init_image=_picture(64, 48),
    )
    assert request.mask_image is not None
    assert _read(request.mask_image).tobytes() == _read(mask).tobytes()


def test_a_mask_is_stretched_to_its_picture_as_comfyui_does() -> None:
    body = _noise_mask(_mask((16, 16), (0, 0, 8, 16)), pixels=_picture(64, 32))

    request = _compile(body)

    assert request.mask_image is not None
    stretched = _read(request.mask_image)
    assert stretched.size == (64, 32)
    assert stretched.getpixel((0, 31)) == 255
    assert stretched.getpixel((63, 0)) == 0


def _grown(mask: list[list[int]], by: int) -> list[list[int]]:
    """ComfyUI's grown mask, as its convolution behaves.

    Each pixel is the most of the `by` × `by` square from `ceil((by - 1)
    / 2)` pixels before it.
    """
    if by == 0:
        return mask
    before = math.ceil((by - 1) / 2)
    height, width = len(mask), len(mask[0])
    return [
        [
            max(
                mask[i][j]
                for i in range(y - before, y - before + by)
                for j in range(x - before, x - before + by)
                if 0 <= i < height and 0 <= j < width
            )
            for x in range(width)
        ]
        for y in range(height)
    ]


@pytest.mark.parametrize("by", range(10))
def test_vae_encode_for_inpainting_greys_and_grows_its_mask(by: int) -> None:
    chance = random.Random(by)
    rows = [
        [255 * (chance.random() < 0.05) for _ in range(48)] for _ in range(32)
    ]
    mask = Image.new("L", (48, 32))
    mask.putdata([value for row in rows for value in row])
    picture = Image.effect_noise((48, 32), 60).convert("RGB")
    body = _inpaint(pixels=_png(picture), mask=_png(mask), grow_mask_by=by)

    request = _compile(body)

    assert request.mask_image is not None and request.init_image is not None
    sent = list(_read(request.mask_image).get_flattened_data())
    assert sent == [value for row in _grown(rows, by) for value in row]
    greyed = _read(request.init_image)
    for index, value in enumerate(mask.get_flattened_data()):
        where = (index % 48, index // 48)
        expected = (128,) * 3 if value else picture.getpixel(where)
        assert greyed.getpixel(where) == expected


def test_a_noise_mask_over_inpainting_replaces_its_mask_not_its_grey() -> None:
    inner = _mask((64, 64), (0, 0, 32, 64))
    outer = _mask((64, 64), (40, 0, 64, 64))
    body = _inpaint(pixels=_picture(64, 64), mask=inner, grow_mask_by=0)
    body["nodes"]["mask"] = _node(
        "set_latent_noise_mask", samples=_link("start", "latent"), mask=outer
    )
    body["nodes"]["sampler"]["inputs"]["latent_image"] = _link("mask", "latent")

    request = _compile(body)

    assert request.mask_image is not None and request.init_image is not None
    assert _read(request.mask_image).tobytes() == _read(outer).tobytes()
    assert _read(request.init_image).getpixel((0, 0)) == (128, 128, 128)
    assert _read(request.init_image).getpixel((63, 0)) != (128, 128, 128)


def test_a_mask_carries_into_a_second_pass() -> None:
    body = _hires(_node("latent_upscale_by"))
    body["nodes"]["start"] = _node(
        "vae_encode", pixels=_picture(64, 64), vae=_link("checkpoint", "vae")
    )
    mask = _mask((64, 64), (0, 0, 32, 32))
    body["nodes"]["mask"] = _node(
        "set_latent_noise_mask", samples=_link("start", "latent"), mask=mask
    )
    body["nodes"]["sampler"]["inputs"]["latent_image"] = _link("mask", "latent")

    request = _compile(body)

    assert request.hires is not None and request.hires.size == "96x96"
    assert request.mask_image is not None


def test_a_mask_is_made_at_the_size_a_scaled_first_pass_is_drawn() -> None:
    body = _hires(_node("latent_upscale_by"))
    body["nodes"]["start"] = _node(
        "vae_encode", pixels=_picture(512, 512), vae=_link("checkpoint", "vae")
    )
    body["nodes"]["mask"] = _node(
        "set_latent_noise_mask",
        samples=_link("start", "latent"),
        mask=_mask((512, 512), (0, 0, 256, 256)),
    )
    body["nodes"]["sampler"]["inputs"]["latent_image"] = _link("mask", "latent")

    request = _compile(body)

    # 768 × 768 is over the native 512²: both passes are drawn two thirds
    # as large, the first at 336 × 336, so the mask is not resampled.
    assert request.hires is not None and request.hires.size == "768x768"
    assert request.mask_image is not None
    assert _read(request.mask_image).size == (336, 336)


@pytest.mark.parametrize(
    ("body", "code", "node", "says"),
    [
        (
            _noise_mask(_picture(8, 8)),
            "not_expressible",
            "mask",
            "masks an Empty Latent Image, and Bloom’s engine repaints only "
            "over a picture. Start from a VAE Encode.",
        ),
        (
            _noise_mask("bm90IGEgcGljdHVyZQ==", pixels=_picture(64, 64)),
            "invalid_image",
            "mask",
            "not a base64 PNG",
        ),
        (
            _inpaint(pixels=_picture(64, 64), mask="bm90IGEgcGljdHVyZQ=="),
            "invalid_image",
            "start",
            "not a base64 PNG",
        ),
    ],
)
def test_a_mask_one_request_cannot_say_names_its_node(
    body: dict[str, Any], code: str, node: str, says: str
) -> None:
    problem = _refusal(body)

    assert (problem.code, problem.node) == (code, node)
    assert says in problem.detail


# CLIP Set Last Layer and Flux Guidance.


def _between(
    body: dict[str, Any],
    node: str,
    name: str,
    kind: str,
    **inputs: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """`body` with a `kind` node, `<kind>_<node>`, before input `name`."""
    link = body["nodes"][node]["inputs"][name]
    socket = "conditioning" if name == "positive" else name
    added = f"{kind}_{node}"
    body["nodes"][added] = _node(kind, **{socket: link}, **inputs)
    body["nodes"][node]["inputs"][name] = _link(added, socket)
    return body


_CLIP_SKIP = _IMAGE.model_copy(update={"clip_skip": 12})


def _layered(*layers: int, cfg: float = 3) -> dict[str, Any]:
    body = _chain(
        {"prompt": "a fox", "negative_prompt": "blur", "cfg_scale": cfg}
    )
    for prompt, layer in zip(("positive", "negative"), layers, strict=False):
        _between(
            body,
            prompt,
            "clip",
            "clip_set_last_layer",
            stop_at_clip_layer=layer,
        )
    return body


def test_clip_set_last_layer_is_clip_skip() -> None:
    request = _compile(_layered(-2, -2), _CLIP_SKIP)

    assert request == _request(clip_skip=2, negative_prompt="blur", cfg_scale=3)


def test_the_last_clip_set_last_layer_is_the_one_taken() -> None:
    body = _chain(
        {"prompt": "a fox", "negative_prompt": "blur", "cfg_scale": 3}
    )
    body["nodes"]["inner"] = _node(
        "clip_set_last_layer", clip=_link("checkpoint", "clip")
    )
    body["nodes"]["outer"] = _node(
        "clip_set_last_layer",
        clip=_link("inner", "clip"),
        stop_at_clip_layer=-2,
    )
    for prompt in ("positive", "negative"):
        body["nodes"][prompt]["inputs"]["clip"] = _link("outer", "clip")

    assert _compile(body, _CLIP_SKIP).clip_skip == 2


def test_prompts_at_two_clip_layers_are_refused_naming_the_negatives() -> None:
    problem = _refusal(_layered(-2, -1), _CLIP_SKIP)

    assert (problem.code, problem.node) == (
        "not_expressible",
        "clip_set_last_layer_negative",
    )
    assert (
        "from layer -2 of the text encoder and its negative from layer -1"
        in (problem.detail)
    )


def test_a_negative_never_sampled_may_take_any_layer() -> None:
    assert _compile(_layered(-2, cfg=1), _CLIP_SKIP).clip_skip == 2


def test_a_layer_deeper_than_the_text_encoder_is_refused_on_its_node() -> None:
    problem = _refusal(_layered(-13, -13), _CLIP_SKIP)

    assert (problem.code, problem.node) == (
        "parameter_out_of_range",
        "clip_set_last_layer_positive",
    )
    assert problem.detail == (
        "CLIP Set Last Layer “clip_set_last_layer_positive” takes layer -13, "
        "and Painter’s text encoder has 12 layers. Choose −1 to −12."
    )


_GUIDED = _IMAGE.model_copy(update={"guidance": 3.5, "max_guidance": 10})


def test_flux_guidance_is_the_guidance_of_a_distilled_model() -> None:
    body = _between(
        _chain({"prompt": "a fox"}),
        "sampler",
        "positive",
        "flux_guidance",
        guidance=2.5,
    )

    assert _compile(body, _GUIDED) == _request(guidance=2.5)


def test_flux_guidance_on_one_prompt_of_two_sampled_is_refused() -> None:
    body = _chain(
        {"prompt": "a fox", "negative_prompt": "blur", "cfg_scale": 3}
    )
    _between(body, "sampler", "positive", "flux_guidance", guidance=2.5)

    problem = _refusal(body, _GUIDED)

    assert (problem.code, problem.node) == (
        "not_expressible",
        "flux_guidance_sampler",
    )
    assert "different Flux Guidance" in problem.detail


# Model Sampling.


def _sampling(kind: str, **inputs: Any) -> dict[str, Any]:  # noqa: ANN401
    return _between(
        _chain({"prompt": "a fox"}),
        "sampler",
        "model",
        f"model_sampling_{kind}",
        **inputs,
    )


def _model(sampling: str | None) -> catalog.ImageDefaults:
    return _IMAGE.model_copy(update={"model_sampling": sampling})


@pytest.mark.parametrize(
    ("kind", "inputs", "model", "shift"),
    [
        ("sd3", {}, "sd3", 3.0),
        ("sd3", {"shift": 6}, "sd3", 6.0),
        ("auraflow", {}, "auraflow", 1.73),
        ("auraflow", {"shift": 3.1}, "auraflow", 3.1),
        # The flux shift of 1024 × 1024 is 1.15, a flow's e^1.15.
        ("flux", {}, "auraflow", math.exp(1.15)),
        (
            "flux",
            {"width": 512, "height": 512},
            "auraflow",
            math.exp(0.5 + 0.65 * (1024 - 256) / 3840),
        ),
        # The engine's own FLUX schedule, for the size drawn.
        ("flux", {"width": 512, "height": 512}, "flux", None),
    ],
)
def test_model_sampling_shifts_the_schedule_as_the_model_does(
    kind: str, inputs: dict[str, Any], model: str, shift: float | None
) -> None:
    request = _compile(_sampling(kind, **inputs), _model(model))

    assert request.flow_shift == pytest.approx(shift)
    assert request.model_copy(update={"flow_shift": None}) == _request()


@pytest.mark.parametrize(
    ("kind", "inputs", "model", "says"),
    [
        (
            "sd3",
            {},
            None,
            "Model Sampling SD3 “model_sampling_sd3_sampler” shifts the "
            "schedule its way, and Bloom’s engine runs Painter’s schedule as "
            "it is, unshifted. Remove the node.",
        ),
        ("flux", {}, None, "runs Painter’s schedule as it is"),
        ("sd3", {}, "auraflow", "Use that node instead"),
        ("auraflow", {}, "sd3", "shifted as Model Sampling SD3 shifts it"),
        ("sd3", {}, "flux", "sets Painter’s schedule itself, by the size"),
        ("auraflow", {}, "flux", "itself, by the size drawn"),
        (
            "flux",
            {},
            "flux",
            "from 0.5 to 1.15 for 1024 × 1024, and Bloom’s engine shifts it "
            "from 0.5 to 1.15 for the size drawn, 512 × 512.",
        ),
        (
            "flux",
            {"width": 512, "height": 512, "max_shift": 2},
            "flux",
            "drawn",
        ),
    ],
)
def test_model_sampling_the_engine_cannot_shift_names_node_and_model(
    kind: str, inputs: dict[str, Any], model: str | None, says: str
) -> None:
    problem = _refusal(_sampling(kind, **inputs), _model(model))

    assert (problem.code, problem.node) == (
        "not_expressible",
        f"model_sampling_{kind}_sampler",
    )
    assert says in problem.detail


def test_model_sampling_flux_with_a_second_pass_is_refused() -> None:
    body = _between(_hires(), "sampler", "model", "model_sampling_flux")
    body["nodes"]["second"]["inputs"]["model"] = _link(
        "model_sampling_flux_sampler", "model"
    )

    problem = _refusal(body, _model("flux"))

    assert problem.node == "model_sampling_flux_sampler"
    assert "shifts each pass by the size it draws" in problem.detail


def test_a_second_pass_with_another_shift_names_the_second_sampler() -> None:
    body = _between(_hires(), "sampler", "model", "model_sampling_sd3")

    problem = _refusal(body, _model("sd3"))

    assert problem.node == "second"
    assert "with another model" in problem.detail


# The endpoint: a node the model cannot take is refused on the node.


def _bind(client: testclient.TestClient) -> None:
    assert conftest.download(client, "painter-q4")["status"] == "completed"
    client.put("/roles/image.default", json={"variant": "painter-q4"})


def test_a_graph_with_every_new_node_is_drawn_as_its_request(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client)
    body = _hires(
        _node("latent_upscale_by", scale_by=1.5), width=256, height=256
    )
    body["nodes"]["start"] = _node(
        "vae_encode", pixels=_picture(256, 256), vae=_link("checkpoint", "vae")
    )
    for prompt in ("positive", "negative"):
        _between(
            body, prompt, "clip", "clip_set_last_layer", stop_at_clip_layer=-2
        )
    _between(body, "sampler", "model", "model_sampling_sd3", shift=4)
    body["nodes"]["second"]["inputs"]["model"] = _link(
        "model_sampling_sd3_sampler", "model"
    )

    drawn = client.post("/v1/images/graph", json=body)

    assert drawn.status_code == 200, drawn.text
    sent = engine.generations[0]
    assert (sent["width"], sent["height"]) == (256, 256)
    assert sent["inputs"].clip_skip == 2
    assert sent["inputs"].flow_shift == 4
    assert sent["inputs"].hires is not None
    assert (sent["inputs"].hires.width, sent["inputs"].hires.height) == (
        384,
        384,
    )
    assert drawn.json()["size"] == "384x384"


@pytest.mark.parametrize(
    ("name", "kind", "node"),
    [
        ("positive", "flux_guidance", "flux_guidance_sampler"),
        ("model", "model_sampling_auraflow", "model_sampling_auraflow_sampler"),
    ],
)
def test_a_node_the_model_cannot_take_is_refused_on_it(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    name: str,
    kind: str,
    node: str,
) -> None:
    _bind(client)
    body = _between(_chain({"prompt": "a fox"}), "sampler", name, kind)

    response = client.post("/v1/images/graph", json=body)

    assert response.status_code == 400
    assert response.json()["node"] == node
    assert engine.generations == []


def test_a_second_pass_the_model_cannot_take_is_refused_on_its_sampler(
    client: testclient.TestClient,
) -> None:
    _bind(client)
    body = _hires(second={"steps": 9})

    response = client.post("/v1/images/graph", json=body)

    assert response.status_code == 400
    assert (response.json()["code"], response.json()["node"]) == (
        "parameter_out_of_range",
        "second",
    )


# Load LoRA beside the nodes that wrap a MODEL or a CLIP.

_COVERS = {"detail": ("model", "text_encoder")}
_WRAPPED = _IMAGE.model_copy(update={"model_sampling": "sd3", "clip_skip": 12})


def _lora_and_wrappers(
    body: dict[str, Any], *, model_first: bool, clip_first: bool
) -> dict[str, Any]:
    """`body` with a Load LoRA, a Model Sampling and a CLIP Set Last Layer.

    The LoRA comes before Model Sampling when `model_first`, and before
    CLIP Set Last Layer when `clip_first`; after it otherwise.
    """
    nodes = body["nodes"]
    lora = _node(
        "load_lora", lora_name="detail", strength_model=0.5, strength_clip=0.5
    )
    sampling = _node("model_sampling_sd3", shift=6)
    layer = _node("clip_set_last_layer", stop_at_clip_layer=-2)
    model, clip = _link("checkpoint", "model"), _link("checkpoint", "clip")
    if model_first:
        lora["inputs"]["model"] = model
        sampling["inputs"]["model"] = _link("lora", "model")
        model = _link("sampling", "model")
    else:
        sampling["inputs"]["model"] = model
        lora["inputs"]["model"] = _link("sampling", "model")
        model = _link("lora", "model")
    if clip_first:
        lora["inputs"]["clip"] = clip
        layer["inputs"]["clip"] = _link("lora", "clip")
        clip = _link("layer", "clip")
    else:
        layer["inputs"]["clip"] = clip
        lora["inputs"]["clip"] = _link("layer", "clip")
        clip = _link("lora", "clip")
    nodes |= {"lora": lora, "sampling": sampling, "layer": layer}
    for sampler in ("sampler", "second"):
        if sampler in nodes:
            nodes[sampler]["inputs"]["model"] = model
    for prompt in ("positive", "negative"):
        nodes[prompt]["inputs"]["clip"] = clip
    return body


def _fold(body: dict[str, Any]) -> tuple[schemas.ImagesIn, dict[str, str]]:
    lowered = graph.lower(graph.ImageGraphIn.model_validate(body))
    request = graph.fold(
        lowered, _WRAPPED, name="Painter", role=_ROLE, covers=_COVERS
    )
    return request, graph.places(lowered)


@pytest.mark.parametrize("model_first", [True, False])
@pytest.mark.parametrize("clip_first", [True, False])
def test_load_lora_folds_before_or_after_the_wrapping_nodes(
    model_first: bool, clip_first: bool
) -> None:
    body = _lora_and_wrappers(
        _chain({"prompt": "a fox", "negative_prompt": "blur", "cfg_scale": 3}),
        model_first=model_first,
        clip_first=clip_first,
    )

    request, places = _fold(body)

    assert request == _request(
        negative_prompt="blur",
        cfg_scale=3,
        clip_skip=2,
        flow_shift=6,
        loras=[{"id": "detail", "strength": 0.5}],
    )
    assert (places["loras.0"], places["flow_shift"], places["clip_skip"]) == (
        "lora",
        "sampling",
        "layer",
    )


def test_two_passes_through_one_lora_chain_fold_into_one_request() -> None:
    body = _lora_and_wrappers(_hires(), model_first=True, clip_first=True)

    request, _ = _fold(body)

    assert request.loras == [schemas.LoraIn(id="detail", strength=0.5)]
    assert request.hires is not None


def test_a_second_pass_with_other_loras_is_refused_on_its_sampler() -> None:
    body = _lora_and_wrappers(_hires(), model_first=True, clip_first=True)
    # The same schedule, without the LoRA.
    body["nodes"]["plain"] = _node(
        "model_sampling_sd3", model=_link("checkpoint", "model"), shift=6
    )
    body["nodes"]["second"]["inputs"]["model"] = _link("plain", "model")

    with pytest.raises(problems.ProblemError) as caught:
        _fold(body)

    problem = caught.value.problem
    assert (problem.code, problem.node) == ("not_expressible", "second")
    assert "with other LoRAs" in problem.detail
    assert "Give both the same Load LoRAs." in problem.detail
