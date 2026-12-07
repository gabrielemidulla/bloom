"""Tests of resolution: which variant a slot runs, where, and why."""

from collections.abc import Callable
import dataclasses
import datetime
import json
import pathlib

import pytest

from app import catalog
from app import config
from app import hardware
from app import ledger
from app import providers
from app import resolve
from app import state
from app import store
from app.engines import llamacpp
from app.engines import process
from app.engines import sdcpp
from tests import conftest


@pytest.fixture
def the_catalog(catalog_dir: pathlib.Path) -> catalog.Catalog:
    return catalog.load([catalog_dir])


def _facts(
    the_catalog: catalog.Catalog,
    tmp_path: pathlib.Path,
    machine: hardware.Hardware | None = None,
    bindings: dict[str, state.Binding] | None = None,
) -> resolve.Facts:
    return resolve.Facts(
        catalog=the_catalog,
        hardware=machine or conftest.make_hardware(),
        bindings=bindings or {},
        context=4096,
        embed_context=512,
        need=conftest.FakeEngine().need,
        store=store.BlobStore(tmp_path / "data"),
    )


def _binding(role: str, variant: str, **extra: object) -> state.Binding:
    model = variant.rsplit("-", 1)[0]
    return state.Binding(
        role=role,
        capability=extra.pop("capability", "chat"),
        model={"tiny": "tiny-chat", "big": "big-chat"}.get(model, model),
        variant=variant,
        updated_at=datetime.datetime.now(datetime.UTC),
        **extra,
    )


def _first(
    the_catalog: catalog.Catalog, model_id: str
) -> tuple[catalog.Model, catalog.Variant]:
    model = the_catalog.models[model_id]
    return model, model.variants[0]


def _slot(**fields: object) -> resolve.SlotIn:
    return resolve.SlotIn.model_validate(
        {"role": "mod.slot", "capability": "chat", **fields}
    )


def test_first_fitting_tier_wins_with_best_variant(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    slot = _slot(
        tiers=[
            {"min_vram_gb": 24, "model": "big-chat"},
            {"min_vram_gb": 8, "model": "tiny-chat"},
        ]
    )

    plan = resolve.resolve(_facts(the_catalog, tmp_path), slot)

    assert (plan.status, plan.source) == ("ok", "tier")
    assert (plan.variant, plan.device) == ("tiny-q8", "cuda:0")
    assert plan.memory_mb == 3000
    assert plan.reason.startswith("Fits cuda:0: needs 2.9 GB")


def test_unsatisfied_reason_names_the_closest_miss(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    machine = conftest.make_hardware(gpu_total_mb=6144, gpu_budget_mb=5000)
    slot = _slot(
        tiers=[
            {"min_vram_gb": 24, "model": "big-chat"},
            {"min_vram_gb": 8, "model": "tiny-chat"},
        ]
    )

    plan = resolve.resolve(_facts(the_catalog, tmp_path, machine), slot)

    assert plan.status == "unsatisfied"
    assert plan.reason == "Needs 8 GB VRAM; this machine has 6 GB."


def test_variant_on_the_gpu_beats_a_better_one_only_on_cpu(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    machine = conftest.make_hardware(gpu_budget_mb=2000)

    plan = resolve.resolve(
        _facts(the_catalog, tmp_path, machine),
        _slot(tiers=[{"model": "tiny-chat"}]),
    )

    assert (plan.variant, plan.device) == ("tiny-q4", "cuda:0")


def test_falls_back_to_cpu_when_no_variant_fits_the_gpu(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    machine = conftest.make_hardware(gpu_budget_mb=500)

    plan = resolve.resolve(
        _facts(the_catalog, tmp_path, machine),
        _slot(tiers=[{"model": "tiny-chat"}]),
    )

    assert (plan.variant, plan.device) == ("tiny-q8", "cpu")


def test_tier_device_restricts_placement(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    plan = resolve.resolve(
        _facts(the_catalog, tmp_path),
        _slot(tiers=[{"device": "cpu", "model": "tiny-chat"}]),
    )

    assert plan.device == "cpu"


def test_cpu_only_machine_skips_gpu_tiers(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    machine = conftest.make_hardware(gpu_total_mb=0)

    plan = resolve.resolve(
        _facts(the_catalog, tmp_path, machine),
        _slot(role="chat.default"),
    )

    assert (plan.variant, plan.device) == ("tiny-q8", "cpu")


def test_missing_feature_skips_the_tier(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    plan = resolve.resolve(
        _facts(the_catalog, tmp_path),
        _slot(features=["json_schema"], tiers=[{"model": "tiny-chat"}]),
    )

    assert plan.status == "unsatisfied"
    assert plan.reason == "Tiny Chat lacks json_schema."


def test_too_big_for_every_device(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    plan = resolve.resolve(
        _facts(the_catalog, tmp_path),
        _slot(tiers=[{"model": "big-chat"}]),
    )

    assert plan.status == "unsatisfied"
    assert plan.reason == (
        "Big Chat needs 19.5 GB on the Fake GPU, which has 8.8 GB free for "
        "models."
    )


def test_too_big_counts_the_least_a_device_can_run_it_in(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    # Only a GPU runs it in less than its want: on the CPU it needs it all.
    machine = conftest.make_hardware(gpu_total_mb=0, cpu_budget_mb=5000)

    plan = resolve.resolve(
        _facts(the_catalog, tmp_path, machine),
        _slot(capability="image", tiers=[{"model": "painter"}]),
    )

    assert plan.status == "unsatisfied"
    assert plan.reason == (
        "Painter needs 6.3 GB of RAM; models may use 4.9 GB of it."
    )


def test_admin_binding_wins_even_against_features(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    bindings = {"mod.slot": _binding("mod.slot", "tiny-q4")}

    plan = resolve.resolve(
        _facts(the_catalog, tmp_path, bindings=bindings),
        _slot(features=["json_schema"], tiers=[{"model": "big-chat"}]),
    )

    assert (plan.source, plan.variant) == ("admin", "tiny-q4")


def test_auto_binding_is_kept_while_it_satisfies(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    bindings = {"mod.slot": _binding("mod.slot", "tiny-q4", origin="auto")}
    facts = _facts(the_catalog, tmp_path, bindings=bindings)

    kept = resolve.resolve(facts, _slot(tiers=[{"model": "tiny-chat"}]))
    replaced = resolve.resolve(
        facts,
        _slot(features=["json_schema"], tiers=[{"model": "big-chat"}]),
    )

    assert (kept.source, kept.variant) == ("binding", "tiny-q4")
    assert replaced.source is None
    assert replaced.status == "unsatisfied"


def test_slot_without_tiers_shares_the_default_binding(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    bindings = {"chat.default": _binding("chat.default", "tiny-q4")}

    plan = resolve.resolve(
        _facts(the_catalog, tmp_path, bindings=bindings), _slot()
    )

    assert (plan.source, plan.variant) == ("default", "tiny-q4")
    assert plan.reason.startswith("Shares chat.default.")


def test_slot_without_tiers_uses_default_tiers_when_unbound(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    plan = resolve.resolve(_facts(the_catalog, tmp_path), _slot())

    assert (plan.source, plan.variant) == ("default", "tiny-q8")


def test_capability_without_default_is_unsatisfied(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    plan = resolve.resolve(
        _facts(the_catalog, tmp_path), _slot(capability="tts")
    )

    assert plan.status == "unsatisfied"
    assert "no default for tts" in plan.reason


_REMOTE = providers.Remote(
    provider="openai",
    provider_name="OpenAI",
    kind="openai",
    model="gpt-x",
    name="GPT X",
    host="api.openai.com",
    logo="openai",
    features=["tools"],
    context=128_000,
)


def _remote(origin: str = "admin", role: str = "mod.slot") -> state.Binding:
    return state.Binding(
        role=role,
        capability="chat",
        variant="openai:gpt-x",
        origin=origin,
        updated_at=datetime.datetime.now(datetime.UTC),
    )


def _remote_facts(
    the_catalog: catalog.Catalog,
    tmp_path: pathlib.Path,
    bindings: dict[str, state.Binding],
) -> resolve.Facts:
    return dataclasses.replace(
        _facts(the_catalog, tmp_path, bindings=bindings),
        remote={"openai:gpt-x": _REMOTE},
    )


def test_an_admins_remote_binding_answers_from_its_provider(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    facts = _remote_facts(the_catalog, tmp_path, {"mod.slot": _remote()})

    plan = resolve.resolve(facts, _slot())

    assert (plan.source, plan.engine, plan.downloaded) == (
        "admin",
        None,
        True,
    )
    assert plan.remote == _REMOTE
    assert plan.memory_mb is None
    assert plan.context == 128_000
    assert "leaves this machine" in plan.reason


def test_a_local_only_slot_ignores_a_remote_binding(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    facts = _remote_facts(the_catalog, tmp_path, {"mod.slot": _remote()})

    plan = resolve.resolve(
        facts, _slot(local_only=True, tiers=[{"model": "tiny-chat"}])
    )

    assert (plan.source, plan.remote) == ("tier", None)


def test_resolution_never_keeps_a_remote_binding_by_itself(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    facts = _remote_facts(
        the_catalog, tmp_path, {"mod.slot": _remote(origin="auto")}
    )

    plan = resolve.resolve(facts, _slot(tiers=[{"model": "tiny-chat"}]))

    assert (plan.source, plan.remote) == ("tier", None)


def test_a_slot_never_shares_a_default_bound_to_a_remote_model(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    facts = _remote_facts(
        the_catalog,
        tmp_path,
        {"chat.default": _remote(role="chat.default")},
    )

    plan = resolve.resolve(facts, _slot())

    assert plan.remote is None
    assert plan.source == "default"
    assert plan.variant is not None


def test_a_remote_binding_whose_model_is_gone_is_unsatisfied(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    facts = _facts(the_catalog, tmp_path, bindings={"mod.slot": _remote()})

    plan = resolve.resolve(facts, _slot())

    assert plan.status == "unsatisfied"
    assert "no longer offers" in plan.reason


def test_embed_context_caps_embedding_models(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    facts = _facts(the_catalog, tmp_path)

    assert resolve.context_for(facts, *_first(the_catalog, "embedder")) == 512
    assert resolve.context_for(facts, *_first(the_catalog, "tiny-chat")) == 4096
    assert resolve.context_for(facts, *_first(the_catalog, "whisper")) == 0


def test_download_state_comes_from_the_store(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    facts = _facts(the_catalog, tmp_path)
    content = conftest.FILES["org/tiny-chat"]["tiny-q8.gguf"]
    _, variant = the_catalog.variant("tiny-q8")
    facts.store.blob(variant.source.files[0].sha256).write_bytes(content)

    plan = resolve.resolve(facts, _slot(tiers=[{"model": "tiny-chat"}]))

    assert (plan.downloaded, plan.download_bytes) == (True, 0)
    assert json.loads(plan.model_dump_json())["variant"] == "tiny-q8"


@pytest.mark.parametrize(
    ("variant", "machine", "kind", "device", "reason"),
    [
        (
            "tiny-q8",
            conftest.make_hardware(),
            "gpu",
            "cuda:0",
            "Fits on the Fake GPU (2.9 GB of 12 GB).",
        ),
        (
            "tiny-q8",
            conftest.make_hardware(gpu_budget_mb=2000),
            "cpu",
            "cpu",
            "Runs on CPU; needs 2.9 GB of RAM.",
        ),
        (
            "big-q4",
            conftest.make_hardware(),
            "none",
            None,
            "Needs 19.5 GB of VRAM; this machine has 12 GB.",
        ),
        (
            "big-q4",
            conftest.make_hardware(gpu_total_mb=24576),
            "none",
            None,
            "Needs 19.5 GB of VRAM; Bloom may use 8.8 GB of this machine's "
            "24 GB.",
        ),
        (
            "big-q4",
            conftest.make_hardware(gpu_total_mb=0),
            "none",
            None,
            "Needs an NVIDIA GPU; this machine has none.",
        ),
    ],
)
def test_fit_says_where_a_variant_runs_or_why_not(
    the_catalog: catalog.Catalog,
    tmp_path: pathlib.Path,
    variant: str,
    machine: hardware.Hardware,
    kind: str,
    device: str | None,
    reason: str,
) -> None:
    model, found = the_catalog.variant(variant)

    fit = resolve.fit(_facts(the_catalog, tmp_path, machine), model, found)

    assert (fit.kind, fit.device, fit.reason) == (kind, device, reason)


def test_fit_ignores_what_is_loaded_but_uses_measured_usage(
    the_catalog: catalog.Catalog, tmp_path: pathlib.Path
) -> None:
    model, variant = the_catalog.variant("tiny-q8")
    facts = dataclasses.replace(
        _facts(the_catalog, tmp_path),
        need=lambda *_: ledger.Need(9500, 9500),
    )

    fit = resolve.fit(facts, model, variant)

    assert (fit.kind, fit.memory_mb) == ("cpu", 9500)


def _shipped_facts(
    tmp_path: pathlib.Path,
    gpu_mb: int,
    ram_mb: int,
    available_mb: int | None = None,
) -> resolve.Facts:
    """A machine with one GPU of `gpu_mb` and `ram_mb` of RAM.

    `available_mb` of it is available at start: all of it by default.
    """
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    available = ram_mb if available_mb is None else available_mb
    # The 379 MiB an RTX 3060's driver keeps, as on the machine measured.
    machine = conftest.make_hardware(
        gpu_total_mb=gpu_mb,
        gpu_budget_mb=gpu_mb - 379 - hardware.GPU_RESERVE_MB,
        cpu_budget_mb=available - hardware.RAM_RESERVE_MB,
    )
    machine = machine.model_copy(update={"ram_total_mb": ram_mb})
    engine = llamacpp.LlamaCpp("llama-server", process.Ports(1), tmp_path)
    return dataclasses.replace(
        _facts(shipped, tmp_path, machine),
        context=8192,
        need=engine.need,
    )


_QWEN4 = "qwen4-35b-a3b-ud-iq4_xs"
_QWEN4_TIER = [{"model": "qwen4-35b-a3b"}]


def _qwen4(facts: resolve.Facts, window: str = "") -> resolve.Fit:
    model, variant = facts.catalog.variant(_QWEN4 + window)
    return resolve.fit(facts, model, variant)


def test_qwen4_takes_131k_on_a_12_gb_gpu(tmp_path: pathlib.Path) -> None:
    facts = _shipped_facts(tmp_path, 12_288, 31 * 1024)

    plan = resolve.resolve(facts, _slot(tiers=_QWEN4_TIER))

    assert (plan.variant, plan.device) == (f"{_QWEN4}-131k", "cuda:0")
    assert (plan.context, plan.memory_mb) == (131_072, 20_947)
    assert _qwen4(facts, "-131k").reason == (
        "Runs on the Fake GPU in less than the 20.5 GB it wants for full "
        "speed, more slowly."
    )


def test_qwen4_262k_is_refused_on_a_12_gb_gpu_naming_its_smaller_window(
    tmp_path: pathlib.Path,
) -> None:
    facts = _shipped_facts(tmp_path, 12_288, 31 * 1024)
    model, variant = facts.catalog.variant(_QWEN4)

    assert _qwen4(facts).reason == (
        "Needs 11.4 GB of VRAM with its fixed 262,144-token context window; "
        "Bloom may use 11.1 GB of this machine's 12 GB."
    )
    assert resolve.instead(facts, model, variant) == (
        f"its 131,072-token variant ({_QWEN4}-131k) or a smaller model"
    )


def test_qwen4_262k_is_offered_on_a_16_gb_gpu(tmp_path: pathlib.Path) -> None:
    facts = _shipped_facts(tmp_path, 16_384, 31 * 1024)

    plan = resolve.resolve(facts, _slot(tiers=_QWEN4_TIER))

    assert _qwen4(facts).kind == "gpu"
    assert (plan.variant, plan.context) == (_QWEN4, 262_144)


def test_qwen4_is_refused_on_an_8_gb_gpu_for_its_smallest_window(
    tmp_path: pathlib.Path,
) -> None:
    facts = _shipped_facts(tmp_path, 8192, 31 * 1024)

    plan = resolve.resolve(facts, _slot(tiers=_QWEN4_TIER))

    assert _qwen4(facts, "-32k").kind == "none"
    assert plan.reason == (
        "Qwen4 35B-A3B needs 8.6 GB on the Fake GPU with its fixed "
        "32,768-token context window, which has 7.1 GB free for models."
    )


@pytest.mark.parametrize(
    ("ram_mb", "variant"),
    [
        # 131k granted 11,397 MiB keeps 4,352 + 1,024 + 858 MiB and the
        # 9,550 of experts the grant leaves out: 15,784, plus the reserve,
        # within three quarters of the machine.
        (22_411, f"{_QWEN4}-131k"),
        (22_410, f"{_QWEN4}-32k"),
    ],
)
def test_qwen4_takes_the_largest_window_whose_experts_ram_holds(
    tmp_path: pathlib.Path, ram_mb: int, variant: str
) -> None:
    facts = _shipped_facts(tmp_path, 12_288, ram_mb)

    plan = resolve.resolve(facts, _slot(tiers=_QWEN4_TIER))

    assert plan.variant == variant


def test_qwen4_is_refused_where_ram_cannot_hold_its_experts(
    tmp_path: pathlib.Path,
) -> None:
    facts = _shipped_facts(tmp_path, 12_288, 12 * 1024)

    fit = _qwen4(facts, "-32k")
    plan = resolve.resolve(facts, _slot(tiers=_QWEN4_TIER))

    assert fit.kind == "none"
    assert fit.reason == (
        "Needs 12.7 GB of RAM beside the GPU to keep its weights at hand; "
        "Bloom may use 8 GB of this machine's 12 GB."
    )
    assert plan.status == "unsatisfied"
    assert plan.reason == (
        "Qwen4 35B-A3B needs 12.7 GB of RAM beside the GPU to keep its "
        "weights at hand; Bloom may use 8 GB of this machine's 12 GB."
    )


def test_a_ram_refusal_gives_mib_where_gb_would_read_the_same(
    tmp_path: pathlib.Path,
) -> None:
    # 131k keeps 15,784 MiB beside the GPU; Bloom may use one MiB less.
    facts = _shipped_facts(tmp_path, 12_288, 22_410)

    fit = _qwen4(facts, "-131k")

    assert fit.reason == (
        "Needs 15,784 MiB of RAM beside the GPU to keep its weights at hand; "
        "Bloom may use 15,783 MiB of this machine's 21.9 GB."
    )


def _shipped_need(
    tmp_path: pathlib.Path,
) -> Callable[[catalog.Variant, str, int], ledger.Need]:
    """Each shipped variant's need from its own engine."""
    images = sdcpp.SdCpp("sd-server", None, tmp_path, None, tmp_path)
    chats = llamacpp.LlamaCpp("llama-server", process.Ports(1), tmp_path)
    return lambda v, kind, context: (
        images if v.engine == "sdcpp" else chats
    ).need(v, kind, context)


@pytest.mark.parametrize(
    ("ram_gib", "refused"),
    [
        (
            16,
            {
                "flux.1-schnell-q8_0",
                "flux.1-dev-q8_0",
                "flux.2-klein-9b-q8_0",
                "qwen-image-q4_0",
                f"{_QWEN4}-32k",
                f"{_QWEN4}-131k",
            },
        ),
        (24, set()),
        (31, set()),
        (32, set()),
    ],
)
def test_variants_whose_ram_a_host_cannot_hold_are_not_offered(
    tmp_path: pathlib.Path, ram_gib: int, refused: set[str]
) -> None:
    # Beside a 12 GB card; the 262k window never fits its VRAM.
    facts = _shipped_facts(tmp_path, 12_288, ram_gib * 1024)
    facts = dataclasses.replace(facts, need=_shipped_need(tmp_path))
    found = {
        variant.id
        for model in facts.catalog.models.values()
        for variant in model.variants
        if (variant.engine == "sdcpp" or variant.id.startswith(_QWEN4))
        and variant.id != _QWEN4
        and resolve.fit(facts, model, variant).kind == "none"
    }

    assert found == refused


def test_a_16_gb_host_hears_how_much_ram_models_may_use(
    tmp_path: pathlib.Path,
) -> None:
    facts = _shipped_facts(tmp_path, 12_288, 16_000)
    facts = dataclasses.replace(facts, need=_shipped_need(tmp_path))
    model, variant = facts.catalog.variant("flux.1-schnell-q8_0")

    assert resolve.fit(facts, model, variant).reason == (
        "Needs 12.4 GB of RAM beside the GPU to keep its weights at hand; "
        "Bloom may use 10.7 GB of this machine's 15.6 GB."
    )


def test_what_ran_when_the_manager_started_does_not_change_what_fits(
    tmp_path: pathlib.Path,
) -> None:
    # 31 GB, of which an IDE, a browser and a build held 16 at start.
    facts = _shipped_facts(tmp_path, 12_288, 31 * 1024, available_mb=15_000)
    model, variant = facts.catalog.variant(f"{_QWEN4}-131k")

    plan = resolve.resolve(facts, _slot(tiers=_QWEN4_TIER))

    assert plan.variant == f"{_QWEN4}-131k"
    # A bound model is placed on every request: it is not refused either.
    assert resolve.placements(facts, model, variant)


def test_an_admin_cap_on_ram_bounds_what_fits(tmp_path: pathlib.Path) -> None:
    facts = _shipped_facts(tmp_path, 12_288, 31 * 1024)
    facts = dataclasses.replace(facts, ram_cap_mb=15_000)

    plan = resolve.resolve(facts, _slot(tiers=_QWEN4_TIER))

    assert plan.variant == f"{_QWEN4}-32k"


def test_a_refusal_gives_mib_where_gb_would_read_the_same(
    tmp_path: pathlib.Path,
) -> None:
    # 10,027 MiB needed, 10,000 there: both 9.8 GB.
    facts = _shipped_facts(tmp_path, 10_000 + 379 + 512, 31 * 1024)

    assert _qwen4(facts, "-131k").reason == (
        "Needs 10,027 MiB of VRAM with its fixed 131,072-token context "
        "window; Bloom may use 10,000 MiB of this machine's 10.6 GB."
    )


def test_a_fixed_window_is_the_context_whatever_the_setting(
    tmp_path: pathlib.Path,
) -> None:
    facts = _shipped_facts(tmp_path, 12_288, 31 * 1024)
    model, variant = facts.catalog.variant(f"{_QWEN4}-32k")

    assert resolve.context_for(facts, model, variant) == 32_768
