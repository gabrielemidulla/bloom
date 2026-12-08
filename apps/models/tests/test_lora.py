"""Tests of telling which model a LoRA was made for, and how well it fits.

Every case is a real file's tensor table (see `tests/loras.py`).
"""

import dataclasses

import pytest

from app import catalog
from app import config
from app import lora
from tests import loras

# Each recorded LoRA, the family its layers say, and what it changes.
_LORAS = [
    ("lora-sdxl", None, "sdxl", {"model", "text_encoder"}),
    ("lora-sdxl-diffusers", None, "sdxl", {"model"}),
    ("lora-sd1", None, "sd1", {"model", "text_encoder"}),
    ("lora-flux1", None, "flux1", {"model"}),
    # Chroma is FLUX.1 without its modulation: its source decides.
    ("lora-chroma", "chroma", "chroma", {"model"}),
    ("lora-chroma", None, "flux1", {"model"}),
    ("lora-klein4b", None, "flux2-klein-4b", {"model"}),
    ("lora-klein9b", None, "flux2-klein-9b", {"model"}),
    ("lora-z-image", None, "z-image", {"model"}),
    ("lora-qwen", None, "qwen-image", {"model"}),
    ("lora-qwen-kohya", None, "qwen-image", {"model"}),
]

_BASES = {
    "sdxl": "base-sdxl",
    "flux1": "base-flux1",
    "chroma": "base-chroma",
    "flux2-klein-4b": "base-klein4b",
    "flux2-klein-9b": "base-klein9b",
    "z-image": "base-z-image",
    "qwen-image": "base-qwen",
}


@pytest.mark.parametrize(("name", "hint", "family", "covers"), _LORAS)
def test_detect_reads_the_family_from_the_layers(
    name: str, hint: str | None, family: str, covers: set[str]
) -> None:
    shape = lora.shape(loras.header(name))

    assert lora.detect(shape, hint) == family
    assert shape.covers == covers


@pytest.mark.parametrize(
    ("name", "family"),
    [(name, family) for name, hint, family, _ in _LORAS if family in _BASES],
)
def test_a_lora_covers_all_of_its_own_base(name: str, family: str) -> None:
    shape = lora.shape(loras.header(name))

    found = lora.fit(shape, [loras.header(_BASES[family])])

    assert found.coverage >= lora.MIN_COVERAGE
    assert found.covered_bytes > 0


def test_a_lora_that_changes_the_text_encoders_covers_them_too() -> None:
    base = [loras.header("base-sdxl")]
    encoders = sum(
        tensor.nbytes
        for name, tensor in base[0].tensors.items()
        if name.startswith("conditioner.")
    )
    both = lora.shape(loras.header("lora-sdxl"))
    model = dataclasses.replace(both, covers=frozenset({"model"}))

    assert encoders > 0
    assert (
        lora.fit(both, base).covered_bytes
        == lora.fit(model, base).covered_bytes + encoders
    )


@pytest.mark.parametrize(
    ("name", "base", "at_runtime"),
    [
        # A quantized model's LoRAs are applied as it samples.
        ("lora-klein4b", "base-klein4b", True),
        ("lora-flux1", "base-flux1", True),
        # An f16 checkpoint's are merged into its weights.
        ("lora-sdxl", "base-sdxl", False),
    ],
)
def test_a_fit_says_whether_it_is_applied_at_runtime(
    name: str, base: str, at_runtime: bool
) -> None:
    shape = lora.shape(loras.header(name))

    assert lora.fit(shape, [loras.header(base)]).at_runtime is at_runtime


@pytest.mark.parametrize(
    ("name", "base"),
    [
        # SDXS is a pruned SD 1.5: most of an SD 1.5 LoRA misses it.
        ("lora-sd1", "base-sdxs"),
        ("lora-sd1", "base-sdxl"),
        ("lora-sdxl", "base-sdxs"),
        ("lora-flux1", "base-qwen"),
        ("lora-qwen", "base-flux1"),
        ("lora-z-image", "base-flux1"),
    ],
)
def test_a_lora_for_another_model_falls_short(name: str, base: str) -> None:
    shape = lora.shape(loras.header(name))

    found = lora.fit(shape, [loras.header(base)])

    assert found.coverage < lora.MIN_COVERAGE
    assert found.missing


def test_a_file_without_lora_layers_has_no_family() -> None:
    shape = lora.shape(loras.header("base-sdxl"))

    assert lora.detect(shape) is None


def test_every_catalog_image_model_names_a_known_family() -> None:
    found = catalog.load([config.Settings.model_fields["catalog_dir"].default])

    families = {
        model.id: model.family
        for model in found.models.values()
        if model.image is not None
    }

    assert all(family in lora.FAMILIES for family in families.values())
    offered = {m for m, f in families.items() if lora.FAMILIES[f].loras}
    assert offered == {
        "sd1.5",
        "sdxl-lightning-4step",
        "flux.1-schnell",
        "flux.1-dev",
        "flux.2-klein-4b",
        "flux.2-klein-9b",
        "z-image-turbo",
        "chroma1-hd",
        "qwen-image",
    }
    # Each family Bloom takes no LoRAs for says why.
    assert all(f.why_not for f in lora.FAMILIES.values() if not f.loras)
