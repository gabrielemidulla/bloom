"""The Lab's mask and picture steps, against what ComfyUI's nodes do."""

import numpy as np
from PIL import Image
import pytest

import ops

_RANDOM = np.random.default_rng(7)
# Most of a random mask is empty, so growing it shows.
_SPARSE = 0.8
# The most steps a 300 × 200 mask needs: across it, corner to corner.
_ACROSS = 500


def _mask(values: list[list[int]]) -> Image.Image:
    return Image.fromarray(np.array(values, np.uint8), "L")


def _grown_by_hand(
    values: np.ndarray, expand: int, tapered: bool
) -> np.ndarray:
    """ComfyUI's way: a 3 × 3 step, `expand` times, the edge reflected."""
    op = np.max if expand > 0 else np.min
    out = values.copy()
    height, width = values.shape
    for _ in range(abs(expand)):
        padded = np.pad(out, 1, mode="symmetric")
        step = out.copy()
        for row in range(height):
            for col in range(width):
                window = padded[row : row + 3, col : col + 3]
                if tapered:
                    window = np.array(
                        [window[1, 1], window[0, 1], window[2, 1]]
                        + [window[1, 0], window[1, 2]]
                    )
                step[row, col] = op(window)
        out = step
    return out


@pytest.mark.parametrize("tapered", [True, False])
@pytest.mark.parametrize("expand", [-5, -2, -1, 0, 1, 2, 3, 4, 7, 30])
def test_grow_mask_is_a_3_by_3_step_repeated(
    expand: int, tapered: bool
) -> None:
    for height, width in ((1, 1), (5, 9), (12, 7)):
        values = (_RANDOM.random((height, width)) > _SPARSE) * _RANDOM.integers(
            1, 256, (height, width)
        )
        values = values.astype(np.uint8)
        mask = Image.fromarray(values, "L")

        grown = np.asarray(ops.grow_mask(mask, expand, tapered))

        np.testing.assert_array_equal(
            grown, _grown_by_hand(values, expand, tapered)
        )


@pytest.mark.parametrize("tapered", [True, False])
@pytest.mark.parametrize("expand", [10**9, -(10**9)])
def test_growing_past_the_whole_mask_takes_no_more_steps(
    expand: int, tapered: bool
) -> None:
    mask = Image.new("L", (300, 200))
    mask.putpixel((7, 9), 200)

    grown = np.asarray(ops.grow_mask(mask, expand, tapered))

    # Across the mask, never the billion asked.
    assert ops.grow_steps((200, 300), expand, tapered) < _ACROSS
    assert (grown == (200 if expand > 0 else 0)).all()


def test_a_single_pixel_grows_into_a_diamond_or_a_square() -> None:
    mask = Image.new("L", (7, 7))
    mask.putpixel((3, 3), 255)
    radius = 2

    diamond = np.asarray(ops.grow_mask(mask, radius, tapered=True)) > 0
    square = np.asarray(ops.grow_mask(mask, radius, tapered=False)) > 0

    rows, cols = np.indices((7, 7))
    np.testing.assert_array_equal(
        diamond, abs(rows - 3) + abs(cols - 3) <= radius
    )
    np.testing.assert_array_equal(
        square, np.maximum(abs(rows - 3), abs(cols - 3)) <= radius
    )


def test_solid_invert_and_threshold() -> None:
    solid = ops.solid_mask(0.5, 3, 2)

    assert solid.size == (3, 2)
    assert set(solid.get_flattened_data()) == {128}
    assert set(ops.invert_mask(solid).get_flattened_data()) == {127}
    assert list(
        ops.threshold_mask(_mask([[127, 128, 129]]), 0.5).get_flattened_data()
    ) == [
        0,
        255,
        255,
    ]


def test_image_and_mask_convert_both_ways() -> None:
    picture = Image.new("RGB", (2, 1), (10, 20, 30))

    assert set(ops.image_to_mask(picture, "green").get_flattened_data()) == {20}
    assert ops.mask_to_image(_mask([[40]])).getpixel((0, 0)) == (40, 40, 40)


def test_invert_image() -> None:
    picture = Image.new("RGB", (1, 1), (0, 100, 255))

    assert ops.invert_image(picture).getpixel((0, 0)) == (255, 155, 0)


def test_crop_keeps_within_the_picture() -> None:
    picture = Image.new("RGB", (10, 8))

    assert ops.crop_image(picture, 4, 3, 2, 1).size == (4, 3)
    assert ops.crop_image(picture, 50, 50, 7, 6).size == (3, 2)
    # A corner past the picture moves to its last pixel.
    assert ops.crop_image(picture, 5, 5, 40, 40).size == (1, 1)


def test_feather_fades_each_edge() -> None:
    mask = ops.solid_mask(1, 4, 1)

    feathered = ops.feather_mask(mask, 2, 0, 1, 0)

    # 1/2, 2/2, then 1, and the last pixel 1/1 of a one-pixel fade.
    assert list(feathered.get_flattened_data()) == [128, 255, 255, 255]
    assert list(ops.feather_mask(mask, 4, 0, 4, 0).get_flattened_data()) == [
        round(255 * 4 / 16),
        round(255 * 6 / 16),
        round(255 * 6 / 16),
        round(255 * 4 / 16),
    ]


@pytest.mark.parametrize(
    ("operation", "placed"),
    [
        ("multiply", round(100 * 200 / 255)),
        ("add", 255),
        ("subtract", 0),
        # 100 of 255 rounds to 0, 200 to 1.
        ("and", 0),
        ("or", 255),
        ("xor", 255),
    ],
)
def test_combine_masks_places_the_source(
    operation: ops.Operation, placed: int
) -> None:
    destination = _mask([[100, 100, 100]])

    combined = ops.composite_masks(destination, _mask([[200]]), 1, 0, operation)

    assert list(combined.get_flattened_data()) == [100, placed, 100]


def test_combine_masks_off_the_destination_changes_nothing() -> None:
    destination = _mask([[9, 9]])

    combined = ops.composite_masks(destination, _mask([[255]]), 5, 0, "add")

    assert list(combined.get_flattened_data()) == [9, 9]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("normal", 204),
        ("multiply", round(255 * 0.5 * (0.5 * 0.8) + 255 * 0.5 * 0.5)),
        ("screen", round(255 * (0.5 * 0.5 + 0.5 * (1 - 0.5 * 0.2)))),
        ("difference", round(255 * (0.25 + 0.5 * (0.5 - 0.8)))),
    ],
)
def test_blend_images(mode: ops.BlendMode, expected: int) -> None:
    first = Image.new("RGB", (2, 2), (128, 128, 128))
    second = Image.new("RGB", (2, 2), (204, 204, 204))
    factor = 1.0 if mode == "normal" else 0.5

    blended = ops.blend_images(first, second, factor, mode)

    assert abs(blended.getpixel((0, 0))[0] - expected) <= 1


def test_blend_resizes_the_second_picture() -> None:
    first = Image.new("RGB", (4, 2))
    second = Image.new("RGB", (8, 8), (255, 255, 255))

    blended = ops.blend_images(first, second, 1.0, "normal")

    assert blended.size == (4, 2)
    assert set(blended.get_flattened_data()) == {(255, 255, 255)}


def test_pad_for_outpainting_greys_the_margins_and_masks_them() -> None:
    picture = Image.new("RGB", (8, 6), (255, 0, 0))

    padded, mask = ops.pad_for_outpaint(picture, (2, 0, 1, 0), 0)

    assert padded.size == mask.size == (11, 6)
    assert padded.getpixel((0, 0)) == (128, 128, 128)
    assert padded.getpixel((2, 0)) == (255, 0, 0)
    row = list(mask.crop((0, 0, 11, 1)).get_flattened_data())
    assert row == [255, 255] + [0] * 8 + [255]


def test_pad_for_outpainting_feathers_toward_padded_sides() -> None:
    picture = Image.new("RGB", (10, 10))

    _, mask = ops.pad_for_outpaint(picture, (4, 0, 0, 0), 4)

    row = list(mask.crop((0, 5, 14, 6)).get_flattened_data())
    # The picture's first column is 0 from the side: (4 − 0)² / 4².
    assert row[:4] == [255] * 4
    assert row[4:9] == [
        255,
        round(255 * 9 / 16),
        round(255 * 4 / 16),
        round(255 * 1 / 16),
        0,
    ]


def test_pad_for_outpainting_does_not_feather_a_narrow_picture() -> None:
    _, mask = ops.pad_for_outpaint(Image.new("RGB", (6, 6)), (2, 0, 0, 0), 3)

    assert list(mask.crop((2, 0, 8, 1)).get_flattened_data()) == [0] * 6


@pytest.mark.parametrize(
    "method", ["nearest-exact", "bilinear", "area", "bicubic", "lanczos"]
)
def test_scale_by_rounds_each_side(method: ops.Method) -> None:
    picture = Image.new("RGB", (10, 7), (50, 60, 70))

    scaled = ops.scale_by(picture, method, 1.5)

    assert scaled.size == (15, 10)
    # A flat picture stays flat by every method.
    assert set(scaled.get_flattened_data()) == {(50, 60, 70)}


def test_nearest_exact_and_bilinear_sample_as_torch_does() -> None:
    row = np.array([[0.0, 1.0]], np.float32)

    nearest = ops._resample(row, 4, 1, "nearest-exact")
    bilinear = ops._resample(row, 4, 1, "bilinear")
    area = ops._resample(np.array([[0, 1, 2, 3]], np.float32), 2, 1, "area")

    np.testing.assert_array_equal(nearest, [[0, 0, 1, 1]])
    np.testing.assert_allclose(bilinear, [[0, 0.25, 0.75, 1]])
    np.testing.assert_allclose(area, [[0.5, 2.5]])


def test_bicubic_keeps_a_line_and_its_ends() -> None:
    line = np.arange(8, dtype=np.float32)[None, :]

    # Halving, each new pixel is between two old ones: 0.5, 2.5, …,
    # but the clamped edge pulls the first and last a little.
    halved = ops._resample(line, 4, 1, "bicubic")

    np.testing.assert_allclose(halved[0, 1:3], [2.5, 4.5], atol=1e-6)
