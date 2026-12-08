"""Checkpoints: what their tensors say, how they draw, what they need."""

import pytest

from app import catalog
from app import checkpoint
from app import lora
from app import tensors
from tests import loras


def _header(names: dict[str, tensors.Tensor]) -> tensors.Header:
    return tensors.Header("safetensors", names, {})


@pytest.mark.parametrize(
    ("fixture", "family"),
    [
        # qchanAnimeMix, an SD 1.5 merge on Civitai.
        ("checkpoint-sd1", "sd1"),
        # The catalog's SD 1.5, as Comfy-Org repackaged it.
        ("base-sd1", "sd1"),
        # An Illustrious checkpoint: SDXL.
        ("checkpoint-sdxl", "sdxl"),
    ],
)
def test_a_whole_checkpoint_is_known_by_its_layers(
    fixture: str, family: str
) -> None:
    found = checkpoint.detect(loras.header(fixture))

    assert found == checkpoint.Detected(family)


@pytest.mark.parametrize(
    ("fixture", "family", "words"),
    [
        ("checkpoint-sd1-inpainting", "sd1", "inpainting"),
        # NoobAI's v-prediction build, marked by a `v_pred` tensor.
        ("checkpoint-sdxl-vpred", "sdxl", "v-prediction"),
        ("checkpoint-sdxl-refiner", "sdxl", "refiner"),
    ],
)
def test_a_checkpoint_bloom_would_run_wrongly_is_refused(
    fixture: str, family: str, words: str
) -> None:
    found = checkpoint.detect(loras.header(fixture))

    assert found.family == family
    assert found.code == "checkpoint_unsupported"
    assert words in found.detail


def test_v_prediction_named_only_in_metadata_is_refused() -> None:
    plain = loras.header("checkpoint-sdxl")
    marked = tensors.Header(
        "safetensors",
        plain.tensors,
        {"modelspec.prediction_type": "v"},
    )

    assert checkpoint.detect(marked).code == "checkpoint_unsupported"


def test_a_diffusion_model_alone_is_refused() -> None:
    whole = loras.header("checkpoint-sdxl").tensors
    unet = {
        name: tensor
        for name, tensor in whole.items()
        if name.startswith("model.diffusion_model.")
    }
    bare = {
        name.removeprefix("model.diffusion_model."): tensor
        for name, tensor in unet.items()
    }

    for names in (unet, bare):
        found = checkpoint.detect(_header(names))
        assert found.code == "checkpoint_unsupported"
        assert "text encoders" in found.detail


def test_sd2_is_a_family_bloom_has_no_model_of() -> None:
    names = dict(loras.header("checkpoint-sd1").tensors)
    key = next(n for n in names if n.endswith("attn2.to_k.weight"))
    names[key] = tensors.Tensor("F16", (320, 1024), 1)

    found = checkpoint.detect(_header(names))

    assert (found.family, found.code) == ("sd2", "family_unsupported")


def test_layers_of_no_known_model_are_unrecognized() -> None:
    found = checkpoint.detect(
        _header({"blocks.0.attn.weight": tensors.Tensor("F16", (8, 8), 1)})
    )

    assert found.code == "checkpoint_unrecognized"


def test_an_sd1_lora_fits_sd15() -> None:
    fit = lora.fit(
        lora.shape(loras.header("lora-sd1")), [loras.header("base-sd1")]
    )

    assert fit.coverage >= lora.MIN_COVERAGE


def test_a_distilled_checkpoint_starts_at_few_steps() -> None:
    plain = checkpoint.profile("sdxl", "Illustrious")
    fast = checkpoint.profile("sdxl", "SDXL Lightning")
    lcm = checkpoint.profile("sd1", "SD 1.5 LCM")

    assert (plain.size, plain.steps, plain.cfg_scale) == (1024, 25, 7)
    assert (fast.steps, fast.cfg_scale, fast.sampler) == (8, 2, "euler")
    assert (lcm.size, lcm.sampler) == (512, "lcm")
    # `lcm` draws well only with a model distilled for it.
    assert "lcm" in lcm.samplers
    assert "lcm" not in plain.samplers
    assert "lcm" not in fast.samplers


def test_playground_v25_is_refused() -> None:
    plain = loras.header("checkpoint-sdxl").tensors
    edm = tensors.Tensor("F32", (1, 4, 1, 1), 16)
    found = checkpoint.detect(
        _header({**plain, "edm_mean": edm, "edm_std": edm})
    )

    assert (found.family, found.code) == ("sdxl", "checkpoint_unsupported")
    assert "Playground" in found.detail


_PRIOR = catalog.Memory(
    weights_mb=6936,
    overhead_mb=2400,
    min_mb=2560,
    ram_mb=2944,
    min_ram_mb=8320,
    one_piece=True,
)


def test_a_checkpoint_never_measured_starts_from_its_familys_model() -> None:
    memory = checkpoint.memory(_PRIOR, 7_000 * 2**20, None)

    assert memory.weights_mb == 7000
    # The family's overhead times 1.25, its least, and always in tiles.
    assert memory.overhead_mb == 3000
    assert memory.min_mb == 2560
    assert not memory.one_piece
    # Its 64 MiB more weights wait in RAM at the least.
    assert memory.ram_mb == 3712 + 64
    assert memory.min_ram_mb == 6936 + 1792 + 64


def test_a_measured_peak_raises_the_want_but_never_lowers_it() -> None:
    weights = 7_000 * 2**20
    high = checkpoint.memory(_PRIOR, weights, 11_000)
    low = checkpoint.memory(_PRIOR, weights, 8_000)

    # 11,000 + 10% = 12,100, less 7,000 of weights.
    assert high.overhead_mb == 5100
    assert low.overhead_mb == 3000
