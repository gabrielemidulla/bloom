"""The steps of ComfyUI's node packs on pictures and masks.

Pure: pictures in and out, as in `ops`, and each written from what its
pack's node does, never from its code. A picture is read as the packs
read ComfyUI's, `v / 255` in 32-bit floats, and rounded back to 8 bits;
where a pack goes through Pillow, it goes through Pillow here too, with
the same steps. What a step will make is planned first (`*_plan`), so
the Lab refuses a picture too large before it makes it.
"""

from collections.abc import Callable, Iterable
import concurrent.futures
import dataclasses
import functools
import math
import os
from typing import Literal

import numpy as np
from PIL import Image
from PIL import ImageEnhance
from PIL import ImageFilter
from PIL import ImageOps

import ops
import workflow

Array = np.ndarray
# A part of a picture: its left, top, right and bottom edges.
Box = tuple[int, int, int, int]
# Where a mask is cut in two, as the packs cut it.
_HALF_WAY = 0.5
# How far a cubic reaches, in input pixels, before it is widened.
_CUBIC_REACH = 2
# Above this many taps a blur goes through the Fourier transform, and
# by blocks of this many columns.
_FEW_TAPS = 31
_BLOCK = 512
# Sharpening goes by strips of this many rows.
_ROWS = 128
# Image Filter Adjustments blurs by strips of this many rows, on up to
# this many threads.
_BLUR_ROWS = 512
_BLUR_THREADS = 8
# A colour variance below this is none: 8-bit pictures have far more.
_NO_SPREAD = 1e-14
# Colours are matched by strips of rows of about this many pixels, so a
# 16 MP picture's floats are never all made at once.
_STRIP = 1 << 20
# An 8-bit level as the packs read it: v / 255 in 32-bit floats.
_LEVELS = np.arange(256, dtype=np.float32) / np.float32(255)


def _floats(picture: Image.Image | Array) -> Array:
    return np.asarray(picture, dtype=np.float32) / np.float32(255)


def _rounded(values: Array) -> Array:
    return np.round(np.clip(values, 0, 1) * 255).astype(np.uint8)


def _picture(values: Array) -> Image.Image:
    return Image.fromarray(_rounded(values))


def _strips(height: int, width: int) -> list[slice]:
    """A picture's rows, in strips of about `_STRIP` pixels."""
    rows = max(1, _STRIP // max(width, 1))
    return [slice(top, top + rows) for top in range(0, height, rows)]


def _eight(values: Array) -> Image.Image:
    """Floats as Pillow is handed them by the packs: cut, not rounded."""
    return Image.fromarray(np.clip(values * 255, 0, 255).astype(np.uint8))


# ComfyUI_essentials.


@dataclasses.dataclass(frozen=True)
class ResizePlan:
    """What Image Resize does to a picture.

    Attributes:
        apply: Its condition holds: it is resized at all.
        size: The size it is resampled to.
        pads: The black margins added to it, left, top, right, bottom.
        crop: The part kept of it, when it fills and crops.
        multiple_of: Each side is cut to a multiple of this, if over 1.
    """

    apply: bool
    size: tuple[int, int]
    pads: tuple[int, int, int, int] = (0, 0, 0, 0)
    crop: Box | None = None
    multiple_of: int = 0

    @property
    def canvas(self) -> tuple[int, int]:
        """Its size once padded."""
        left, top, right, bottom = self.pads
        return self.size[0] + left + right, self.size[1] + top + bottom


def resize_plan(
    size: tuple[int, int],
    target: tuple[int, int],
    method: str,
    condition: str,
    multiple_of: int,
) -> ResizePlan:
    """How Image Resize resizes a picture of a size.

    A side of 0 is the picture's own. Keeping proportion fits the picture
    inside the size (a side of 0 there leaves the other free); pad fits it
    and centres it on a black canvas of the size; fill / crop covers the
    size and cuts what is over from the centre; stretch takes the size.
    """
    old_width, old_height = size
    width, height = target
    if multiple_of > 1:
        width -= width % multiple_of
        height -= height % multiple_of
    pads = (0, 0, 0, 0)
    crop = None
    if method in ("keep proportion", "pad"):
        # As the pack, a side left at 0 is free only when the picture is
        # smaller than the other side asks.
        if not width:
            width = (
                workflow.MAX_RESOLUTION if old_height < height else old_width
            )
        if not height:
            height = (
                workflow.MAX_RESOLUTION if old_width < width else old_height
            )
        ratio = min(width / old_width, height / old_height)
        new = round(old_width * ratio), round(old_height * ratio)
        if method == "pad":
            left, top = (width - new[0]) // 2, (height - new[1]) // 2
            pads = (left, top, width - new[0] - left, height - new[1] - top)
    elif method == "fill / crop":
        width, height = width or old_width, height or old_height
        ratio = max(width / old_width, height / old_height)
        new = round(old_width * ratio), round(old_height * ratio)
        left, top = (new[0] - width) // 2, (new[1] - height) // 2
        crop = (left, top, left + width, top + height)
    else:
        new = width or old_width, height or old_height
    old_area, new_area = old_width * old_height, new[0] * new[1]
    apply = {
        "always": True,
        "downscale if bigger": old_width > new[0] or old_height > new[1],
        "upscale if smaller": old_width < new[0] or old_height < new[1],
        "if bigger area": old_area > new_area,
        "if smaller area": old_area < new_area,
    }[condition]
    return ResizePlan(apply, new, pads, crop, multiple_of)


def image_resize(
    picture: Image.Image, plan: ResizePlan, interpolation: str
) -> Image.Image:
    """Image Resize: a picture resized as planned.

    Lanczos resamples with Pillow, as ComfyUI does; the rest as torch's
    `interpolate` without antialiasing.
    """
    out = picture
    if plan.apply:
        if interpolation == "lanczos":
            out = picture.resize(plan.size, Image.Resampling.LANCZOS)
        else:
            width, height = plan.size
            values = _floats(picture)
            out = _picture(ops.resized(values, width, height, interpolation))
        if any(plan.pads):
            canvas = Image.new("RGB", plan.canvas)
            canvas.paste(out, plan.pads[:2])
            out = canvas
        if plan.crop:
            out = out.crop(plan.crop)
    if plan.multiple_of > 1:
        # The rest past a multiple is cut, its larger half from the end.
        extra = [side % plan.multiple_of for side in out.size]
        left, top = extra[0] // 2, extra[1] // 2
        right, bottom = out.width - extra[0] + left, out.height - extra[1] + top
        out = out.crop((left, top, right, bottom))
    return out


def crop_box(
    size: tuple[int, int],
    crop: tuple[int, int],
    position: str,
    offset: tuple[int, int],
) -> Box:
    """Where Image Crop cuts: its size at one of nine places, moved.

    The size is at most the picture's; the place is a corner, the middle
    of a side or the centre, halves rounded to even; the offsets move it,
    and what is then off the picture is left out.
    """
    old_width, old_height = size
    width, height = min(crop[0], old_width), min(crop[1], old_height)

    def at(start: str, end: str, room: int) -> int:
        if start in position:
            return 0
        return room if end in position else round(room / 2)

    x = at("left", "right", old_width - width) + offset[0]
    y = at("top", "bottom", old_height - height) + offset[1]
    right, bottom = min(x + width, old_width), min(y + height, old_height)
    return max(x, 0), max(y, 0), right, bottom


def image_flip(picture: Image.Image, axis: str) -> Image.Image:
    """Image Flip: mirrored along x (left to right), y, or both."""
    if "x" in axis:
        picture = picture.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if "y" in axis:
        picture = picture.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return picture


def image_composite(
    destination: Image.Image,
    source: Image.Image,
    x: int,
    y: int,
    mask: Image.Image | None,
) -> Image.Image:
    """Image Composite: `source` laid on `destination` with its corner at x, y.

    Through `mask` where given, stretched bicubic to the source if of
    another size. What falls off the destination is left out, on any
    side.
    """
    under = _floats(destination)
    over = _floats(source)
    height, width = over.shape[:2]
    if mask is None:
        weight = np.ones((height, width), np.float32)
    else:
        weight = _floats(mask)
        if weight.shape != (height, width):
            weight = ops.resized(weight, width, height, "bicubic")
    left, top = max(x, 0), max(y, 0)
    right = min(x + width, destination.width)
    bottom = min(y + height, destination.height)
    if right <= left or bottom <= top:
        return destination.copy()
    part = (slice(top - y, bottom - y), slice(left - x, right - x))
    shown = weight[part][..., None]
    below = under[top:bottom, left:right]
    under[top:bottom, left:right] = over[part] * shown + below * (1 - shown)
    return _picture(under)


# The sRGB primaries to CIE XYZ, under D65's white.
_RGB_TO_XYZ = np.array(
    [
        [0.412453, 0.357580, 0.180423],
        [0.212671, 0.715160, 0.072169],
        [0.019334, 0.119193, 0.950227],
    ],
    np.float32,
)
_WHITE = np.array([0.95047, 1.0, 1.08883], np.float32)
# CIE L*a*b*'s cube root gives way to a line below (6/29)^3.
_LAB_LOW = np.float32(0.008856)
_LAB_SLOPE = np.float32(7.787)
_LAB_START = np.float32(4 / 29)
# BT.601's luma; YCbCr's chroma around 0.5, YUV's around 0.
_LUMA = np.array([0.299, 0.587, 0.114], np.float32)
_YCBCR = np.array(
    [_LUMA, 0.564 * (np.eye(3)[2] - _LUMA), 0.713 * (np.eye(3)[0] - _LUMA)],
    np.float32,
)
_YUV = np.array(
    [_LUMA, [-0.147, -0.289, 0.436], [0.615, -0.515, -0.100]], np.float32
)
_HALF = np.array([0, 0.5, 0.5], np.float32)
_NONE = np.zeros(3, np.float32)


def _linear(matrix: Array, offset: Array) -> tuple[Callable, Callable]:
    """A colour space a matrix makes of RGB, and its exact way back."""
    back = np.linalg.inv(matrix).astype(np.float32)
    return (
        lambda rgb: rgb @ matrix.T + offset,
        lambda values: (values - offset) @ back.T,
    )


def to_lab(rgb: Array) -> Array:
    """Colours in sRGB as CIE L*a*b*, under D65."""
    linear = np.where(
        rgb > np.float32(0.04045),
        ((rgb + np.float32(0.055)) / np.float32(1.055)) ** np.float32(2.4),
        rgb / np.float32(12.92),
    )
    xyz = linear @ _RGB_TO_XYZ.T / _WHITE
    f = np.where(xyz > _LAB_LOW, np.cbrt(xyz), _LAB_SLOPE * xyz + _LAB_START)
    return np.stack(
        [
            116 * f[..., 1] - 16,
            500 * (f[..., 0] - f[..., 1]),
            200 * (f[..., 1] - f[..., 2]),
        ],
        axis=-1,
    ).astype(np.float32)


def from_lab(lab: Array) -> Array:
    """CIE L*a*b* as sRGB, within 0 to 1."""
    fy = (lab[..., 0] + 16) / 116
    f = np.stack(
        [lab[..., 1] / 500 + fy, fy, np.maximum(fy - lab[..., 2] / 200, 0)],
        axis=-1,
    )
    xyz = (
        np.where(f > np.float32(6 / 29), f**3, (f - _LAB_START) / _LAB_SLOPE)
        * _WHITE
    )
    linear = xyz @ np.linalg.inv(_RGB_TO_XYZ).astype(np.float32).T
    rgb = np.where(
        linear > np.float32(0.0031308),
        np.float32(1.055)
        * np.maximum(linear, np.float32(0.0031308)) ** np.float32(1 / 2.4)
        - np.float32(0.055),
        np.float32(12.92) * linear,
    )
    return np.clip(rgb, 0, 1).astype(np.float32)


# The colour spaces Image Color Match works in, each there and back. The
# pack's LUV is left out.
COLOR_SPACES: dict[str, tuple[Callable, Callable]] = {
    "LAB": (to_lab, from_lab),
    "YCbCr": _linear(_YCBCR, _HALF),
    "RGB": (lambda rgb: rgb, lambda rgb: rgb),
    "YUV": _linear(_YUV, _NONE),
    "XYZ": _linear(_RGB_TO_XYZ, _NONE),
}


def _spread(
    parts: Iterable[tuple[Array, Array | None]],
    *,
    weighted: bool = False,
    sample: bool = True,
) -> tuple[Array, Array]:
    """Each channel's mean and spread over the strips of a picture.

    Summed in 64 bits about the first strip's mean, in one pass, so a
    flat picture has no spread at all. Unweighted, the spread is the
    sample's (n − 1), as torch's `std`, or the population's. Weighted, it
    is the pack's: the mean of the weighted values, and their spread about
    it within the weights.

    Args:
        parts: Each strip's values, with a weight per pixel or None.
        weighted: The strips have weights.
        sample: Unweighted, the spread is the sample's.

    Returns:
        The means and spreads, as 32-bit floats.
    """
    count = total = 0.0
    shift = np.zeros(3, np.float32)
    sums, firsts, seconds = np.zeros(3), np.zeros(3), np.zeros(3)
    started = False

    def summed(values: Array) -> Array:
        return np.add.reduce(values, 0, dtype=np.float64)

    for values, weight in parts:
        pixels = values.reshape(-1, 3)
        each = np.float32(1)
        if weight is not None:
            each = weight.reshape(-1, 1).astype(np.float32)
        given = pixels * each if weighted else pixels
        if not started and len(given):
            shift = (summed(given) / len(given)).astype(np.float32)
            started = True
        apart = given - shift
        count += len(pixels)
        total += (
            float(np.sum(each, dtype=np.float64)) if weighted else len(given)
        )
        sums += summed(given)
        firsts += summed(apart * each)
        seconds += summed(apart * apart * each)
    with np.errstate(invalid="ignore", divide="ignore"):
        if weighted:
            mean = np.nan_to_num(sums / max(total, 1e-6))
        else:
            mean = sums / count
        off = mean - shift
        squares = np.maximum(seconds - 2 * off * firsts + off**2 * total, 0)
        if weighted:
            spread = np.sqrt(np.nan_to_num(squares / max(total, 1e-6)))
        else:
            spread = np.sqrt(squares / (count - 1 if sample else count))
    return mean.astype(np.float32), spread.astype(np.float32)


def _converted(eight: Array, there: Callable[[Array], Array]) -> Array:
    """An 8-bit picture's floats in a colour space, made by strips."""
    values = np.empty(eight.shape, np.float32)
    for rows in _strips(*eight.shape[:2]):
        values[rows] = there(_floats(eight[rows]))
    return values


def _matched(
    values: Array,
    moments: tuple[Array, Array],
    ideal: tuple[Array, Array],
    mix: Callable[[Array, Array], Array],
) -> Array:
    """Floats moved to an ideal mean and spread, by strips, as 8 bits.

    Args:
        values: The picture's floats, in a colour space.
        moments: Their means and spreads.
        ideal: The means and spreads to move them to.
        mix: The colour each pixel becomes, from its matched floats and
            its own, back in RGB.
    """
    (mean, spread), (ideal_mean, ideal_spread) = moments, ideal
    out = np.empty(values.shape, np.uint8)
    for rows in _strips(*values.shape[:2]):
        part = values[rows]
        with np.errstate(invalid="ignore", divide="ignore"):
            standard = np.nan_to_num((part - mean) / spread)
        out[rows] = _rounded(mix(standard * ideal_spread + ideal_mean, part))
    return out


def image_color_match(
    picture: Image.Image,
    reference: Image.Image,
    color_space: str,
    factor: float,
    reference_mask: Image.Image | None,
) -> Image.Image:
    """Image Color Match: a picture given another's colours.

    In a colour space, each channel is moved to the reference's mean and
    spread (within its mask, where given, cut at half and stretched to
    the reference from the centre), then `factor` of the way from the
    picture. The picture is held once in floats, the reference read by
    strips.
    """
    there, back = COLOR_SPACES[color_space]
    ideal = np.asarray(reference)
    weight = None
    if reference_mask is not None:
        weight = (_floats(reference_mask) > _HALF_WAY).astype(np.float32)
        if weight.shape != ideal.shape[:2]:
            weight = ops.resized(
                weight, reference.width, reference.height, "bicubic", crop=True
            )
    ideal_mean, ideal_spread = _spread(
        (
            (
                there(_floats(ideal[rows])),
                None if weight is None else weight[rows],
            )
            for rows in _strips(*ideal.shape[:2])
        ),
        weighted=weight is not None,
    )
    values = _converted(np.asarray(picture), there)
    moments = _spread(
        (values[rows], None) for rows in _strips(*values.shape[:2])
    )
    kept, moved = np.float32(1 - factor), np.float32(factor)
    return Image.fromarray(
        _matched(
            values,
            moments,
            (ideal_mean, np.nan_to_num(ideal_spread)),
            lambda matched, part: back(moved * matched + kept * part),
        )
    )


def contrast_adaptive_sharpening(
    picture: Image.Image, amount: float
) -> Image.Image:
    """Image Contrast Adaptive Sharpening: AMD's CAS, edges outside black.

    Each pixel is sharpened against its four neighbours, less where the
    contrast of its 3 × 3 neighbourhood is already high; `amount` from 0
    to 1 sharpens more.
    """
    eight = np.pad(np.asarray(picture), ((1, 1), (1, 1), (0, 0)))
    width = picture.width
    out = np.empty((picture.height, width, 3), np.uint8)
    # By strips of rows, so each step's floats stay small.
    for top in range(0, picture.height, _ROWS):
        height = min(_ROWS, picture.height - top)
        values = _floats(eight[top : top + height + 2])

        def at(row: int, col: int, values=values, height=height) -> Array:
            return values[row : row + height, col : col + width]

        cross = [at(0, 1), at(1, 0), at(1, 1), at(1, 2), at(2, 1)]
        corners = [at(0, 0), at(0, 2), at(2, 0), at(2, 2)]
        low = functools.reduce(np.minimum, cross)
        low += functools.reduce(np.minimum, corners)
        high = functools.reduce(np.maximum, cross)
        high += functools.reduce(np.maximum, corners)
        strength = np.sqrt(
            np.minimum(low, 2 - high) / (high + np.float32(1e-5))
        )
        weight = -strength * np.float32(amount * (1 / 5 - 1 / 8) + 1 / 8)
        neighbours = at(0, 1) + at(1, 0) + at(1, 2) + at(2, 1)
        sharpened = (neighbours * weight + at(1, 1)) / (1 + 4 * weight)
        out[top : top + height] = np.asarray(_picture(sharpened))
    return Image.fromarray(out)


def gaussian_blur(values: Array, size: int) -> Array:
    """Floats blurred as torchvision's `gaussian_blur` with a kernel size.

    An even size takes the odd one above it, as the pack does; its sigma
    is torchvision's for the size. Past the edges the values are mirrored.
    """
    if size <= 1:
        return values
    size += 1 - size % 2
    sigma = 0.3 * ((size - 1) * 0.5 - 1) + 0.8
    half = size // 2
    taps = np.exp(-0.5 * (np.linspace(-half, half, size) / sigma) ** 2)
    taps = (taps / taps.sum()).astype(np.float32)
    for axis in (0, 1):
        moved = np.moveaxis(values, axis, 0)
        padded = np.pad(moved, [(half, half), (0, 0)], mode="reflect")
        blurred = (_by_taps if size <= _FEW_TAPS else _by_spectrum)(
            padded, taps, moved.shape[0]
        )
        values = np.moveaxis(blurred, 0, axis)
    return values


def _by_taps(padded: Array, taps: Array, length: int) -> Array:
    """Symmetric taps along the first axis, one at a time."""
    blurred = np.zeros((length, *padded.shape[1:]), np.float32)
    for tap, weight in enumerate(taps):
        blurred += weight * padded[tap : tap + length]
    return blurred


def _by_spectrum(padded: Array, taps: Array, length: int) -> Array:
    """The same, through the Fourier transform: as fast for any size.

    It differs from tap by tap only in rounding. Columns go a block at a
    time, so its complex values stay small.
    """
    reach = padded.shape[0] + len(taps) - 1
    kernel = np.fft.rfft(taps.astype(np.float64), reach)[:, None]
    blurred = np.empty((length, padded.shape[1]), np.float32)
    start = len(taps) - 1
    for column in range(0, padded.shape[1], _BLOCK):
        block = padded[:, column : column + _BLOCK]
        spread = np.fft.irfft(
            np.fft.rfft(block, reach, axis=0) * kernel, reach, axis=0
        )
        blurred[:, column : column + _BLOCK] = spread[start : start + length]
    return blurred


def _extreme(values: Array, size: int, largest: bool) -> Array:
    """A grey dilation (largest) or erosion of a square, as scipy's.

    Each pixel becomes the most or least of the `size` × `size` square
    around it; for an even size, the square reaches one further back for
    an erosion and one further on for a dilation. Past the edges counts
    for nothing.
    """
    if size <= 1:
        return values
    after = size // 2 if largest else size - 1 - size // 2
    before = size - 1 - after
    op = np.maximum if largest else np.minimum
    neutral = -np.inf if largest else np.inf
    for axis in (0, 1):
        moved = np.moveaxis(values, axis, 0)
        length = moved.shape[0]
        window = np.pad(
            moved,
            [(before, after)] + [(0, 0)] * (moved.ndim - 1),
            constant_values=neutral,
        )
        span = 1
        # Windows of 1, 2, 4… doubled until the next would be too long.
        while span * 2 <= size:
            window = op(window[:-span], window[span:])
            span *= 2
        rest = size - span
        values = np.moveaxis(
            op(window[:length], window[rest : rest + length]), 0, axis
        )
    return values


def mask_fix(  # noqa: PLR0913, PLR0917 (each is one of the node's inputs)
    mask: Image.Image,
    erode_dilate: int,
    fill_holes: int,
    remove_isolated_pixels: int,
    smooth: int,
    blur: int,
) -> Image.Image:
    """Mask Fix: a mask grown or shrunk, closed, opened, smoothed, blurred.

    In that order, each when over 0: grown by a square of `erode_dilate`
    (shrunk when negative), its holes up to `fill_holes` closed, specks
    up to `remove_isolated_pixels` opened away, cut at half and blurred by
    `smooth`, and blurred by `blur`.
    """
    values = _floats(mask)
    if erode_dilate:
        values = _extreme(values, abs(erode_dilate), erode_dilate > 0)
    if fill_holes:
        values = _extreme(_extreme(values, fill_holes, True), fill_holes, False)
    if remove_isolated_pixels:
        size = remove_isolated_pixels
        values = _extreme(_extreme(values, size, False), size, True)
    if smooth:
        cut = (values > _HALF_WAY).astype(np.float32)
        values = gaussian_blur(cut, smooth)
    if blur:
        values = gaussian_blur(values, blur)
    return _picture(values)


def mask_blur(mask: Image.Image, amount: int) -> Image.Image:
    """Mask Blur: a mask blurred by a kernel of `amount`."""
    return _picture(gaussian_blur(_floats(mask), amount)) if amount else mask


def bounding_box(values: Array, padding: int) -> Box | None:
    """Mask Bounding Box's box: around every pixel above 0, padded.

    None when there is none.
    """
    rows = np.flatnonzero(values.any(axis=1))
    cols = np.flatnonzero(values.any(axis=0))
    if not rows.size:
        return None
    height, width = values.shape
    return (
        max(int(cols[0]) - padding, 0),
        max(int(rows[0]) - padding, 0),
        min(int(cols[-1]) + 1 + padding, width),
        min(int(rows[-1]) + 1 + padding, height),
    )


def mask_bounding_box(
    mask: Image.Image, padding: int, blur: int, picture: Image.Image | None
) -> tuple[Image.Image, Image.Image, Box] | None:
    """Mask Bounding Box: the part of a mask, and a picture, it covers.

    The mask is blurred first, which widens it; the picture, the mask's
    own if not given, is stretched to the mask from the centre first.
    None when the mask covers nothing.
    """
    values = gaussian_blur(_floats(mask), blur) if blur else _floats(mask)
    box = bounding_box(values, padding)
    if box is None:
        return None
    if picture is None:
        picture = mask.convert("RGB")
    elif picture.size != mask.size:
        picture = _picture(
            ops.resized(
                _floats(picture), mask.width, mask.height, "bicubic", crop=True
            )
        )
    left, top, right, bottom = box
    return _picture(values[top:bottom, left:right]), picture.crop(box), box


def mask_from_color(
    picture: Image.Image, color: tuple[int, int, int], threshold: int
) -> Image.Image:
    """Mask From Color: white where each channel is within `threshold`."""
    values = np.asarray(picture, np.int16)
    target = np.array(color, np.int16)
    low = np.maximum(target - threshold, 0)
    high = np.minimum(target + threshold, 255)
    inside = ((values >= low) & (values <= high)).all(axis=-1)
    return Image.fromarray(inside.astype(np.uint8) * 255)


# ComfyUI-Custom-Scripts.


def constrain_plan(
    size: tuple[int, int],
    largest: tuple[int, int],
    smallest: tuple[int, int],
    crop: bool,
) -> tuple[tuple[int, int], Box | None] | None:
    """How Constrain Image sizes a picture: within bounds, in proportion.

    Each side is first held between its smallest and largest. If the
    held box is wider than the picture, its width follows the height in
    the picture's proportion, else its height follows the width; rounded
    down, and at least the smallest. With `crop`, the side that led then
    follows back in proportion (so a smallest side can make the picture
    larger than the largest), and what is past the largest is cut from
    the centre.

    Returns:
        The size it is resized to and the part then kept, if cut; None
        when a side would be 0.
    """
    width, height = size
    aspect = width / height
    wide = min(max(width, smallest[0]), largest[0])
    high = min(max(height, smallest[1]), largest[1])
    if not high:
        return None
    if wide / high > aspect:
        wide = max(int(high * aspect), smallest[0])
        if crop and wide:
            high = int(height / (width / wide))
    else:
        high = max(int(wide / aspect), smallest[1])
        if crop and high:
            wide = int(width / (height / high))
    if not wide or not high:
        return None
    if not (crop and (wide > largest[0] or high > largest[1])):
        return (wide, high), None
    left = max((wide - largest[0]) // 2, 0)
    top = max((high - largest[1]) // 2, 0)
    right = left + min(wide, largest[0])
    return (wide, high), (left, top, right, top + min(high, largest[1]))


def constrain(
    picture: Image.Image, size: tuple[int, int], box: Box | None
) -> Image.Image:
    """Constrain Image: a picture resized by Lanczos, then cut if planned."""
    made = picture.resize(size, Image.Resampling.LANCZOS)
    return made.crop(box) if box else made


# WAS Node Suite.


def image_levels(
    picture: Image.Image, black: float, mid: float, white: float
) -> Image.Image:
    """Image Levels Adjustment: black and white points, and a midtone.

    Values from `black` to `white` are stretched to 0 to 255, and a gamma
    takes `mid` to the middle grey (none when `mid` is at or below black),
    each value then cut to a whole number, as the pack does. White must
    be above black, and mid below white.
    """
    values = np.maximum(np.asarray(picture, np.float32), black)
    stretched = np.clip((values - black) * (255 / (white - black)), 0, 255)
    gamma = 1.0
    if mid > black:
        gamma = math.log(0.5) / math.log((mid - black) / (white - black))
    adjusted = np.power(stretched / 255, gamma) * 255
    return Image.fromarray(adjusted.astype(np.uint8))


def blurred(picture: Image.Image, passes: int) -> Image.Image:
    """Pillow's 5 × 5 BLUR, `passes` times, by strips on threads.

    Each strip is blurred with the rows each pass reaches past it, two,
    which are then cut off: what is kept is the same, pixel for pixel, as
    the whole picture blurred, and Pillow lets the strips go at once.
    """
    reach = 2 * passes
    boxes = [
        (top, min(top + _BLUR_ROWS, picture.height))
        for top in range(0, picture.height, _BLUR_ROWS)
    ]

    def strip(box: tuple[int, int]) -> Image.Image:
        top, bottom = box
        start = max(0, top - reach)
        stop = min(picture.height, bottom + reach)
        part = picture.crop((0, start, picture.width, stop))
        for _ in range(passes):
            part = part.filter(ImageFilter.BLUR)
        return part.crop((0, top - start, picture.width, bottom - start))

    workers = min(len(boxes), os.cpu_count() or 1, _BLUR_THREADS)
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        parts = list(pool.map(strip, boxes))
    out = Image.new(picture.mode, picture.size)
    for (top, _), part in zip(boxes, parts, strict=True):
        out.paste(part, (0, top))
    return out


def image_filters(  # noqa: PLR0913, PLR0917 (each is one of the node's inputs)
    picture: Image.Image,
    brightness: float,
    contrast: float,
    saturation: float,
    sharpness: float,
    blur: int,
    gaussian_blur: float,
    edge_enhance: float,
    detail_enhance: bool,
) -> Image.Image:
    """Image Filter Adjustments: the pack's filters, in its order.

    Brightness is added and contrast multiplied, each held within 0 to 1;
    then with Pillow, each only when it changes something: colour
    saturation and sharpness enhanced, `blur` passes of a 3 × 3 blur, a
    Gaussian blur, edges enhanced and laid over by `edge_enhance`, and
    detail enhanced.
    """
    values = _floats(picture)
    if brightness:
        values = np.clip(values + np.float32(brightness), 0, 1)
    if contrast != 1:
        values = np.clip(values * np.float32(contrast), 0, 1)
    steps: list[Callable[[Image.Image], Image.Image]] = []
    if saturation != 1:
        steps.append(lambda each: ImageEnhance.Color(each).enhance(saturation))
    if sharpness != 1:
        steps.append(
            lambda each: ImageEnhance.Sharpness(each).enhance(sharpness)
        )
    if blur:
        steps.append(lambda each: blurred(each, blur))
    if gaussian_blur > 0:
        steps.append(
            lambda each: each.filter(ImageFilter.GaussianBlur(gaussian_blur))
        )
    if edge_enhance > 0:

        def edges(each: Image.Image) -> Image.Image:
            shown = Image.new("L", each.size, round(edge_enhance * 255))
            enhanced = each.filter(ImageFilter.EDGE_ENHANCE_MORE)
            return Image.composite(enhanced, each, shown)

        steps.append(edges)
    if detail_enhance:
        steps.append(lambda each: each.filter(ImageFilter.DETAIL))
    if not steps:
        return _picture(values)
    out = _eight(values)
    for step in steps:
        out = step(out)
    return out


# ComfyUI-KJNodes.


def _run_ids(open_: Array) -> Array:
    """A number for each run of open pixels along rows; 0 where closed."""
    flat = open_.ravel()
    starts = flat.copy()
    starts[1:] &= ~flat[:-1]
    # A row starts a run of its own.
    starts.reshape(open_.shape)[:, 0] = open_[:, 0]
    return np.where(flat, np.cumsum(starts), 0).reshape(open_.shape)


def fill_holes(mask: Array) -> Array:
    """The pixels above 0, and the holes they close, as a boolean mask.

    A hole is what of the rest is not connected to the edge, side to side
    or up and down, as scipy's `binary_fill_holes`. The open runs along
    rows are joined where they touch up and down, and those on the edge
    to the outside (run 0), by union–find: each round hooks one root to
    the lesser and then flattens every path, so the work grows with the
    pixels however winding the open part is.
    """
    open_ = mask <= 0
    runs = _run_ids(open_)
    up, down = runs[:-1].ravel(), runs[1:].ravel()
    both = (up > 0) & (down > 0)
    first, second = up[both], down[both]
    # A pair of runs touches along many columns: one edge is enough.
    new = np.ones(first.size, bool)
    new[1:] = (first[1:] != first[:-1]) | (second[1:] != second[:-1])
    edge = np.concatenate([runs[0], runs[-1], runs[:, 0], runs[:, -1]])
    edge = edge[edge > 0]
    first = np.concatenate([first[new], edge])
    second = np.concatenate([second[new], np.zeros_like(edge)])
    root = np.arange(int(runs.max()) + 1)
    while True:
        one, other = root[first], root[second]
        apart = one != other
        if not apart.any():
            return ~(open_ & (root[runs] == 0))
        np.minimum.at(
            root, np.maximum(one, other)[apart], np.minimum(one, other)[apart]
        )
        while not np.array_equal(grand := root[root], root):
            root = grand


def grow_mask_with_blur(
    grown: Image.Image, flip: bool, fill: bool, blur_radius: float
) -> tuple[Image.Image, Image.Image]:
    """Grow Mask With Blur's last steps: flipped, holes filled, blurred.

    The mask comes grown already (shrunk, when it is to be flipped).
    Filling makes it black and white first, as the pack does; the blur is
    Pillow's Gaussian.

    Returns:
        The mask, and its inverse.
    """
    if flip:
        grown = ImageOps.invert(grown)
    if fill:
        filled = fill_holes(np.asarray(grown))
        grown = Image.fromarray(filled.astype(np.uint8) * 255)
    if blur_radius:
        grown = grown.filter(ImageFilter.GaussianBlur(blur_radius))
    return grown, ImageOps.invert(grown)


def _histograms(eight: Array) -> Array:
    """How many pixels of an 8-bit picture have each level, by channel."""
    return np.stack(
        [np.bincount(eight[..., c].ravel(), minlength=256) for c in range(3)]
    )


def _quantiles(counts: Array) -> tuple[Array, Array]:
    """The levels a channel has, and the share of it at or below each."""
    kept = counts > 0
    return _LEVELS[kept], np.cumsum(counts[kept]) / counts.sum()


def _level_matches(histograms: Array, ideal: Array) -> Array:
    """Histogram matching of 8-bit channels, as a table of their levels.

    Each level moves to the reference's value at the same quantile, the
    share of the channel at or below it. Counted by level, it is the same
    as counting each distinct value of the picture's floats.
    """
    table = np.zeros((3, 256))
    for c in range(3):
        levels, quantiles = _quantiles(histograms[c])
        ideal_levels, ideal_quantiles = _quantiles(ideal[c])
        table[c, histograms[c] > 0] = np.interp(
            quantiles, ideal_quantiles, ideal_levels
        )
    return table


def _root(matrix: Array, power: float) -> Array:
    """A symmetric matrix to a power, its negative eigenvalues as 0.

    To a negative power, a direction with no spread stays 0 rather than
    growing without bound: a flat picture would otherwise turn its
    rounding into colours.
    """
    values, vectors = np.linalg.eigh(matrix)
    values = np.maximum(values, 0) + np.finfo(np.float64).eps
    if power < 0:
        flat = values < _NO_SPREAD
        values = np.where(flat, 0, np.where(flat, 1, values) ** power)
    else:
        values = values**power
    return (vectors * values) @ vectors.T


def _through(eight: Array, table: Array) -> Array:
    """8-bit pixels as floats, each channel's levels read in its table."""
    return np.stack(
        [table[c][eight[..., c]] for c in range(3)], axis=-1
    ).reshape(-1, 3)


def _moments(
    eight: Array, table: Array, histograms: Array
) -> tuple[Array, Array]:
    """The mean and covariance of an 8-bit picture's colours.

    Each channel is read through its table of levels. The mean is the
    histograms'; the covariance is summed about it by strips. A single
    pixel has none, as it has no spread: a colour with no spread maps
    every colour to the other's mean.
    """
    count = eight.shape[0] * eight.shape[1]
    mean = (histograms * table).sum(1) / count
    covariance = np.zeros((3, 3))
    if count < 2:  # noqa: PLR2004 (a spread needs two)
        return mean, covariance
    for rows in _strips(*eight.shape[:2]):
        apart = _through(eight[rows], table) - mean
        covariance += apart.T @ apart
    return mean, covariance / (count - 1)


def _transfer(mine: Array, theirs: Array) -> Array:
    """Pitié's Monge–Kantorovich linear map from one covariance to another.

    T = Σ^-½ (Σ^½ Σr Σ^½)^½ Σ^-½, the linear map that takes one Gaussian
    to the other moving its colours the least, about the means.
    """
    half = _root(mine, 0.5)
    inverse = _root(mine, -0.5)
    return inverse @ _root(half @ theirs @ half, 0.5) @ inverse


def _reinhard_lab(eight: Array, ideal: Array, strength: float) -> Array:
    """Each L*a*b* channel moved to the reference's mean and spread."""
    lab = _converted(eight, to_lab)
    mean, spread = _spread(
        ((lab[rows], None) for rows in _strips(*lab.shape[:2])), sample=False
    )
    ideal_mean, ideal_spread = _spread(
        (
            (to_lab(_floats(ideal[rows])), None)
            for rows in _strips(*ideal.shape[:2])
        ),
        sample=False,
    )
    ratio = ideal_spread / np.maximum(spread, np.float32(1e-6))
    out = np.empty(eight.shape, np.uint8)
    for rows in _strips(*eight.shape[:2]):
        moved = (lab[rows] - mean) * ratio + ideal_mean
        values = _floats(eight[rows])
        matched = from_lab(moved.astype(np.float32))
        out[rows] = _rounded(values + strength * (matched - values))
    return out


# Color Match V2's methods this Lab does.
COLOR_MATCHES = ("mkl", "hm", "hm-mkl-hm", "reinhard_lab_gpu")
ColorMatchMethod = Literal["mkl", "hm", "hm-mkl-hm", "reinhard_lab_gpu"]


def color_match(
    target: Image.Image,
    reference: Image.Image,
    method: ColorMatchMethod,
    strength: float,
) -> Image.Image:
    """Color Match V2: a picture given another's colours, by a method.

    `strength` goes from the picture (0) to the match (1), and past it.
    Monge–Kantorovich (`mkl`) moves the colours by the linear map between
    the two pictures' covariances, about their means; histogram matching
    (`hm`) moves each channel's levels to the reference's at the same
    quantile; `hm-mkl-hm` does one, then the other, then the first again.
    It goes by strips of rows and by 8-bit levels, so a 16 MP picture
    never has all its floats at once.
    """
    if not strength:
        return target.copy()
    eight, ideal = np.asarray(target), np.asarray(reference)
    if method == "reinhard_lab_gpu":
        return Image.fromarray(_reinhard_lab(eight, ideal, strength))
    histograms, ideal_histograms = _histograms(eight), _histograms(ideal)
    plain = np.broadcast_to(_LEVELS.astype(np.float64), (3, 256))
    table = plain
    if method != "mkl":
        table = _level_matches(histograms, ideal_histograms)
    if method == "hm":
        # Each channel's levels as matched: no channel takes from another.
        parts = np.zeros((3, 3, 256))
        parts[[0, 1, 2], [0, 1, 2]] = table
        ideal_mean = np.zeros(3)
    else:
        mean, mine = _moments(eight, table, histograms)
        ideal_mean, theirs = _moments(ideal, plain, ideal_histograms)
        transfer = _transfer(mine, theirs)
        # (x − mean) T: each channel is a sum of each level's share in it.
        parts = (table - mean[:, None])[None] * transfer.T[:, :, None]

    def channel(part: Array, c: int) -> Array:
        """Channel `c` of the colours a strip of 8-bit pixels maps to."""
        took = [parts[c, each][part[..., each]] for each in range(3)]
        return (took[0] + took[1] + took[2] + ideal_mean[c]).ravel()

    if method == "hm-mkl-hm":
        return Image.fromarray(
            _matched_by_rank(eight, channel, ideal_histograms, strength)
        )
    out = np.empty(eight.shape, np.uint8)
    for rows in _strips(*eight.shape[:2]):
        part = eight[rows]
        values = _floats(part)
        matched = np.stack([channel(part, c) for c in range(3)], axis=-1)
        mixed = values + strength * (matched.reshape(part.shape) - values)
        out[rows] = _rounded(mixed)
    return Image.fromarray(out)


def _matched_by_rank(
    eight: Array,
    channel: Callable[[Array, int], Array],
    ideal_histograms: Array,
    strength: float,
) -> Array:
    """A picture's colours histogram matched to a reference's, as 8 bits.

    Each channel in turn: its values, made by strips, are sorted, and
    each moves to the reference's value at its quantile, the share of the
    channel at or below it: one channel's floats at a time.

    Args:
        eight: The picture.
        channel: A channel of its colours for a strip of its 8-bit pixels.
        ideal_histograms: The reference's histograms.
        strength: How far from the picture to the match.
    """
    height, width = eight.shape[:2]
    strips = _strips(height, width)
    out = np.empty(eight.shape, np.uint8)
    for c in range(3):
        ordered = np.empty(height * width)
        for rows in strips:
            at = slice(rows.start * width, min(rows.stop, height) * width)
            ordered[at] = channel(eight[rows], c)
        ordered.sort()
        ideal_levels, ideal_quantiles = _quantiles(ideal_histograms[c])
        for rows in strips:
            given = channel(eight[rows], c)
            # Looked up in order, each search starts where the last ended.
            order = np.argsort(given)
            below = np.empty(given.size, np.int64)
            below[order] = np.searchsorted(ordered, given[order], "right")
            quantiles = below / ordered.size
            matched = np.interp(quantiles, ideal_quantiles, ideal_levels)
            values = _floats(eight[rows][..., c]).ravel()
            mixed = values + strength * (matched - values)
            out[rows][..., c] = _rounded(mixed).reshape(-1, width)
    return out


@dataclasses.dataclass(frozen=True)
class ConcatenatePlan:
    """Where Image Concatenate puts two pictures.

    Attributes:
        size: The second picture's size there.
        canvas: The whole picture's size.
        first: Where the first goes, its top-left corner.
        second: Where the second goes.
    """

    size: tuple[int, int]
    canvas: tuple[int, int]
    first: tuple[int, int]
    second: tuple[int, int]


def concatenate_plan(
    first: tuple[int, int],
    second: tuple[int, int],
    direction: str,
    match_image_size: bool,
) -> ConcatenatePlan:
    """How Image Concatenate lays the second picture beside the first.

    Matched, the second takes the first's height beside it (its width
    above or below), its proportion kept and rounded down. Each is
    centred across the other's side; the canvas is black.
    """
    across = direction in ("left", "right")
    width, height = second
    if match_image_size and across:
        width, height = int(first[1] * (second[0] / second[1])), first[1]
    elif match_image_size:
        width, height = first[0], int(first[0] / (second[0] / second[1]))
    if across:
        canvas = (first[0] + width, max(first[1], height))
        rows = ((canvas[1] - first[1]) // 2, (canvas[1] - height) // 2)
        cols = (0, first[0]) if direction == "right" else (width, 0)
    else:
        canvas = (max(first[0], width), first[1] + height)
        cols = ((canvas[0] - first[0]) // 2, (canvas[0] - width) // 2)
        rows = (0, first[1]) if direction == "down" else (height, 0)
    return ConcatenatePlan(
        (width, height), canvas, (cols[0], rows[0]), (cols[1], rows[1])
    )


def _antialiased(values: Array, size: int, axis: int) -> Array:
    """Values resampled along an axis as torch's antialiased bicubic.

    Each output is the weighted mean of the inputs under a cubic (a =
    −0.5) widened by the factor it shrinks by, so a smaller picture
    averages what it drops rather than skipping it.
    """
    moved = np.moveaxis(values, axis, 0)
    old = moved.shape[0]
    scale = old / size
    stretch = max(scale, 1.0)
    out = np.empty((size, *moved.shape[1:]), np.float32)
    for at in range(size):
        centre = (at + 0.5) * scale
        reach = _CUBIC_REACH * stretch
        first = max(int(centre - reach + 0.5), 0)
        last = min(int(centre + reach + 0.5), old)
        x = np.abs((np.arange(first, last) - centre + 0.5) / stretch)
        weights = np.where(
            x < 1,
            (1.5 * x - 2.5) * x * x + 1,
            np.where(x < _CUBIC_REACH, ((x - 5) * x + 8) * x * -0.5 + 2, 0),
        )
        weights /= weights.sum()
        out[at] = np.tensordot(weights, moved[first:last], axes=1)
    return np.moveaxis(out, 0, axis)


def concatenate(
    first: Image.Image, second: Image.Image, plan: ConcatenatePlan
) -> Image.Image:
    """Image Concatenate: two pictures side by side, as planned.

    A second picture of another size is resized bicubic, antialiased.
    """
    if second.size != plan.size:
        width, height = plan.size
        values = _antialiased(_floats(second), height, 0)
        second = _picture(_antialiased(values, width, 1))
    canvas = Image.new("RGB", plan.canvas)
    canvas.paste(first, plan.first)
    canvas.paste(second, plan.second)
    return canvas
