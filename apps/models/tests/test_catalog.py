"""Tests of catalog loading: the shipped catalog and error messages."""

from collections.abc import Callable
import json
import math
import pathlib
import types

import pytest

from app import catalog
from app import config
from app import ledger
from app.engines import sdcpp
from tests import conftest


def test_shipped_catalog_loads_with_defaults_for_every_capability() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )

    assert set(shipped.roles) == {
        "chat.default",
        "embed.default",
        "stt.default",
        "tts.default",
        "image.default",
    }
    for model in shipped.models.values():
        for variant in model.variants:
            assert variant.source.revision
            assert all(len(f.sha256) == 64 for f in variant.source.files)
            assert variant.bytes > 0
    assert all(
        m.dimensions for m in shipped.models.values() if m.capability == "embed"
    )


def test_shipped_catalog_names_makers_and_describes_in_one_clause() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )

    for model in shipped.models.values():
        assert model.maker is not None, model.id
        assert len(model.description) <= 70, model.id
        assert model.details, model.id


def test_shipped_shrinkable_models_keep_room_for_a_segment() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    shrinkable = [
        variant
        for model in shipped.models.values()
        for variant in model.variants
        if variant.memory.min_mb is not None
    ]

    assert {"flux.2-klein-4b-q4_0", "flux.2-klein-4b-q8_0"} <= {
        v.id for v in shrinkable
    }
    for variant in shrinkable:
        # The least budget a picture of klein 4B completes in, 1.5 GiB, and
        # the CUDA context outside it; larger models are given more.
        assert variant.memory.min_mb >= 1536 + 512, variant.id


@pytest.mark.parametrize(
    ("variant_id", "peak", "rss_whole", "rss_least"),
    [
        ("sdxl-lightning-4step-fp16", 8582, 2679, 8055),
        ("sd3.5-medium-q4_0", 9160, 2158, 6862),
        ("sd3.5-medium-q8_0", 10220, 2238, 7905),
        ("flux.1-schnell-q4_0", 11108, 3594, 10822),
        ("flux.1-dev-q4_0", 11126, 3593, 10601),
        # The text encoder in RAM (klein: four references, in tiles, peak
        # highest).
        ("flux.2-klein-4b-q4_0", 7144, 3416, 5887),
        # In one piece; four references peak at its budget, 8,904.
        ("flux.2-klein-4b-q8_0", 7742, 3331, 7354),
        ("flux.2-klein-9b-q4_0", 9568, 6066, 10034),
        ("z-image-turbo-q4_0", 7148, 3460, 7117),
        # A fresh process's first picture.
        ("chroma1-hd-q4_0", 11516, 2333, 9030),
    ],
)
def test_shipped_image_needs_cover_what_was_measured(
    variant_id: str, peak: int, rss_whole: int, rss_least: int
) -> None:
    """Against the figures quoted in `catalog/image.yaml`."""
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    _, variant = shipped.variant(variant_id)
    need = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    ).need(variant, "cuda", 0)
    gpu = ledger.Placement("cuda:0", need)

    assert variant.memory.one_piece
    # The budget never binds a one-piece decode, with 200 MiB to spare.
    assert need.want_mb - 512 >= peak + 200
    assert ledger.needs(gpu, need.want_mb)["cpu"] >= rss_whole
    assert ledger.needs(gpu, need.min_mb)["cpu"] >= rss_least


@pytest.mark.parametrize(
    ("references", "grant", "peak", "rss"),
    [
        # Measured with the encoder in RAM; past a budget that binds,
        # sd-server held up to 646 MiB more, with four references.
        (0, 6628, 5916, 3210),
        (1, 6628, 4916, 3452),
        (4, 6628, 6762, 5006),
        (4, 5560, 5470, 5887),
    ],
)
def test_klein_4b_with_references_stays_within_its_grant(
    references: int, grant: int, peak: int, rss: int
) -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    _, variant = shipped.variant("flux.2-klein-4b-q4_0")
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )
    spec = ledger.LoadSpec(
        "klein",
        "sdcpp",
        (ledger.Placement("cuda:0", engine.need(variant, "cuda", 0)),),
        60,
        config=types.SimpleNamespace(references=True),
    )
    spec = sdcpp.for_references(spec, variant.memory, references)
    measured_budget = grant - 512

    budget = sdcpp.budget_mb(spec, "cuda:0", grant)

    assert budget + peak - measured_budget <= grant
    # Where it gives up budget, as much more of its weights waits in RAM.
    held = rss + measured_budget - budget
    assert ledger.needs(spec.placements[0], grant)["cpu"] >= held


@pytest.mark.parametrize(
    ("variant_id", "references", "grant", "peak", "rss"),
    [
        # Measured with the budgets `budget_mb` gives, encoder in RAM
        # (`.claude/notes/gpu/IMAGES-MEASURED-2.md`): each reference count
        # at its least, between, and at the want.
        ("flux.2-klein-4b-q4_0", 1, 2560, 2294, 5582),
        ("flux.2-klein-4b-q4_0", 2, 3560, 3362, 5777),
        ("flux.2-klein-4b-q4_0", 2, 6000, 5392, 3318),
        ("flux.2-klein-4b-q4_0", 3, 4560, 4402, 5777),
        ("flux.2-klein-4b-q4_0", 3, 6000, 5662, 4775),
        ("flux.2-klein-4b-q4_0", 4, 6628, 6348, 4777),
        ("flux.2-klein-4b-q4_0", 4, 7000, 6704, 4806),
        ("flux.2-klein-4b-q4_0", 4, 7500, 7144, 3315),
        ("flux.2-klein-4b-q4_0", 4, 7856, 7144, 3311),
        ("flux.2-klein-4b-q4_0", 0, 5000, 4420, 3281),
        ("flux.2-klein-4b-q8_0", 0, 2560, 2246, 7137),
        ("flux.2-klein-4b-q8_0", 0, 3072, 2750, 6606),
        ("flux.2-klein-4b-q8_0", 1, 3072, 2824, 7314),
        ("flux.2-klein-4b-q8_0", 2, 4072, 3874, 7030),
        ("flux.2-klein-4b-q8_0", 4, 6072, 5992, 7354),
        ("flux.2-klein-4b-q8_0", 4, 7000, 6726, 6386),
        ("flux.2-klein-4b-q8_0", 4, 8000, 7722, 5371),
        ("flux.2-klein-4b-q8_0", 4, 9610, 8904, 3280),
        ("flux.2-klein-4b-q8_0", 0, 6000, 5334, 4181),
        ("flux.2-klein-4b-q8_0", 0, 8000, 6276, 3285),
    ],
)
def test_klein_4b_measured_at_its_budgets_stays_within_its_reserve(
    variant_id: str, references: int, grant: int, peak: int, rss: int
) -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    _, variant = shipped.variant(variant_id)
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )
    spec = ledger.LoadSpec(
        "klein",
        "sdcpp",
        (ledger.Placement("cuda:0", engine.need(variant, "cuda", 0)),),
        60,
        config=types.SimpleNamespace(references=True),
    )
    spec = sdcpp.for_references(spec, variant.memory, references)
    placement = spec.placements[0]

    assert placement.need.min_mb <= grant
    assert peak <= grant
    assert ledger.needs(placement, grant)["cpu"] >= rss


def test_klein_4b_q8_never_takes_a_reference_where_one_failed() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    _, variant = shipped.variant("flux.2-klein-4b-q8_0")
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )
    spec = ledger.LoadSpec(
        "klein",
        "sdcpp",
        (ledger.Placement("cuda:0", engine.need(variant, "cuda", 0)),),
        60,
    )

    def least(references: int) -> int:
        raised = sdcpp.for_references(spec, variant.memory, references)
        return raised.placements[0].need.min_mb

    # One reference failed at 2,560, where a picture without one ran
    # (`.claude/notes/gpu/IMAGES-MEASURED-2.md`).
    assert least(0) <= 2560 < least(1)


@pytest.mark.parametrize(
    ("measured", "derived", "least_run", "ram_run"),
    [
        ("flux.2-klein-9b-q4_0", "flux.2-klein-9b-q8_0", True, False),
        ("flux.1-schnell-q4_0", "flux.1-schnell-q8_0", True, False),
        ("flux.1-dev-q4_0", "flux.1-dev-q8_0", True, False),
        ("z-image-turbo-q4_0", "z-image-turbo-q8_0", False, False),
        # Drawn at the card's grant: its RSS there is measured.
        ("chroma1-hd-q4_0", "chroma1-hd-q8_0", False, True),
    ],
)
def test_derived_image_variants_reserve_no_less_than_their_rule(
    measured: str, derived: str, least_run: bool, ram_run: bool
) -> None:
    """The rule `catalog/image.yaml` states for "DERIVED, NOT LOADED"."""
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    sibling = shipped.variant(measured)[1].memory
    _, variant = shipped.variant(derived)
    memory = variant.memory
    more = math.ceil(
        (variant.bytes - shipped.variant(measured)[1].bytes) / 2**20
    )

    assert memory.overhead_mb >= sibling.overhead_mb
    assert memory.ref_first_mb >= sibling.ref_first_mb
    assert memory.ref_mb >= sibling.ref_mb
    # A larger least was never run for it: 3,072, as for FLUX.1.
    assert memory.min_mb >= (sibling.min_mb if least_run else 3072)
    assert memory.min_ram_mb >= sibling.min_ram_mb + more
    # On the card measured, what it wants beyond it waits in RAM.
    beyond = memory.estimate_mb(0) > 11_397 and not ram_run
    assert memory.ram_mb >= sibling.ram_mb + (more if beyond else 0)


def test_on_the_cpu_an_image_model_holds_its_encoders_too() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    _, variant = shipped.variant("flux.2-klein-4b-q4_0")
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )

    need = engine.need(variant, "cpu", 0)

    # Qwen3 4B, kept in RAM beside a GPU and left out of `weights_mb`.
    assert need.want_mb == variant.memory.estimate_mb(0) + 2382


def test_only_measured_image_models_decode_in_one_piece() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )

    assert {
        variant.id
        for model in shipped.models.values()
        for variant in model.variants
        if variant.memory.one_piece
    } == {
        "sd1.5-fp16",
        "sdxs-512-dreamshaper",
        "sdxl-lightning-4step-fp16",
        "sd3.5-medium-q4_0",
        "sd3.5-medium-q8_0",
        "flux.1-schnell-q4_0",
        "flux.1-schnell-q8_0",
        "flux.1-dev-q4_0",
        "flux.1-dev-q8_0",
        "flux.2-klein-4b-q4_0",
        "flux.2-klein-4b-q8_0",
        "flux.2-klein-9b-q4_0",
        "flux.2-klein-9b-q8_0",
        "z-image-turbo-q4_0",
        "z-image-turbo-q8_0",
        "chroma1-hd-q4_0",
        "chroma1-hd-q8_0",
    }


def test_ram_at_the_least_needs_the_least(tmp_path: pathlib.Path) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    painter = next(m for m in broken["models"] if m["id"] == "painter")
    del painter["variants"][0]["memory"]["min_mb"]
    painter["variants"][0]["memory"]["min_ram_mb"] = 6000
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match="give both"):
        catalog.load([tmp_path])


def test_min_mb_above_the_estimate_is_rejected(tmp_path: pathlib.Path) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    painter = next(m for m in broken["models"] if m["id"] == "painter")
    painter["variants"][0]["memory"]["min_mb"] = 1_000_000
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match="more than the whole"):
        catalog.load([tmp_path])


@pytest.mark.parametrize(
    "field",
    [
        {"min_mb": 500},
        {"one_piece": True},
        {"ref_mb": 500},
        {"min_mb": 500, "min_ram_mb": 900},
        {"encoder_in_ram": True},
    ],
    ids=["min_mb", "one_piece", "ref_mb", "min_ram_mb", "encoder_in_ram"],
)
def test_only_sdcpp_takes_a_least_or_a_one_piece_measurement(
    tmp_path: pathlib.Path, field: dict[str, object]
) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    chat = broken["models"][0]["variants"][0]
    assert chat["engine"] == "llamacpp"
    chat["memory"].update(field)
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match="only `sdcpp` takes"):
        catalog.load([tmp_path])


_ONE_LAYER = {"layers": 1, "layer_mb": 9}


def _seer(data: dict) -> dict:
    return next(m for m in data["models"] if m["id"] == "seer")


def test_a_variant_with_every_llamacpp_trait_loads(
    catalog_dir: pathlib.Path,
) -> None:
    model, variant = catalog.load([catalog_dir]).variant("seer-q4")

    assert variant.context == 2048
    assert variant.kv_cache == "q4_0"
    assert variant.memory.experts == catalog.Experts(layers=4, layer_mb=1000)
    assert variant.memory.ram_mb == 500
    assert [f.component for f in variant.source.files] == [
        None,
        None,
        "mmproj",
        None,
    ]
    assert model.sampling.non_thinking.presence_penalty == 1.5


@pytest.mark.parametrize(
    "field",
    [
        {"context": 2048},
        {"kv_cache": "q4_0"},
        {"memory": {"weights_mb": 200, "experts": _ONE_LAYER}},
        {"memory": {"weights_mb": 200, "ram_mb": 500}},
    ],
    ids=["context", "kv_cache", "experts", "ram"],
)
def test_only_llamacpp_takes_its_traits(
    tmp_path: pathlib.Path, field: dict[str, object]
) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    whisper = next(m for m in broken["models"] if m["id"] == "whisper")
    whisper["variants"][0].update(field)
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match="only `llamacpp` takes"):
        catalog.load([tmp_path])


@pytest.mark.parametrize(
    ("components", "message"),
    [
        ([None, None, "vae"], "but `mmproj`, once"),
        ([None, "mmproj", "mmproj"], "but `mmproj`, once"),
        (["mmproj"], "needs a model file"),
    ],
)
def test_a_llamacpp_variant_names_only_its_projector(
    tmp_path: pathlib.Path, components: list[str | None], message: str
) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    files = _seer(broken)["variants"][0]["source"]["files"]
    del files[len(components) :]
    for file, component in zip(files, components, strict=True):
        file.pop("component", None)
        if component:
            file["component"] = component
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match=message):
        catalog.load([tmp_path])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda m: m["variants"][0].update(context=8192),
            "past `context_max`",
        ),
        (
            lambda m: m["variants"][0]["memory"].update(weights_mb=4000),
            "`experts` take more than the whole estimate",
        ),
        (lambda m: m.update(capability="embed", dimensions=8), "chat models"),
    ],
    ids=["window", "experts", "sampling"],
)
def test_a_llamacpp_trait_must_make_sense(
    tmp_path: pathlib.Path, change: Callable[[dict], object], message: str
) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    change(_seer(broken))
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match=message):
        catalog.load([tmp_path])


def _write(directory: pathlib.Path, name: str, data: object) -> None:
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(json.dumps(data))


def test_invalid_field_names_file_and_model(tmp_path: pathlib.Path) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    broken["models"][0]["variants"][0]["source"]["files"][0]["sha256"] = "x"
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError) as error:
        catalog.load([tmp_path])

    message = str(error.value)
    assert "bad.yaml" in message
    assert "tiny-chat" in message
    assert "sha256" in message


def test_unknown_fields_are_rejected(tmp_path: pathlib.Path) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    broken["models"][0]["colour"] = "blue"
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match="colour"):
        catalog.load([tmp_path])


def test_embedding_model_needs_dimensions(tmp_path: pathlib.Path) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    del broken["models"][2]["dimensions"]
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match="dimensions"):
        catalog.load([tmp_path])


def test_local_catalog_adds_models_but_not_duplicates(
    tmp_path: pathlib.Path,
) -> None:
    _write(tmp_path / "shipped", "a.yaml", conftest.CATALOG)
    _write(tmp_path / "local", "a.yaml", {"models": conftest.CATALOG["models"]})

    with pytest.raises(catalog.CatalogError, match="defined twice"):
        catalog.load([tmp_path / "shipped", tmp_path / "local"])
    assert catalog.load([tmp_path / "shipped", tmp_path / "missing"]).models


def test_role_tier_must_name_a_known_model_of_its_capability(
    tmp_path: pathlib.Path,
) -> None:
    unknown = {
        "models": [],
        "roles": {
            "chat.default": {"capability": "chat", "tiers": [{"model": "nope"}]}
        },
    }
    mismatched = json.loads(json.dumps(conftest.CATALOG))
    mismatched["roles"]["chat.default"]["tiers"] = [{"model": "embedder"}]
    _write(tmp_path / "one", "a.yaml", unknown)
    _write(tmp_path / "two", "a.yaml", mismatched)

    with pytest.raises(catalog.CatalogError, match="unknown model"):
        catalog.load([tmp_path / "one"])
    with pytest.raises(catalog.CatalogError, match="needs chat"):
        catalog.load([tmp_path / "two"])


def test_invalid_yaml(tmp_path: pathlib.Path) -> None:
    tmp_path.joinpath("bad.yaml").write_text("models: [")

    with pytest.raises(catalog.CatalogError, match="not valid YAML"):
        catalog.load([tmp_path])
