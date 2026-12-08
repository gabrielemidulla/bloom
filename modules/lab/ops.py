"""The Lab's own steps on masks and pictures, as ComfyUI's nodes do them.

Pure: pictures in and out. ComfyUI holds a picture as floats from 0 to 1
and a mask as one float a pixel; the Lab keeps each as an 8-bit PNG, a
mask in mode `L`, so every step reads its values as ComfyUI's do (`v /
255`), works in 32-bit floats as ComfyUI does, and rounds back.
"""

from collections.abc import Callable
from typing import Literal

import numpy as np
from PIL import Image

Array = np.ndarray
Method = Literal["nearest-exact", "bilinear", "area", "bicubic", "lanczos"]
Operation = Literal["multiply", "add", "subtract", "and", "or", "xor"]
BlendMode = Literal[
    "normal", "multiply", "screen", "overlay", "soft_light", "difference"
]
# torch's bicubic, which ComfyUI resizes with.
_CUBIC = -0.75
# Where overlay and soft light change their curve.
_HALF = 0.5
_QUARTER = 0.25


def _values(picture: Image.Image) -> Array:
    """A picture or mask as ComfyUI's floats."""
    return np.asarray(picture, dtype=np.float32) / np.float32(255)


def _picture(values: Array) -> Image.Image:
    """Floats from 0 to 1 as an 8-bit picture, or a mask for one channel."""
    eight = np.round(np.clip(values, 0, 1) * 255).astype(np.uint8)
    return Image.fromarray(eight)


def solid_mask(value: float, width: int, height: int) -> Image.Image:
    """Create Solid Mask: one value everywhere."""
    return _picture(np.full((height, width), value, np.float32))


def invert_mask(mask: Image.Image) -> Image.Image:
    """Invert Mask: 1 − the mask."""
    return _picture(1 - _values(mask))


def threshold_mask(mask: Image.Image, value: float) -> Image.Image:
    """Threshold Mask: 1 above `value`, else 0."""
    return _picture((_values(mask) > np.float32(value)).astype(np.float32))


def image_to_mask(
    picture: Image.Image, channel: Literal["red", "green", "blue"]
) -> Image.Image:
    """Convert Image to Mask: one of a picture's channels."""
    return picture.getchannel("RGB".index(channel[0].upper()))


def mask_to_image(mask: Image.Image) -> Image.Image:
    """Convert Mask to Image: the mask as grey."""
    return mask.convert("RGB")


def invert_image(picture: Image.Image) -> Image.Image:
    """Invert Image Colors: 1 − each channel."""
    return _picture(1 - _values(picture))


def crop_image(
    picture: Image.Image, width: int, height: int, x: int, y: int
) -> Image.Image:
    """Crop Image: `width` × `height` from (`x`, `y`), within the picture.

    As ComfyUI's, a corner past the picture is moved to its last pixel,
    and what runs off the picture is cut.
    """
    x, y = min(x, picture.width - 1), min(y, picture.height - 1)
    right = min(x + width, picture.width)
    bottom = min(y + height, picture.height)
    return picture.crop((x, y, right, bottom))


def grow_steps(size: tuple[int, int], expand: int, tapered: bool) -> int:
    """The steps Grow Mask takes, none past where they change nothing.

    Past where every pixel reaches every other, more steps change nothing.

    Args:
        size: The mask's height and width.
        expand: Grow Mask's `expand`.
        tapered: Whether its corners are tapered.

    Returns:
        The steps; one past the reach of a tapered mask's diamond, which
        makes it solid.
    """
    height, width = size
    reach = height + width - 1 if tapered else max(height, width)
    return min(abs(expand), reach)


def grow_mask(mask: Image.Image, expand: int, tapered: bool) -> Image.Image:
    """Grow Mask: `expand` pixels wider, or narrower when negative.

    ComfyUI repeats a 3 × 3 dilation (an erosion to shrink) `expand`
    times, of a cross when its corners are tapered: a pixel becomes the
    most (least) within that many steps of it, a diamond, else a square.
    Here each is made in a few passes of sliding windows; beyond the mask
    its edge repeats, which changes neither.
    """
    values = np.asarray(mask)
    steps = grow_steps(values.shape, expand, tapered)
    if steps == 0:
        return mask.copy()
    height, width = values.shape
    op, neutral = (np.maximum, 0) if expand > 0 else (np.minimum, 255)
    if tapered and steps > height + width - 2:
        # Every pixel reaches every other: the mask is its most (least).
        solid = values.max() if expand > 0 else values.min()
        return Image.new("L", mask.size, int(solid))
    if not tapered:
        grown = _along(
            _along(values, steps, op, neutral, (0, 1)),
            steps,
            op,
            neutral,
            (1, 0),
        )
        return Image.fromarray(grown, "L")
    # A diamond is two diagonal windows, the even points of it, with a
    # cross for the odd ones. The canvas is widened so the diagonals'
    # corners are there to pass through.
    canvas = np.pad(values, steps, constant_values=neutral)
    half = steps // 2

    def even(radius: int) -> Array:
        diagonal = _along(canvas, radius, op, neutral, (1, 1))
        return _along(diagonal[:, ::-1], radius, op, neutral, (1, 1))[:, ::-1]

    def cross(of: Array) -> Array:
        return op(
            _along(of, 1, op, neutral, (0, 1)),
            _along(of, 1, op, neutral, (1, 0)),
        )

    if steps % 2:
        grown = cross(even(half))
    else:
        grown = op(even(half), cross(even(half - 1)))
    grown = grown[steps : steps + height, steps : steps + width]
    return Image.fromarray(np.ascontiguousarray(grown), "L")


def _along(
    values: Array,
    radius: int,
    op: Callable[[Array, Array], Array],
    neutral: int,
    step: tuple[int, int],
) -> Array:
    """Each pixel the `op` of the `2 · radius + 1` centred on it.

    The window runs `step` rows and columns at a time; past the edge
    is `neutral`. Windows of 1, 2, 4… pixels are doubled until they
    cover it, so a wide window takes a few passes.
    """
    if radius == 0:
        return values
    down, right = step
    height, width = values.shape
    pad = ((radius * down,) * 2, (radius * right,) * 2)
    window = np.pad(values, pad, constant_values=neutral)
    length, span = 2 * radius + 1, 1
    while span * 2 <= length:
        rows, cols = window.shape
        window = op(
            window[: rows - span * down, : cols - span * right],
            window[span * down :, span * right :],
        )
        span *= 2
    rest = length - span
    return op(
        window[:height, :width],
        window[
            rest * down : rest * down + height,
            rest * right : rest * right + width,
        ],
    )


def feather_mask(
    mask: Image.Image, left: int, top: int, right: int, bottom: int
) -> Image.Image:
    """Feather Mask: each edge fades to 0 over that many pixels.

    The *n*th pixel from an edge, from 1, is multiplied by `n / width` of
    its fade; where two fades meet, by both.
    """
    values = _values(mask)
    height, width = values.shape
    left, right = min(left, width), min(right, width)
    top, bottom = min(top, height), min(bottom, height)
    for count, axis, from_end in (
        (left, 1, False),
        (right, 1, True),
        (top, 0, False),
        (bottom, 0, True),
    ):
        if not count:
            continue
        ramp = (np.arange(count, dtype=np.float32) + 1) / np.float32(count)
        factor = np.ones(values.shape[axis], np.float32)
        if from_end:
            factor[values.shape[axis] - count :] = ramp[::-1]
        else:
            factor[:count] = ramp
        values = values * (factor[None, :] if axis else factor[:, None])
    return _picture(values)


def composite_masks(
    destination: Image.Image,
    source: Image.Image,
    x: int,
    y: int,
    operation: Operation,
) -> Image.Image:
    """Combine Masks: `source` at (`x`, `y`) of `destination`, combined.

    The result is the destination's size, clamped to 0 to 1; `and`, `or`
    and `xor` round each mask to 0 or 1 first.
    """
    out = _values(destination)
    height, width = out.shape
    if x >= width or y >= height:
        return destination.copy()
    part = _values(source)[: height - y, : width - x]
    under = out[y : y + part.shape[0], x : x + part.shape[1]]
    if operation in ("and", "or", "xor"):
        # torch rounds half to even, so 0.5 is 0: 128 of 255 is the least 1.
        whole = {"and": np.logical_and, "or": np.logical_or}.get(
            operation, np.logical_xor
        )
        combined = whole(np.round(under) > 0, np.round(part) > 0)
    else:
        combined = {
            "multiply": under * part,
            "add": under + part,
            "subtract": under - part,
        }[operation]
    out[y : y + part.shape[0], x : x + part.shape[1]] = combined
    return _picture(out)


def blend_images(
    first: Image.Image,
    second: Image.Image,
    blend_factor: float,
    blend_mode: BlendMode,
) -> Image.Image:
    """Blend Images: `second` over `first`, `blend_factor` of the way.

    A `second` of another size is resized to `first`'s, bicubic, cropped
    to its proportion from the centre first.
    """
    below = _values(first)
    above = _values(second)
    if above.shape != below.shape:
        above = resized(above, first.width, first.height, "bicubic", crop=True)
    if blend_mode == "normal":
        blended = above
    elif blend_mode == "multiply":
        blended = below * above
    elif blend_mode == "screen":
        blended = 1 - (1 - below) * (1 - above)
    elif blend_mode == "overlay":
        blended = np.where(
            below <= _HALF, 2 * below * above, 1 - 2 * (1 - below) * (1 - above)
        )
    elif blend_mode == "soft_light":
        lifted = np.where(
            below <= _QUARTER,
            ((16 * below - 12) * below + 4) * below,
            np.sqrt(below),
        )
        blended = np.where(
            above <= _HALF,
            below - (1 - 2 * above) * below * (1 - below),
            below + (2 * above - 1) * (lifted - below),
        )
    else:
        blended = below - above
    factor = np.float32(blend_factor)
    return _picture(below * (1 - factor) + blended * factor)


def pad_for_outpaint(
    picture: Image.Image,
    margins: tuple[int, int, int, int],
    feathering: int,
) -> tuple[Image.Image, Image.Image]:
    """Pad Image for Outpainting: grey margins, and a mask to paint them.

    `margins` are the left, top, right and bottom ones.

    The mask is white over the margins. Inside, within `feathering`
    pixels of a padded side, it rises toward that side as the square of
    how near it is, if the picture is more than twice `feathering` wide
    and high.
    """
    left, top, right, bottom = margins
    width, height = picture.size
    canvas = Image.new(
        "RGB", (width + left + right, height + top + bottom), (128,) * 3
    )
    canvas.paste(picture, (left, top))
    mask = np.ones((canvas.height, canvas.width), np.float32)
    inside = np.zeros((height, width), np.float32)
    if feathering > 0 and feathering * 2 < min(height, width):
        rows = np.arange(height, dtype=np.float32)[:, None]
        cols = np.arange(width, dtype=np.float32)[None, :]
        near = np.minimum.reduce(
            np.broadcast_arrays(
                rows if top else np.float32(height),
                height - rows if bottom else np.float32(height),
                cols if left else np.float32(width),
                width - cols if right else np.float32(width),
            )
        )
        rise = (feathering - near) / np.float32(feathering)
        inside = np.where(near < feathering, rise * rise, 0).astype(np.float32)
    mask[top : top + height, left : left + width] = inside
    return canvas, _picture(mask)


def scale_by(picture: Image.Image, method: Method, scale: float) -> Image.Image:
    """Upscale Image By: each side times `scale`, rounded, by `method`."""
    width = round(picture.width * scale)
    height = round(picture.height * scale)
    if method == "lanczos":
        return picture.resize((width, height), Image.Resampling.LANCZOS)
    return _picture(resized(_values(picture), width, height, method))


def resized(
    values: Array, width: int, height: int, method: str, *, crop: bool = False
) -> Array:
    """Values resized as torch's `interpolate` does, without antialiasing.

    With `crop`, first cropped from the centre to the new proportion, as
    ComfyUI's `common_upscale` does.
    """
    if crop:
        old_height, old_width = values.shape[:2]
        old, new = old_width / old_height, width / height
        x = y = 0
        if old > new:
            x = round((old_width - old_width * (new / old)) / 2)
        elif old < new:
            y = round((old_height - old_height * (old / new)) / 2)
        values = values[y : old_height - y, x : old_width - x]
    values = _resample(values, height, 0, method)
    return _resample(values, width, 1, method)


def _resample(values: Array, size: int, axis: int, method: str) -> Array:
    """Values resampled to `size` along one axis, as torch does it."""
    moved = np.moveaxis(values, axis, 0)
    old = moved.shape[0]
    scale = old / size
    at = np.arange(size, dtype=np.float64)
    if method == "area":
        # Adaptive average pooling: each output the mean of what it spans.
        start = np.floor(at * old / size).astype(int)
        end = np.ceil((at + 1) * old / size).astype(int)
        sums = np.concatenate(
            [np.zeros((1, *moved.shape[1:]), np.float64), np.cumsum(moved, 0)]
        )
        spans = (end - start).reshape(-1, *([1] * (moved.ndim - 1)))
        out = (sums[end] - sums[start]) / spans
    elif method == "nearest":
        # torch's legacy nearest: each output takes the input at its start.
        out = moved[np.minimum(np.floor(at * scale), old - 1).astype(int)]
    elif method == "nearest-exact":
        out = moved[
            np.minimum(np.floor((at + 0.5) * scale), old - 1).astype(int)
        ]
    elif method == "bilinear":
        source = np.maximum((at + 0.5) * scale - 0.5, 0)
        low = np.floor(source).astype(int)
        high = np.minimum(low + 1, old - 1)
        part = (source - low).reshape(-1, *([1] * (moved.ndim - 1)))
        out = moved[low] * (1 - part) + moved[high] * part
    else:
        source = (at + 0.5) * scale - 0.5
        low = np.floor(source).astype(int)
        t = source - low
        weights = (
            ((_CUBIC * (t + 1) - 5 * _CUBIC) * (t + 1) + 8 * _CUBIC) * (t + 1)
            - 4 * _CUBIC,
            ((_CUBIC + 2) * t - (_CUBIC + 3)) * t * t + 1,
            ((_CUBIC + 2) * (1 - t) - (_CUBIC + 3)) * (1 - t) * (1 - t) + 1,
            ((_CUBIC * (2 - t) - 5 * _CUBIC) * (2 - t) + 8 * _CUBIC) * (2 - t)
            - 4 * _CUBIC,
        )
        out = sum(
            moved[np.clip(low + tap - 1, 0, old - 1)]
            * weight.reshape(-1, *([1] * (moved.ndim - 1)))
            for tap, weight in enumerate(weights)
        )
    return np.moveaxis(out.astype(np.float32), 0, axis)
