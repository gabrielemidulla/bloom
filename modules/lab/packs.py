"""Nodes of ComfyUI's most used node packs, under their own names.

Each is a node of ComfyUI_essentials, ComfyUI-Custom-Scripts, WAS Node
Suite or ComfyUI-KJNodes that the Lab can run with its own sockets: in
the menu's Advanced set, in a section named after its pack, with the
pack's display name (without its emoji), input and output names,
defaults, ranges and choices, and its class name to find it by. It runs
in the Lab (`pack_ops`, `expressions`), written from what the pack's node
does; what the Lab cannot do is left out, never faked. `register` adds
them to the Lab's node types and runs.
"""

import asyncio
import random
import re

from PIL import Image

import expressions
import media
import nodes
import pack_ops
import runlog
import workflow

_ESSENTIALS = "ComfyUI_essentials"
_CUSTOM_SCRIPTS = "ComfyUI-Custom-Scripts"
_WAS = "WAS Node Suite"
_KJNODES = "ComfyUI-KJNodes"
_MAX = workflow.MAX_RESOLUTION


def _label(name: str) -> str:
    return name.replace("_", " ").capitalize()


def _int(
    name: str, default: int, least: int | None, most: int | None
) -> workflow.InputSpec:
    return workflow.InputSpec(
        name=name,
        label=_label(name),
        type="number",
        field=workflow.Field(
            kind="number",
            minimum=least,
            maximum=most,
            integer=True,
            default=default,
        ),
        required=True,
    )


def _float(
    name: str, default: float, least: float, most: float
) -> workflow.InputSpec:
    return workflow.InputSpec(
        name=name,
        label=_label(name),
        type="number",
        field=workflow.Field(
            kind="number", minimum=least, maximum=most, default=default
        ),
        required=True,
    )


def _choice(
    name: str, *values: str, default: str | None = None
) -> workflow.InputSpec:
    """One of the pack's choices; as in ComfyUI, the first by default."""
    return workflow.InputSpec(
        name=name,
        label=_label(name),
        field=workflow.Field(
            kind="choice",
            default=default or values[0],
            choices=[workflow.Choice(value=v, label=v) for v in values],
        ),
    )


def _toggle(name: str, default: bool) -> workflow.InputSpec:
    """A pack's true or false, shown as Yes or No."""
    return workflow.InputSpec(
        name=name,
        label=_label(name),
        field=workflow.Field(
            kind="choice",
            default="true" if default else "false",
            choices=[
                workflow.Choice(value="true", label="Yes"),
                workflow.Choice(value="false", label="No"),
            ],
        ),
    )


def _text(name: str, default: str = "", *, long: bool = False):
    return workflow.InputSpec(
        name=name,
        label=_label(name),
        type="text",
        field=workflow.Field(
            kind="long_text" if long else "text",
            default=default,
            max_length=workflow.MAX_TEXT,
        ),
    )


def _socket(
    name: str, socket: workflow.Socket, *, required: bool = True
) -> workflow.InputSpec:
    return workflow.InputSpec(
        name=name, label=_label(name), type=socket, required=required
    )


def _out(name: str, socket: workflow.Socket) -> workflow.OutputSpec:
    return workflow.OutputSpec(name=name, label=_label(name), type=socket)


def _expression(name: str, *, long: bool) -> workflow.InputSpec:
    return workflow.InputSpec(
        name=name,
        label=_label(name),
        field=workflow.Field(
            kind="long_text" if long else "text",
            placeholder="a + b",
            max_length=expressions.MAX_LENGTH,
        ),
        required=True,
    )


_IMAGE = _out("image", "image")
_MASK = _out("mask", "mask")
_ABC = [_socket(name, "number", required=False) for name in "abc"]
_INT_FLOAT = [_out("int", "number"), _out("float", "number")]


def _node(  # noqa: PLR0913, PLR0917 (each is one part of the type)
    type_: str,
    title: str,
    pack: str,
    aliases: list[str],
    description: str,
    inputs: list[workflow.InputSpec],
    outputs: list[workflow.OutputSpec],
) -> workflow.NodeType:
    section: workflow.Category = {
        _ESSENTIALS: "Essentials",
        _CUSTOM_SCRIPTS: "Custom Scripts",
        _WAS: "WAS Suite",
        _KJNODES: "KJNodes",
    }[pack]
    return workflow.NodeType(
        type=type_,
        title=title,
        category=section,
        pack=pack,
        aliases=aliases,
        description=description,
        inputs=inputs,
        outputs=outputs,
        # A step on pictures is kept, as the Lab's own; numbers and text
        # cost less than a lookup.
        cached=any(o.type in ("image", "mask") for o in outputs),
    )


NODE_TYPES: list[workflow.NodeType] = [
    _node(
        "comfy.essentials.simple_math",
        "Simple Math",
        _ESSENTIALS,
        ["SimpleMath+"],
        "Works out what you write with a, b and c: + − * / // % **, "
        "comparisons, and, or, not, min, max and round.",
        [_expression("value", long=False), *_ABC],
        _INT_FLOAT,
    ),
    _node(
        "comfy.essentials.get_image_size",
        "Get Image Size",
        _ESSENTIALS,
        ["GetImageSize+"],
        "A picture’s width and height, in pixels.",
        [_socket("image", "image")],
        [_out("width", "number"), _out("height", "number")],
    ),
    _node(
        "comfy.essentials.image_resize",
        "Image Resize",
        _ESSENTIALS,
        ["ImageResize+"],
        "Resizes a picture: stretched, kept in proportion, filled and "
        "cropped, or padded; always, or only to shrink or to grow it.",
        [
            _socket("image", "image"),
            _int("width", 512, 0, _MAX),
            _int("height", 512, 0, _MAX),
            _choice(
                "interpolation",
                "nearest",
                "bilinear",
                "bicubic",
                "area",
                "nearest-exact",
                "lanczos",
            ),
            _choice(
                "method", "stretch", "keep proportion", "fill / crop", "pad"
            ),
            _choice(
                "condition",
                "always",
                "downscale if bigger",
                "upscale if smaller",
                "if bigger area",
                "if smaller area",
            ),
            _int("multiple_of", 0, 0, 512),
        ],
        [_IMAGE, _out("width", "number"), _out("height", "number")],
    ),
    _node(
        "comfy.essentials.image_crop",
        "Image Crop",
        _ESSENTIALS,
        ["ImageCrop+"],
        "Cuts out part of a picture at a corner, a side or the centre, "
        "moved by offsets, and says where it was.",
        [
            _socket("image", "image"),
            _int("width", 256, 0, _MAX),
            _int("height", 256, 0, _MAX),
            _choice(
                "position",
                "top-left",
                "top-center",
                "top-right",
                "right-center",
                "bottom-right",
                "bottom-center",
                "bottom-left",
                "left-center",
                "center",
            ),
            _int("x_offset", 0, -99999, None),
            _int("y_offset", 0, -99999, None),
        ],
        [_IMAGE, _out("x", "number"), _out("y", "number")],
    ),
    _node(
        "comfy.essentials.image_flip",
        "Image Flip",
        _ESSENTIALS,
        ["ImageFlip+"],
        "Mirrors a picture left to right (x), top to bottom (y), or both.",
        [_socket("image", "image"), _choice("axis", "x", "y", "xy")],
        [_IMAGE],
    ),
    _node(
        "comfy.essentials.image_composite",
        "Image Composite",
        _ESSENTIALS,
        ["ImageComposite+"],
        "Lays one picture on another at a position, through a mask "
        "where given.",
        [
            _socket("destination", "image"),
            _socket("source", "image"),
            _int("x", 0, -_MAX, _MAX),
            _int("y", 0, -_MAX, _MAX),
            _int("offset_x", 0, -_MAX, _MAX),
            _int("offset_y", 0, -_MAX, _MAX),
            _socket("mask", "mask", required=False),
        ],
        [_IMAGE],
    ),
    _node(
        "comfy.essentials.image_color_match",
        "Image Color Match",
        _ESSENTIALS,
        ["ImageColorMatch+"],
        "Gives a picture the colours of a reference: each channel’s mean "
        "and spread, in a colour space.",
        [
            _socket("image", "image"),
            _socket("reference", "image"),
            _choice("color_space", *pack_ops.COLOR_SPACES),
            _float("factor", 1, 0, 1),
            _socket("reference_mask", "mask", required=False),
        ],
        [_IMAGE],
    ),
    _node(
        "comfy.essentials.image_cas",
        "Image Contrast Adaptive Sharpening",
        _ESSENTIALS,
        ["ImageCASharpening+"],
        "Sharpens a picture, less where it is already sharp: AMD's "
        "contrast adaptive sharpening.",
        [_socket("image", "image"), _float("amount", 0.8, 0, 1)],
        [_IMAGE],
    ),
    _node(
        "comfy.essentials.mask_blur",
        "Mask Blur",
        _ESSENTIALS,
        ["MaskBlur+"],
        "Blurs a mask with a Gaussian kernel of some pixels.",
        [_socket("mask", "mask"), _int("amount", 6, 0, 256)],
        [_MASK],
    ),
    _node(
        "comfy.essentials.mask_fix",
        "Mask Fix",
        _ESSENTIALS,
        ["MaskFix+"],
        "Tidies a mask: grows or shrinks it, fills small holes, removes "
        "specks, smooths and blurs its edge.",
        [
            _socket("mask", "mask"),
            _int("erode_dilate", 0, -256, 256),
            _int("fill_holes", 0, 0, 128),
            _int("remove_isolated_pixels", 0, 0, 32),
            _int("smooth", 0, 0, 256),
            _int("blur", 0, 0, 256),
        ],
        [_MASK],
    ),
    _node(
        "comfy.essentials.mask_bounding_box",
        "Mask Bounding Box",
        _ESSENTIALS,
        ["MaskBoundingBox+"],
        "Cuts a mask, and a picture, to the box around what the mask "
        "covers, and says where it is.",
        [
            _socket("mask", "mask"),
            _int("padding", 0, 0, 4096),
            _int("blur", 0, 0, 256),
            _socket("image_optional", "image", required=False),
        ],
        [
            _MASK,
            _IMAGE,
            _out("x", "number"),
            _out("y", "number"),
            _out("width", "number"),
            _out("height", "number"),
        ],
    ),
    _node(
        "comfy.essentials.mask_from_color",
        "Mask From Color",
        _ESSENTIALS,
        ["MaskFromColor+"],
        "A mask of where a picture is one colour, give or take a threshold.",
        [
            _socket("image", "image"),
            _int("red", 255, 0, 255),
            _int("green", 255, 0, 255),
            _int("blue", 255, 0, 255),
            _int("threshold", 0, 0, 127),
        ],
        [_MASK],
    ),
    _node(
        "comfy.custom_scripts.math_expression",
        "Math Expression",
        _CUSTOM_SCRIPTS,
        ["MathExpression|pysssss"],
        "Works out what you write with a, b and c: arithmetic, bitwise "
        "and logic operators, round, ceil, floor, min, max, sqrt, int "
        "and iif.",
        [_expression("expression", long=True), *_ABC],
        _INT_FLOAT,
    ),
    _node(
        "comfy.custom_scripts.constrain_image",
        "Constrain Image",
        _CUSTOM_SCRIPTS,
        ["ConstrainImage|pysssss"],
        "Resizes a picture within a largest and smallest size, in "
        "proportion, cropping what is over if asked.",
        [
            _socket("images", "image"),
            _int("max_width", 1024, 0, None),
            _int("max_height", 1024, 0, None),
            _int("min_width", 0, 0, None),
            _int("min_height", 0, 0, None),
            _choice("crop_if_required", "yes", "no", default="no"),
        ],
        [_IMAGE],
    ),
    _node(
        "comfy.custom_scripts.string_function",
        "String Function",
        _CUSTOM_SCRIPTS,
        ["StringFunction|pysssss"],
        "Joins up to three texts, or replaces text b with text c in "
        "text a; tidied as tags if asked.",
        [
            _choice("action", "append", "replace"),
            _choice("tidy_tags", "yes", "no"),
            _text("text_a", long=True),
            _text("text_b", long=True),
            _text("text_c", long=True),
        ],
        [_out("string", "text")],
    ),
    _node(
        "comfy.was.image_blank",
        "Image Blank",
        _WAS,
        ["Image Blank"],
        "A picture of one colour, its sides a multiple of 8.",
        [
            _int("width", 512, 8, 4096),
            _int("height", 512, 8, 4096),
            _int("red", 255, 0, 255),
            _int("green", 255, 0, 255),
            _int("blue", 255, 0, 255),
        ],
        [_IMAGE],
    ),
    _node(
        "comfy.was.image_levels_adjustment",
        "Image Levels Adjustment",
        _WAS,
        ["Image Levels Adjustment"],
        "Sets a picture’s black and white points and its midtone, as "
        "levels in a photo editor.",
        [
            _socket("image", "image"),
            _float("black_level", 0, 0, 255),
            _float("mid_level", 127.5, 0, 255),
            _float("white_level", 255, 0, 255),
        ],
        [_IMAGE],
    ),
    _node(
        "comfy.was.image_filter_adjustments",
        "Image Filter Adjustments",
        _WAS,
        ["Image Filter Adjustments"],
        "Adjusts a picture’s brightness, contrast, saturation and "
        "sharpness; blurs it, or enhances its edges and detail.",
        [
            _socket("image", "image"),
            _float("brightness", 0, -1, 1),
            _float("contrast", 1, -1, 2),
            _float("saturation", 1, 0, 5),
            _float("sharpness", 1, -5, 5),
            _int("blur", 0, 0, 16),
            _float("gaussian_blur", 0, 0, 1024),
            _float("edge_enhance", 0, 0, 1),
            _toggle("detail_enhance", False),
        ],
        [_IMAGE],
    ),
    _node(
        "comfy.was.text_concatenate",
        "Text Concatenate",
        _WAS,
        ["Text Concatenate"],
        "Joins up to four texts with a delimiter, leaving out empty ones.",
        [
            workflow.InputSpec(
                name="delimiter",
                label="Delimiter",
                field=workflow.Field(
                    kind="text", default=", ", max_length=workflow.MAX_TEXT
                ),
            ),
            _toggle("clean_whitespace", True),
            *(_socket(f"text_{x}", "text", required=False) for x in "abcd"),
        ],
        [_out("string", "text")],
    ),
    _node(
        "comfy.was.text_find_and_replace",
        "Text Find and Replace",
        _WAS,
        ["Text Find and Replace"],
        "Replaces each time a text is found in another, and counts them.",
        [
            _socket("text", "text"),
            workflow.InputSpec(
                name="find",
                label="Find",
                field=workflow.Field(
                    kind="text", default="", max_length=workflow.MAX_TEXT
                ),
            ),
            workflow.InputSpec(
                name="replace",
                label="Replace",
                field=workflow.Field(
                    kind="text", default="", max_length=workflow.MAX_TEXT
                ),
            ),
        ],
        [
            _out("result_text", "text"),
            _out("replacement_count_number", "number"),
            _out("replacement_count_float", "number"),
            _out("replacement_count_int", "number"),
        ],
    ),
    _node(
        "comfy.was.text_random_line",
        "Text Random Line",
        _WAS,
        ["Text Random Line"],
        "One line of a text, drawn by a seed: the same seed, the same line.",
        [_socket("text", "text"), _int("seed", 0, 0, workflow.MAX_SEED)],
        [_out("string", "text")],
    ),
    _node(
        "comfy.kjnodes.grow_mask_with_blur",
        "Grow Mask With Blur",
        _KJNODES,
        ["GrowMaskWithBlur"],
        "Grows or shrinks a mask, fills its holes and blurs it; gives it "
        "and its inverse.",
        [
            _socket("mask", "mask"),
            _int("expand", 0, -_MAX, _MAX),
            _toggle("tapered_corners", True),
            _toggle("flip_input", False),
            _float("blur_radius", 0, 0, 100),
            _toggle("fill_holes", False),
        ],
        [_MASK, _out("mask_inverted", "mask")],
    ),
    _node(
        "comfy.kjnodes.color_match_v2",
        "Color Match V2",
        _KJNODES,
        ["ColorMatchV2"],
        "Gives a picture the colours of a reference, by Monge–Kantorovich "
        "transfer, histogram matching or Reinhard's in L*a*b*.",
        [
            _socket("image_target", "image"),
            _socket("image_ref", "image"),
            _choice("method", *pack_ops.COLOR_MATCHES),
            _float("strength", 1, 0, 10),
        ],
        [_IMAGE],
    ),
    _node(
        "comfy.kjnodes.image_concatenate",
        "Image Concatenate",
        _KJNODES,
        ["ImageConcanate"],
        "Puts two pictures side by side or one above the other, the "
        "second resized to match if asked.",
        [
            _socket("image1", "image"),
            _socket("image2", "image"),
            _choice("direction", "right", "down", "left", "up"),
            _toggle("match_image_size", True),
        ],
        [_IMAGE],
    ),
]


async def _open(
    context: nodes.Context, picture: runlog.ImageOutput
) -> Image.Image:
    return await asyncio.to_thread(media.read, context.app.data_dir, picture.id)


async def _open_mask(
    context: nodes.Context, mask: runlog.ImageOutput
) -> Image.Image:
    return (await _open(context, mask)).convert("L")


async def _keep(
    context: nodes.Context, picture: Image.Image
) -> runlog.ImageOutput:
    kept = await asyncio.to_thread(media.keep, context.app.data_dir, picture)
    await media.hold(context.app.db, context.user_id, kept)
    return runlog.ImageOutput(id=kept.id, width=kept.width, height=kept.height)


def _number(value: float) -> runlog.NumberOutput:
    return runlog.NumberOutput(value=value)


def _text_out(value: str) -> runlog.TextOutput:
    if len(value) > workflow.MAX_MADE_TEXT:
        raise nodes.too_long()
    return runlog.TextOutput(value=value)


def _bounded(width: int, height: int) -> None:
    """Refuses a picture over the Lab's pixels, or empty, before it is made."""
    if min(width, height) < 1:
        side = "wide" if width < 1 else "high"
        raise nodes.NodeError(
            "picture_too_small",
            f"This would make a picture 0 pixels {side}. Change its sizes "
            "or position.",
        )
    if width * height > media.MAX_PIXELS:
        raise nodes.NodeError(
            "picture_too_large",
            f"This would make a picture of {width:,} × {height:,} pixels, "
            f"and the Lab makes up to {media.MAX_PIXELS:,}. Make it smaller.",
        )


def _evaluate(
    grammar: expressions.Grammar,
    text: str,
    names: dict[str, expressions.Number | None],
) -> expressions.Number:
    try:
        return expressions.evaluate(grammar, text, names)
    except expressions.ExpressionError as e:
        raise nodes.NodeError("invalid_expression", e.detail) from e


def _given(values: nodes.Values) -> dict[str, expressions.Number | None]:
    """a, b and c as an expression takes them: whole numbers as whole."""
    names: dict[str, expressions.Number | None] = {}
    for name in "abc":
        number = values[name]
        if isinstance(number, float) and number.is_integer():
            number = int(number)
        names[name] = number
    return names


async def _simple_math(_: nodes.Context, values: nodes.Values) -> nodes.Outputs:
    # What is not connected is 0, as in the pack.
    names = {k: 0 if v is None else v for k, v in _given(values).items()}
    found = _evaluate(expressions.SIMPLE_MATH, values["value"], names)
    return {"int": _number(round(found)), "float": _number(found)}


async def _math_expression(
    _: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    found = _evaluate(
        expressions.MATH_EXPRESSION, values["expression"], _given(values)
    )
    return {"int": _number(int(found)), "float": _number(found)}


async def _get_image_size(
    _: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture: runlog.ImageOutput = values["image"]
    return {"width": _number(picture.width), "height": _number(picture.height)}


async def _image_resize(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture = await _open(context, values["image"])
    plan = pack_ops.resize_plan(
        picture.size,
        (values["width"], values["height"]),
        values["method"],
        values["condition"],
        values["multiple_of"],
    )
    if plan.apply:
        _bounded(*plan.size)
        _bounded(*plan.canvas)
    made = await asyncio.to_thread(
        pack_ops.image_resize, picture, plan, values["interpolation"]
    )
    _bounded(*made.size)
    return {
        "image": await _keep(context, made),
        "width": _number(made.width),
        "height": _number(made.height),
    }


async def _image_crop(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture = await _open(context, values["image"])
    box = pack_ops.crop_box(
        picture.size,
        (values["width"], values["height"]),
        values["position"],
        (values["x_offset"], values["y_offset"]),
    )
    left, top, right, bottom = box
    if right <= left or bottom <= top:
        raise nodes.NodeError(
            "picture_too_small",
            "Nothing of the picture is inside this crop. Give it a width "
            "and height, and offsets that keep it on the picture.",
        )
    return {
        "image": await _keep(context, picture.crop(box)),
        "x": _number(left),
        "y": _number(top),
    }


async def _image_flip(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture = await _open(context, values["image"])
    made = pack_ops.image_flip(picture, values["axis"])
    return {"image": await _keep(context, made)}


async def _image_composite(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    destination = await _open(context, values["destination"])
    source = await _open(context, values["source"])
    mask = values["mask"] and await _open_mask(context, values["mask"])
    made = await asyncio.to_thread(
        pack_ops.image_composite,
        destination,
        source,
        values["x"] + values["offset_x"],
        values["y"] + values["offset_y"],
        mask,
    )
    return {"image": await _keep(context, made)}


async def _image_color_match(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture = await _open(context, values["image"])
    reference = await _open(context, values["reference"])
    mask = values["reference_mask"]
    made = await asyncio.to_thread(
        pack_ops.image_color_match,
        picture,
        reference,
        values["color_space"],
        values["factor"],
        mask and await _open_mask(context, mask),
    )
    return {"image": await _keep(context, made)}


async def _image_cas(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture = await _open(context, values["image"])
    made = await asyncio.to_thread(
        pack_ops.contrast_adaptive_sharpening, picture, values["amount"]
    )
    return {"image": await _keep(context, made)}


async def _mask_blur(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    mask = await _open_mask(context, values["mask"])
    made = await asyncio.to_thread(pack_ops.mask_blur, mask, values["amount"])
    return {"mask": await _keep(context, made)}


async def _mask_fix(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    mask = await _open_mask(context, values["mask"])
    made = await asyncio.to_thread(
        pack_ops.mask_fix,
        mask,
        values["erode_dilate"],
        values["fill_holes"],
        values["remove_isolated_pixels"],
        values["smooth"],
        values["blur"],
    )
    return {"mask": await _keep(context, made)}


async def _mask_bounding_box(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    mask = await _open_mask(context, values["mask"])
    picture = values["image_optional"]
    found = await asyncio.to_thread(
        pack_ops.mask_bounding_box,
        mask,
        values["padding"],
        values["blur"],
        picture and await _open(context, picture),
    )
    if found is None:
        raise nodes.NodeError(
            "mask_empty",
            "This mask is black everywhere, so nothing has a box. Give it "
            "a mask with some white.",
        )
    cut, part, (left, top, right, bottom) = found
    return {
        "mask": await _keep(context, cut),
        "image": await _keep(context, part),
        "x": _number(left),
        "y": _number(top),
        "width": _number(right - left),
        "height": _number(bottom - top),
    }


async def _mask_from_color(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture = await _open(context, values["image"])
    color = (values["red"], values["green"], values["blue"])
    made = await asyncio.to_thread(
        pack_ops.mask_from_color, picture, color, values["threshold"]
    )
    return {"mask": await _keep(context, made)}


async def _constrain_image(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture = await _open(context, values["images"])
    plan = pack_ops.constrain_plan(
        picture.size,
        (values["max_width"], values["max_height"]),
        (values["min_width"], values["min_height"]),
        values["crop_if_required"] == "yes",
    )
    if plan is None:
        raise nodes.NodeError(
            "picture_too_small",
            "This would make a picture 0 pixels wide or high. Raise its "
            "largest width and height.",
        )
    size, box = plan
    _bounded(*size)
    made = await asyncio.to_thread(
        picture.resize, size, Image.Resampling.LANCZOS
    )
    return {"image": await _keep(context, made.crop(box) if box else made)}


# Runs of spaces, and of commas, that tidying tags makes one.
_SPACES = re.compile(r"\s{2,}")
_COMMAS = re.compile(r",{2,}")


async def _string_function(
    _: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    tidy = values["tidy_tags"] == "yes"
    first, find, put = (values[f"text_{x}"] or "" for x in "abc")
    if values["action"] == "append":
        out = (", " if tidy else "").join(t for t in (first, find, put) if t)
    else:
        if find.startswith("/") and find.endswith("/"):
            raise nodes.NodeError(
                "pattern_unsupported",
                "The Lab replaces text as written and does not run patterns "
                f"such as {find[:40]}. Remove the slashes to replace that "
                "text itself.",
            )
        if len(first) + first.count(find) * (len(put) - len(find)) > (
            workflow.MAX_MADE_TEXT
        ):
            raise nodes.too_long()
        out = first.replace(find, put)
    if tidy:
        out = _COMMAS.sub(",", _SPACES.sub(" ", out).replace(" ,", ",")).strip()
    return {"string": _text_out(out)}


async def _image_blank(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    # The pack makes each side a multiple of 8, rounding down.
    width, height = values["width"] // 8 * 8, values["height"] // 8 * 8
    _bounded(width, height)
    color = (values["red"], values["green"], values["blue"])
    made = Image.new("RGB", (width, height), color)
    return {"image": await _keep(context, made)}


async def _image_levels(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    black, mid = values["black_level"], values["mid_level"]
    white = values["white_level"]
    if white <= black or (mid > black and mid >= white):
        raise nodes.NodeError(
            "invalid_levels",
            "The white level must be above the black level, and the mid "
            "level below the white level. Change them.",
        )
    picture = await _open(context, values["image"])
    made = await asyncio.to_thread(
        pack_ops.image_levels, picture, black, mid, white
    )
    return {"image": await _keep(context, made)}


async def _image_filters(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    picture = await _open(context, values["image"])
    made = await asyncio.to_thread(
        pack_ops.image_filters,
        picture,
        values["brightness"],
        values["contrast"],
        values["saturation"],
        values["sharpness"],
        values["blur"],
        values["gaussian_blur"],
        values["edge_enhance"],
        values["detail_enhance"] == "true",
    )
    return {"image": await _keep(context, made)}


async def _text_concatenate(
    _: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    delimiter = values["delimiter"]
    # The pack takes a typed \n for a line break.
    if delimiter == "\\n":
        delimiter = "\n"
    texts = [values[f"text_{x}"] for x in "abcd"]
    if values["clean_whitespace"] == "true":
        texts = [text and text.strip() for text in texts]
    kept = [text for text in texts if text]
    if sum(map(len, kept)) + len(delimiter) * len(kept) > (
        workflow.MAX_MADE_TEXT
    ):
        raise nodes.too_long()
    return {"string": _text_out(delimiter.join(kept))}


async def _text_find_and_replace(
    _: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    text, find, put = values["text"], values["find"], values["replace"]
    count = text.count(find)
    if len(text) + count * (len(put) - len(find)) > workflow.MAX_MADE_TEXT:
        raise nodes.too_long()
    return {
        "result_text": _text_out(text.replace(find, put)),
        "replacement_count_number": _number(count),
        "replacement_count_float": _number(count),
        "replacement_count_int": _number(count),
    }


async def _text_random_line(
    _: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    # Python's generator under the seed: the line the pack draws for it.
    line = random.Random(values["seed"]).choice(values["text"].split("\n"))
    return {"string": _text_out(line)}


async def _grow_mask_with_blur(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    expand, flip = values["expand"], values["flip_input"] == "true"
    mask = values["mask"]
    if expand:
        # Grown as Grow Mask grows, within its bounds. Growing the flipped
        # mask is shrinking the mask and flipping that.
        grown = await nodes.RUNS["lab.grow_mask"](
            context,
            {
                "mask": mask,
                "expand": -expand if flip else expand,
                "tapered_corners": values["tapered_corners"],
            },
        )
        mask = grown["mask"]
    made = await _open_mask(context, mask)
    if flip:
        made = made.point(lambda value: 255 - value)
    made = await asyncio.to_thread(
        pack_ops.grow_mask_with_blur,
        made,
        values["fill_holes"] == "true",
        values["blur_radius"],
    )
    inverted = made.point(lambda value: 255 - value)
    return {
        "mask": await _keep(context, made),
        "mask_inverted": await _keep(context, inverted),
    }


async def _color_match(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    target = await _open(context, values["image_target"])
    reference = await _open(context, values["image_ref"])
    made = await asyncio.to_thread(
        pack_ops.color_match,
        target,
        reference,
        values["method"],
        values["strength"],
    )
    return {"image": await _keep(context, made)}


async def _image_concatenate(
    context: nodes.Context, values: nodes.Values
) -> nodes.Outputs:
    first = await _open(context, values["image1"])
    second = await _open(context, values["image2"])
    plan = pack_ops.concatenate_plan(
        first.size,
        second.size,
        values["direction"],
        values["match_image_size"] == "true",
    )
    _bounded(*plan.size)
    _bounded(*plan.canvas)
    made = await asyncio.to_thread(pack_ops.concatenate, first, second, plan)
    return {"image": await _keep(context, made)}


RUNS: dict[str, nodes.Run] = {
    "comfy.essentials.simple_math": _simple_math,
    "comfy.essentials.get_image_size": _get_image_size,
    "comfy.essentials.image_resize": _image_resize,
    "comfy.essentials.image_crop": _image_crop,
    "comfy.essentials.image_flip": _image_flip,
    "comfy.essentials.image_composite": _image_composite,
    "comfy.essentials.image_color_match": _image_color_match,
    "comfy.essentials.image_cas": _image_cas,
    "comfy.essentials.mask_blur": _mask_blur,
    "comfy.essentials.mask_fix": _mask_fix,
    "comfy.essentials.mask_bounding_box": _mask_bounding_box,
    "comfy.essentials.mask_from_color": _mask_from_color,
    "comfy.custom_scripts.math_expression": _math_expression,
    "comfy.custom_scripts.constrain_image": _constrain_image,
    "comfy.custom_scripts.string_function": _string_function,
    "comfy.was.image_blank": _image_blank,
    "comfy.was.image_levels_adjustment": _image_levels,
    "comfy.was.image_filter_adjustments": _image_filters,
    "comfy.was.text_concatenate": _text_concatenate,
    "comfy.was.text_find_and_replace": _text_find_and_replace,
    "comfy.was.text_random_line": _text_random_line,
    "comfy.kjnodes.grow_mask_with_blur": _grow_mask_with_blur,
    "comfy.kjnodes.color_match_v2": _color_match,
    "comfy.kjnodes.image_concatenate": _image_concatenate,
}


def register() -> None:
    """Adds the packs' nodes to the Lab's node types and runs."""
    workflow.NODE_TYPES.extend(NODE_TYPES)
    workflow.TYPES.update({spec.type: spec for spec in NODE_TYPES})
    nodes.RUNS.update(RUNS)
