"""Tests of the node packs' steps on small pictures and masks."""

from collections.abc import Callable
import time
from typing import Any

import numpy as np
from PIL import Image
from PIL import ImageEnhance
from PIL import ImageFilter
import pytest

import pack_ops

_WHITE = 255
_MID = 127
# A sharpened edge's dark side is darker than this, its light side lighter.
_DARK = 60
_LIGHT = 160
# How far a matched picture's mean may be from its reference's, per channel.
_MEAN_OFF = 8
# Seconds a step on a large picture may take, loosely.
_QUICK = 5
# How far two ways of the same sum may differ, and an 8-bit blend.
_CLOSE = 1e-5
_ROUNDED = 2


def _grey(rows: list[list[int]]) -> Image.Image:
    return Image.fromarray(np.array(rows, np.uint8))


def _pixels(picture: Image.Image) -> list[list]:
    return np.asarray(picture).tolist()


def _square(size: int, at: slice) -> Image.Image:
    values = np.zeros((size, size), np.uint8)
    values[at, at] = 255
    return Image.fromarray(values)


@pytest.mark.parametrize(
    ("method", "condition", "size", "pads", "crop", "apply"),
    [
        ("stretch", "always", (512, 512), (0, 0, 0, 0), None, True),
        ("keep proportion", "always", (512, 256), (0, 0, 0, 0), None, True),
        ("pad", "always", (512, 256), (0, 128, 0, 128), None, True),
        (
            "fill / crop",
            "always",
            (1024, 512),
            (0, 0, 0, 0),
            (256, 0, 768, 512),
            True,
        ),
        (
            "keep proportion",
            "downscale if bigger",
            (512, 256),
            (0, 0, 0, 0),
            None,
            False,
        ),
        (
            "keep proportion",
            "upscale if smaller",
            (512, 256),
            (0, 0, 0, 0),
            None,
            True,
        ),
        ("stretch", "if smaller area", (512, 512), (0, 0, 0, 0), None, True),
        ("stretch", "if bigger area", (512, 512), (0, 0, 0, 0), None, False),
    ],
)
def test_image_resize_plans_each_method_and_condition(  # noqa: PLR0913, PLR0917 (one a parameter)
    method: str,
    condition: str,
    size: tuple[int, int],
    pads: tuple[int, int, int, int],
    crop: tuple[int, int, int, int] | None,
    apply: bool,
) -> None:
    plan = pack_ops.resize_plan((200, 100), (512, 512), method, condition, 0)

    assert (plan.size, plan.pads, plan.crop, plan.apply) == (
        size,
        pads,
        crop,
        apply,
    )


def test_image_resize_frees_a_side_left_at_zero() -> None:
    # Kept in proportion: 0 is the picture's own side, or as wide as the
    # other side lets it be when the picture is smaller than asked.
    free = pack_ops.resize_plan(
        (200, 100), (0, 400), "keep proportion", "always", 0
    )
    own = pack_ops.resize_plan(
        (200, 100), (0, 50), "keep proportion", "always", 0
    )
    stretched = pack_ops.resize_plan(
        (200, 100), (0, 50), "stretch", "always", 0
    )

    assert free.size == (800, 400)
    assert own.size == (100, 50)
    assert stretched.size == (200, 50)


def test_image_resize_cuts_to_a_multiple() -> None:
    plan = pack_ops.resize_plan((20, 10), (30, 13), "stretch", "always", 4)
    made = pack_ops.image_resize(Image.new("RGB", (20, 10)), plan, "nearest")

    # 30 and 13 are first taken down to 28 and 12.
    assert plan.size == (28, 12)
    assert made.size == (28, 12)
    # Not resized, it is still cut: 1 of 21 from the end, 2 of 10 one
    # from each side.
    ramp = np.arange(210, dtype=np.uint8).reshape(10, 21)
    kept = pack_ops.ResizePlan(False, (21, 10), multiple_of=4)
    cut = pack_ops.image_resize(Image.fromarray(ramp), kept, "nearest")
    assert cut.size == (20, 8)
    assert cut.getpixel((0, 0)) == ramp[1, 0]


def test_image_resize_samples_nearest_and_pads_black() -> None:
    picture = _grey([[0, 255], [100, 50]]).convert("RGB")
    plan = pack_ops.resize_plan((2, 2), (4, 8), "pad", "always", 0)
    made = pack_ops.image_resize(picture, plan, "nearest")

    grey = np.asarray(made)[..., 0].tolist()
    assert (
        grey
        == [[0] * 4] * 2
        + [
            [0, 0, 255, 255],
            [0, 0, 255, 255],
            [100, 100, 50, 50],
            [100, 100, 50, 50],
        ]
        + [[0] * 4] * 2
    )


@pytest.mark.parametrize(
    ("position", "offset", "box"),
    [
        ("top-left", (0, 0), (0, 0, 4, 4)),
        ("top-center", (0, 0), (3, 0, 7, 4)),
        ("right-center", (0, 0), (6, 3, 10, 7)),
        ("bottom-right", (0, 0), (6, 6, 10, 10)),
        ("center", (0, 0), (3, 3, 7, 7)),
        ("left-center", (2, -1), (2, 2, 6, 6)),
        # Moved off the picture: what is off is left out.
        ("bottom-right", (2, 0), (8, 6, 10, 10)),
        ("top-left", (-2, 0), (0, 0, 2, 4)),
        ("top-left", (20, 0), (20, 0, 10, 4)),
    ],
)
def test_image_crop_cuts_at_nine_places(
    position: str, offset: tuple[int, int], box: tuple[int, int, int, int]
) -> None:
    assert pack_ops.crop_box((10, 10), (4, 4), position, offset) == box


def test_image_crop_takes_at_most_the_picture() -> None:
    assert pack_ops.crop_box((10, 6), (256, 256), "center", (0, 0)) == (
        0,
        0,
        10,
        6,
    )


def test_image_flip_mirrors_along_each_axis() -> None:
    picture = _grey([[1, 2], [3, 4]])

    assert _pixels(pack_ops.image_flip(picture, "x")) == [[2, 1], [4, 3]]
    assert _pixels(pack_ops.image_flip(picture, "y")) == [[3, 4], [1, 2]]
    assert _pixels(pack_ops.image_flip(picture, "xy")) == [[4, 3], [2, 1]]


def test_image_composite_lays_a_source_through_its_mask() -> None:
    under = Image.new("RGB", (4, 3), (0, 0, 0))
    over = Image.new("RGB", (2, 2), (200, 100, 50))
    mask = _grey([[255, 0], [0, 255]])

    whole = pack_ops.image_composite(under, over, 1, 1, None)
    masked = pack_ops.image_composite(under, over, 1, 1, mask)
    # Off the top-left edge: only what is on the destination is laid.
    off = pack_ops.image_composite(under, over, -1, -1, None)
    beyond = pack_ops.image_composite(under, over, 9, 0, None)

    red = np.asarray(whole)[..., 0].tolist()
    assert red == [[0, 0, 0, 0], [0, 200, 200, 0], [0, 200, 200, 0]]
    assert np.asarray(masked)[..., 0].tolist() == [
        [0, 0, 0, 0],
        [0, 200, 0, 0],
        [0, 0, 200, 0],
    ]
    assert np.asarray(off)[..., 0].tolist() == [
        [200, 0, 0, 0],
        [0, 0, 0, 0],
        [0, 0, 0, 0],
    ]
    assert _pixels(beyond) == _pixels(under)


def test_image_composite_stretches_a_mask_of_another_size() -> None:
    under = Image.new("RGB", (4, 4))
    over = Image.new("RGB", (4, 4), (255, 255, 255))

    made = pack_ops.image_composite(
        under, over, 0, 0, Image.new("L", (2, 2), 255)
    )

    assert np.asarray(made).min() == _WHITE


@pytest.mark.parametrize("space", list(pack_ops.COLOR_SPACES))
def test_image_color_match_takes_on_the_reference(space: str) -> None:
    rng = np.random.default_rng(3)
    picture = Image.fromarray((rng.random((16, 16, 3)) * 120).astype(np.uint8))
    reference = Image.fromarray(
        (rng.random((12, 20, 3)) * 80 + 150).astype(np.uint8)
    )

    kept = pack_ops.image_color_match(picture, reference, space, 0, None)
    matched = pack_ops.image_color_match(picture, reference, space, 1, None)

    # Converted there and back exactly: a factor of 0 leaves it as it was.
    assert np.abs(np.asarray(kept, int) - np.asarray(picture, int)).max() <= 1
    means = np.asarray(matched, float).mean((0, 1))
    wanted = np.asarray(reference, float).mean((0, 1))
    assert np.abs(means - wanted).max() < _MEAN_OFF


def test_image_color_match_reads_the_reference_within_its_mask() -> None:
    picture = Image.new("RGB", (4, 4), (10, 10, 10))
    reference = Image.new("RGB", (4, 4), (0, 0, 0))
    reference.paste((200, 50, 0), (0, 0, 2, 4))
    left = Image.new("L", (4, 4), 0)
    left.paste(255, (0, 0, 2, 4))

    matched = pack_ops.image_color_match(picture, reference, "RGB", 1, left)

    assert matched.getpixel((3, 3)) == (200, 50, 0)


def test_contrast_adaptive_sharpening_keeps_flat_and_sharpens_edges() -> None:
    flat = Image.new("RGB", (6, 6), (90, 90, 90))
    edge = np.full((6, 6, 3), 60, np.uint8)
    edge[:, 3:] = 160

    kept = pack_ops.contrast_adaptive_sharpening(flat, 0.8)
    sharpened = pack_ops.contrast_adaptive_sharpening(Image.fromarray(edge), 1)

    # Inside a flat picture nothing changes; its edge meets black.
    assert (
        np.asarray(kept)[1:-1, 1:-1].tolist()
        == np.asarray(flat)[1:-1, 1:-1].tolist()
    )
    row = np.asarray(sharpened)[2, :, 0].tolist()
    assert row[2] < _DARK
    assert row[3] > _LIGHT


def test_a_gaussian_blur_keeps_what_it_spreads() -> None:
    values = np.zeros((9, 9), np.float32)
    values[4, 4] = 1

    blurred = pack_ops.gaussian_blur(values, 6)

    assert blurred.sum() == pytest.approx(1, abs=1e-5)
    assert blurred[4, 4] < 1
    assert blurred[4, 3] == pytest.approx(blurred[3, 4])
    assert pack_ops.gaussian_blur(values, 1) is values


def test_mask_fix_shrinks_closes_and_opens() -> None:
    square = _square(9, slice(2, 7))
    holed = np.asarray(_square(9, slice(2, 7))).copy()
    holed[4, 4] = 0
    speck = np.zeros((9, 9), np.uint8)
    speck[1, 1] = 255

    shrunk = pack_ops.mask_fix(square, -3, 0, 0, 0, 0)
    closed = pack_ops.mask_fix(Image.fromarray(holed), 0, 3, 0, 0, 0)
    opened = pack_ops.mask_fix(Image.fromarray(speck), 0, 0, 2, 0, 0)

    assert (
        np.asarray(shrunk).tolist()
        == np.asarray(_square(9, slice(3, 6))).tolist()
    )
    assert np.asarray(closed)[4, 4] == _WHITE
    assert np.asarray(opened).max() == 0


def test_mask_fix_grows_an_even_square_one_further_on() -> None:
    dot = np.zeros((5, 5), np.uint8)
    dot[2, 2] = 255

    grown = np.asarray(pack_ops.mask_fix(Image.fromarray(dot), 2, 0, 0, 0, 0))

    assert np.argwhere(grown).tolist() == [[1, 1], [1, 2], [2, 1], [2, 2]]


def test_mask_bounding_box_finds_and_pads_the_box() -> None:
    mask = Image.new("L", (10, 8))
    mask.paste(255, (3, 2, 6, 5))
    picture = Image.new("RGB", (10, 8), (9, 9, 9))

    cut, part, box = pack_ops.mask_bounding_box(mask, 1, 0, picture)

    assert box == (2, 1, 7, 6)
    assert cut.size == part.size == (5, 5)
    assert part.getpixel((0, 0)) == (9, 9, 9)
    assert (
        pack_ops.mask_bounding_box(Image.new("L", (4, 4)), 0, 0, None) is None
    )
    _, shown, _ = pack_ops.mask_bounding_box(mask, 0, 0, None)
    assert shown.mode == "RGB"
    assert shown.getpixel((0, 0)) == (255, 255, 255)


def test_mask_from_color_takes_a_colour_give_or_take() -> None:
    picture = Image.fromarray(
        np.array([[[250, 10, 10], [240, 10, 10], [250, 30, 10]]], np.uint8)
    )

    exact = pack_ops.mask_from_color(picture, (250, 10, 10), 0)
    near = pack_ops.mask_from_color(picture, (250, 10, 10), 10)

    assert _pixels(exact) == [[255, 0, 0]]
    assert _pixels(near) == [[255, 255, 0]]


@pytest.mark.parametrize(
    ("size", "largest", "smallest", "crop", "plan"),
    [
        ((2000, 1000), (1024, 1024), (0, 0), False, ((1024, 512), None)),
        ((500, 400), (1024, 1024), (0, 0), False, ((500, 400), None)),
        # As the pack, a smallest side is kept out of proportion.
        ((100, 50), (1024, 1024), (300, 0), False, ((300, 50), None)),
        # A smallest side makes the other larger than its largest: cropped.
        (
            (100, 50),
            (1024, 200),
            (0, 400),
            True,
            ((800, 400), (0, 100, 800, 300)),
        ),
        ((100, 50), (1024, 200), (0, 400), False, ((100, 400), None)),
        ((10, 1000), (1024, 1024), (0, 0), False, ((10, 1000), None)),
        ((1, 10000), (1024, 1024), (0, 0), False, None),
    ],
)  # fmt: skip
def test_constrain_image_holds_a_picture_within_bounds(
    size: tuple[int, int],
    largest: tuple[int, int],
    smallest: tuple[int, int],
    crop: bool,
    plan: tuple | None,
) -> None:
    assert pack_ops.constrain_plan(size, largest, smallest, crop) == plan


def test_image_levels_sets_black_white_and_mid() -> None:
    picture = _grey([[0, 50, 125, 200, 255]])

    made = pack_ops.image_levels(picture, 50, 125, 200)
    same = pack_ops.image_levels(picture, 0, 127.5, 255)

    assert _pixels(made)[0][:2] == [0, 0]
    assert _pixels(made)[0][3:] == [255, 255]
    assert abs(_pixels(made)[0][2] - _MID) <= 1
    # Each value is cut to a whole number, as the pack does.
    assert np.abs(np.asarray(same, int) - np.asarray(picture, int)).max() <= 1


def test_image_filters_change_nothing_by_default() -> None:
    picture = Image.fromarray(
        (np.random.default_rng(5).random((8, 8, 3)) * 255).astype(np.uint8)
    )

    kept = pack_ops.image_filters(picture, 0, 1, 1, 1, 0, 0, 0, False)
    lit = pack_ops.image_filters(
        Image.new("RGB", (2, 2)), 0.5, 1, 1, 1, 0, 0, 0, False
    )
    grey = pack_ops.image_filters(picture, 0, 1, 0, 1, 0, 0, 0, False)

    assert _pixels(kept) == _pixels(picture)
    assert lit.getpixel((0, 0)) == (128, 128, 128)
    assert all(len(set(pixel)) == 1 for row in _pixels(grey) for pixel in row)


_NOISE = Image.fromarray(
    np.random.default_rng(6).integers(0, 256, (24, 20, 3), dtype=np.uint8)
)


@pytest.mark.parametrize(
    ("setting", "as_the_pack"),
    [
        ("sharpness", lambda p: ImageEnhance.Sharpness(p).enhance(3)),
        ("blur", lambda p: p.filter(ImageFilter.BLUR).filter(ImageFilter.BLUR)),
        ("gaussian_blur", lambda p: p.filter(ImageFilter.GaussianBlur(1.5))),
        (
            "edge_enhance",
            lambda p: Image.blend(
                p, p.filter(ImageFilter.EDGE_ENHANCE_MORE), 1
            ),
        ),
        ("detail_enhance", lambda p: p.filter(ImageFilter.DETAIL)),
    ],
)
def test_image_filters_apply_pillows_filters(
    setting: str, as_the_pack: Callable[[Image.Image], Image.Image]
) -> None:
    settings: dict[str, Any] = {
        "brightness": 0,
        "contrast": 1,
        "saturation": 1,
        "sharpness": 1,
        "blur": 0,
        "gaussian_blur": 0,
        "edge_enhance": 0,
        "detail_enhance": False,
    }
    settings[setting] = {
        "sharpness": 3,
        "blur": 2,
        "gaussian_blur": 1.5,
        "edge_enhance": 1,
        "detail_enhance": True,
    }[setting]

    made = pack_ops.image_filters(_NOISE, **settings)

    assert _pixels(made) == _pixels(as_the_pack(_NOISE))
    assert _pixels(made) != _pixels(_NOISE)


def test_edges_enhanced_partly_are_laid_over_the_picture() -> None:
    made = pack_ops.image_filters(_NOISE, 0, 1, 1, 1, 0, 0, 0.5, False)
    enhanced = np.asarray(_NOISE.filter(ImageFilter.EDGE_ENHANCE_MORE), int)

    between = np.abs(np.asarray(made, int) * 2 - enhanced - np.asarray(_NOISE))
    assert between.max() <= _ROUNDED


def test_sharpening_by_strips_is_the_same_as_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = Image.fromarray(
        np.random.default_rng(7).integers(0, 256, (300, 40, 3), np.uint8)
    )
    strips = pack_ops.contrast_adaptive_sharpening(picture, 0.6)
    monkeypatch.setattr(pack_ops, "_ROWS", 1000)

    whole = pack_ops.contrast_adaptive_sharpening(picture, 0.6)

    assert _pixels(strips) == _pixels(whole)


def test_a_wide_blur_by_its_spectrum_is_the_same_as_tap_by_tap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = np.random.default_rng(8).random((90, 700)).astype(np.float32)
    spectrum = pack_ops.gaussian_blur(values, 41)
    monkeypatch.setattr(pack_ops, "_FEW_TAPS", 100)

    taps = pack_ops.gaussian_blur(values, 41)

    assert np.abs(spectrum - taps).max() < _CLOSE


def test_holes_are_filled_and_the_outside_is_not() -> None:
    ring = np.zeros((7, 9), np.uint8)
    ring[1:6, 1:6] = 255
    ring[2:5, 2:5] = 0
    # A bay open to the edge is not a hole.
    ring[3, 6:] = 0

    filled = pack_ops.fill_holes(ring)

    assert filled[1:6, 1:6].all()
    assert not filled[3, 6:].any()
    assert not filled[0].any()


def _rings(size: int) -> np.ndarray:
    """Walls in nested squares, each open on the side the last was not."""
    walls = np.zeros((size, size), np.uint8)
    for ring in range(1, size // 4):
        low, high = 2 * ring, size - 1 - 2 * ring
        walls[[low, high], low : high + 1] = 255
        walls[low : high + 1, [low, high]] = 255
        walls[low if ring % 2 else high, (low + high) // 2] = 0
    return walls


def test_a_winding_way_out_is_followed_in_time() -> None:
    small = _rings(13)
    walled = small.copy()
    walled[2, 6] = 255

    # The way in winds to the middle, so nothing is a hole...
    assert not pack_ops.fill_holes(small)[6, 6]
    # ...until its first door is shut.
    assert pack_ops.fill_holes(walled)[6, 6]
    # Following it took minutes at this size, a round for each turn.
    large = _rings(4000)
    started = time.monotonic()
    filled = pack_ops.fill_holes(large)
    assert time.monotonic() - started < _QUICK
    assert not filled[2000, 2000]
    assert filled.sum() == np.count_nonzero(large)


def test_grow_mask_with_blur_fills_then_blurs() -> None:
    ring = np.zeros((9, 9), np.uint8)
    ring[2:7, 2:7] = 200
    ring[4, 4] = 0

    filled, _ = pack_ops.grow_mask_with_blur(
        Image.fromarray(ring), False, True, 0
    )
    blurred, _ = pack_ops.grow_mask_with_blur(
        Image.fromarray(ring), False, False, 1
    )

    assert np.asarray(filled)[4, 4] == _WHITE
    assert set(np.unique(np.asarray(filled))) == {0, 255}
    assert 0 < np.asarray(blurred)[1, 4] < _WHITE


@pytest.mark.parametrize("method", list(pack_ops.COLOR_MATCHES))
@pytest.mark.parametrize(
    ("target", "reference"), [((1, 1), (5, 5)), ((5, 5), (1, 1)), ((1, 1),) * 2]
)
def test_a_colour_with_no_spread_takes_the_others_colour(
    method: str, target: tuple[int, int], reference: tuple[int, int]
) -> None:
    flat = Image.new("RGB", target, (10, 20, 30))
    other = Image.new("RGB", reference, (200, 100, 50))

    matched = pack_ops.color_match(flat, other, method, 1)

    assert np.unique(np.asarray(matched).reshape(-1, 3), axis=0).tolist() == [
        [200, 100, 50]
    ]


def test_color_match_methods_take_on_the_reference() -> None:
    rng = np.random.default_rng(8)
    target = Image.fromarray((rng.random((12, 10, 3)) * 100).astype(np.uint8))
    reference = Image.fromarray(
        (rng.random((10, 12, 3)) * 60 + 180).astype(np.uint8)
    )
    wanted = np.asarray(reference, float).mean((0, 1))

    for method in pack_ops.COLOR_MATCHES:
        matched = pack_ops.color_match(target, reference, method, 1)
        means = np.asarray(matched, float).mean((0, 1))
        assert np.abs(means - wanted).max() < _MEAN_OFF, method
    unchanged = pack_ops.color_match(target, reference, "mkl", 0)
    assert _pixels(unchanged) == _pixels(target)
    # Histogram matching takes the reference's values, and only those.
    matched = pack_ops.color_match(target, reference, "hm", 1)
    assert set(np.unique(np.asarray(matched))) <= set(
        np.unique(np.asarray(reference))
    )


@pytest.mark.parametrize(
    ("direction", "match", "size", "canvas", "first", "second"),
    [
        ("right", True, (25, 50), (125, 50), (0, 0), (100, 0)),
        ("left", True, (25, 50), (125, 50), (25, 0), (0, 0)),
        ("down", True, (100, 200), (100, 250), (0, 0), (0, 50)),
        ("up", False, (20, 40), (100, 90), (0, 40), (40, 0)),
        ("right", False, (20, 40), (120, 50), (0, 0), (100, 5)),
    ],
)
def test_image_concatenate_lays_pictures_side_by_side(  # noqa: PLR0913, PLR0917 (one a parameter)
    direction: str,
    match: bool,
    size: tuple[int, int],
    canvas: tuple[int, int],
    first: tuple[int, int],
    second: tuple[int, int],
) -> None:
    plan = pack_ops.concatenate_plan((100, 50), (20, 40), direction, match)

    assert (plan.size, plan.canvas, plan.first, plan.second) == (
        size,
        canvas,
        first,
        second,
    )


def test_image_concatenate_resizes_and_pads_black() -> None:
    first = Image.new("RGB", (4, 4), (255, 0, 0))
    second = Image.new("RGB", (2, 4), (0, 0, 255))

    plan = pack_ops.concatenate_plan(first.size, second.size, "right", True)
    made = pack_ops.concatenate(first, second, plan)
    small = pack_ops.concatenate_plan((4, 4), (2, 2), "right", False)
    padded = pack_ops.concatenate(
        first, Image.new("RGB", (2, 2), "white"), small
    )

    assert made.size == (6, 4)
    assert made.getpixel((5, 3)) == (0, 0, 255)
    assert padded.getpixel((5, 0)) == (0, 0, 0)
    assert padded.getpixel((5, 1)) == (255, 255, 255)


def _noise(height: int, width: int, seed: int) -> Image.Image:
    rng = np.random.default_rng(seed)
    gradient = np.linspace(0, 160, width)[None, :, None]
    noise = rng.normal(0, 30, (height, width, 3))
    values = np.clip(gradient + noise + 40, 0, 255)
    return Image.fromarray(values.astype(np.uint8))


def _by_distinct_values(
    values: np.ndarray, reference: np.ndarray
) -> np.ndarray:
    """Histogram matching of one channel, counting its distinct floats."""
    _, at, counts = np.unique(values, return_inverse=True, return_counts=True)
    ideal, ideal_counts = np.unique(reference, return_counts=True)
    quantiles = np.cumsum(counts) / values.size
    ideal_quantiles = np.cumsum(ideal_counts) / reference.size
    return np.interp(quantiles, ideal_quantiles, ideal)[at.ravel()]


def test_histogram_matching_by_levels_is_by_distinct_values() -> None:
    target, reference = _noise(30, 40, 1), _noise(20, 50, 2)
    values = np.asarray(target, np.float32).reshape(-1, 3) / np.float32(255)
    ideal = np.asarray(reference, np.float32).reshape(-1, 3) / np.float32(255)
    wanted = np.stack(
        [_by_distinct_values(values[:, c], ideal[:, c]) for c in range(3)],
        axis=1,
    )

    made = pack_ops.color_match(target, reference, "hm", 1)

    expected = np.round(np.clip(wanted, 0, 1) * 255).astype(np.uint8)
    assert np.array_equal(np.asarray(made).reshape(-1, 3), expected)


def _color_match(method: str) -> Callable[..., Image.Image]:
    return lambda target, reference: pack_ops.color_match(
        target, reference, method, 0.8
    )


@pytest.mark.parametrize(
    "match",
    [
        *(_color_match(method) for method in pack_ops.COLOR_MATCHES),
        lambda target, reference: pack_ops.image_color_match(
            target, reference, "LAB", 0.6, None
        ),
        lambda target, reference: pack_ops.image_color_match(
            target, reference, "YCbCr", 1, _square(50, slice(5, 30))
        ),
    ],
)
def test_colours_matched_by_strips_are_matched_as_a_whole(
    monkeypatch: pytest.MonkeyPatch,
    match: Callable[[Image.Image, Image.Image], Image.Image],
) -> None:
    target, reference = _noise(37, 41, 3), _noise(50, 50, 4)
    whole = np.asarray(match(target, reference), int)

    # Strips of a row, the last of the reference's too.
    monkeypatch.setattr(pack_ops, "_STRIP", 60)
    strips = np.asarray(match(target, reference), int)

    # Summed in another order: at most a rounding apart.
    assert np.abs(strips - whole).max() <= 1


@pytest.mark.parametrize(("height", "passes"), [(1100, 1), (1100, 16), (9, 3)])
def test_blur_passes_by_strips_are_the_whole_pictures(
    height: int, passes: int
) -> None:
    picture = _noise(height, 64, 5)
    whole = picture
    for _ in range(passes):
        whole = whole.filter(ImageFilter.BLUR)

    assert _pixels(pack_ops.blurred(picture, passes)) == _pixels(whole)
