"""Tests of the ledger: what a placement holds for a grant."""

import pathlib
from typing import Any

from app import catalog
from app import config
from app import ledger
from app.engines import llamacpp
from app.engines import sdcpp
from app.engines import speech


def test_below_its_want_ram_falls_on_a_line_from_the_least() -> None:
    gpu = ledger.Placement("cuda:0", ledger.Need(10_000, 2560, 2560, 8040))

    assert ledger.needs(gpu, 10_000) == {"cuda:0": 10_000, "cpu": 2560}
    # Not 1 MiB of RAM freed per MiB granted: measured, it frees less.
    assert ledger.needs(gpu, 6280) == {"cuda:0": 6280, "cpu": 5300}
    assert ledger.needs(gpu, 2560) == {"cuda:0": 2560, "cpu": 8040}


def test_without_a_measured_least_what_the_grant_leaves_out_is_in_ram() -> None:
    gpu = ledger.Placement("cuda:0", ledger.Need(10_000, 4000, 1000))

    assert ledger.needs(gpu, 10_000) == {"cuda:0": 10_000, "cpu": 1000}
    assert ledger.needs(gpu, 7000) == {"cuda:0": 7000, "cpu": 4000}


def test_on_the_cpu_a_requests_ram_is_held_beside_the_grant() -> None:
    cpu = ledger.Placement("cpu", ledger.Need(7000, 7000, 1100))

    assert ledger.needs(cpu, 7000) == {"cpu": 8100}


def _engines() -> dict[str, Any]:
    directory = pathlib.Path(".")
    return {
        "llamacpp": llamacpp.LlamaCpp("llama-server", None, directory),
        "sdcpp": sdcpp.SdCpp("sd-server", None, directory, None, directory),
        "speech": speech.Speech(None, directory),
    }


def test_every_shipped_cpu_need_holds_its_grant_alone() -> None:
    # The CPU's `ram_mb` is what a request adds: none for a model alone,
    # nor for reference pictures, which raise only a GPU's least.
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    engines = _engines()
    checked = set()
    for model in shipped.models.values():
        for variant in model.variants:
            engine = engines[variant.engine]
            need = engine.need(variant, "cpu", 4096)
            spec = ledger.LoadSpec(
                variant.id,
                variant.engine,
                (ledger.Placement("cpu", need),),
                300,
            )
            if variant.engine == "sdcpp":
                spec = sdcpp.for_references(spec, variant.memory, 4)
            (placement,) = spec.placements

            for grant in (placement.need.min_mb, placement.need.want_mb):
                assert ledger.needs(placement, grant) == {"cpu": grant}
            checked.add(variant.engine)
    assert checked == set(engines)
