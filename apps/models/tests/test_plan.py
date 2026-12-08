"""Tests of `plan.plan()`, in the order of the ladder it walks.

Each builds a ledger and readings by hand: `plan()` is pure, so no engine,
clock or event loop is involved.
"""

import copy
import dataclasses
import pathlib
import random
import types

import psutil
import pytest

from app import catalog
from app import config
from app import hardware
from app import ledger
from app import plan
from app.engines import sdcpp

_NOW = 1000.0
_WARM_FOR = 60.0
_COLD = 0.0
_WARM = _NOW - 10


def _spec(
    key: str,
    want: int,
    least: int | None = None,
    devices: tuple[str, ...] = ("cuda:0",),
    ram: int = 0,
) -> ledger.LoadSpec:
    return ledger.LoadSpec(
        key=key,
        engine="fake",
        placements=tuple(
            ledger.Placement(
                device,
                ledger.Need(want, want)
                if device == "cpu"
                else ledger.Need(want, least or want, ram),
            )
            for device in devices
        ),
        keep_alive=300,
    )


def _instance(
    key: str,
    grant: int,
    *,
    last_used: float = _COLD,
    busy: int = 0,
    pinned: bool = False,
    spec: ledger.LoadSpec | None = None,
    device: str = "cuda:0",
) -> ledger.Instance:
    spec = spec or _spec(key, grant, devices=(device,))
    return ledger.Instance(
        spec=spec,
        placement=next(p for p in spec.placements if p.device == device),
        state=ledger.State.READY,
        reserved_mb=grant,
        busy=busy,
        pinned=pinned,
        last_used=last_used,
    )


def _reading(
    capacity: int,
    *,
    reach: int | None = None,
    others: int = 0,
    frees: dict[str, int] | None = None,
) -> ledger.Reading:
    """A device with `capacity` for models now, other programs' use apart."""
    return ledger.Reading(
        sure_mb=capacity,
        settled_mb=capacity,
        reach_mb=capacity if reach is None else reach,
        others_mb=others,
        frees_mb=frees or {},
    )


def _readings(
    gpu: int = 10_000, cpu: int = 100_000, others: int = 0
) -> dict[str, ledger.Reading]:
    return {"cuda:0": _reading(gpu, others=others), "cpu": _reading(cpu)}


def _plan(
    spec: ledger.LoadSpec,
    instances: list[ledger.Instance],
    readings: dict[str, ledger.Reading | None] | None = None,
) -> plan.Plan:
    return plan.plan(
        spec,
        instances,
        readings or _readings(),
        _NOW,
        warm_for=_WARM_FOR,
    )


def test_reuses_a_loaded_instance_that_has_its_want() -> None:
    b = _instance("b", 6000)

    decided = _plan(b.spec, [b])

    assert decided.step is plan.Step.REUSE
    assert decided.grant_mb == 6000


def test_free_memory_grants_the_whole_want() -> None:
    decided = _plan(_spec("b", 6000, 2000), [_instance("a", 3000)])

    assert decided.step is plan.Step.FREE
    assert decided.grant_mb == 6000
    assert decided.victims == ()
    assert decided.notes == ()


def test_cold_instances_are_evicted_before_anything_is_shrunk() -> None:
    a = _instance("a", 6000)

    decided = _plan(_spec("b", 6000, 2000), [a])

    assert decided.step is plan.Step.EVICT
    assert decided.grant_mb == 6000
    assert decided.victims == (a,)


@pytest.mark.parametrize(
    "neighbour",
    [
        {"last_used": _WARM},
        {"busy": 1},
        {"pinned": True},
    ],
    ids=["warm", "busy", "pinned"],
)
def test_shrinks_next_to_a_warm_busy_or_pinned_instance(
    neighbour: dict[str, object],
) -> None:
    a = _instance("a", 6000, **neighbour)

    decided = _plan(_spec("b", 6000, 2000), [a])

    assert decided.step is plan.Step.SHRINK
    assert decided.grant_mb == 4000
    assert decided.victims == ()
    # What it shares the device with is said when asked (`notes`).
    assert decided.notes == ()


def test_a_shrink_first_evicts_every_cold_instance_on_the_device() -> None:
    cold = _instance("cold", 1000)
    warm = _instance("warm", 6000, last_used=_WARM)

    decided = _plan(_spec("b", 6000, 2000), [cold, warm])

    assert decided.step is plan.Step.SHRINK
    assert decided.grant_mb == 4000
    assert decided.victims == (cold,)


def test_short_of_ram_alone_it_evicts_nothing_cold_from_the_gpu() -> None:
    cold = _instance("cold", 2000)
    warm = _instance("warm", 2000, last_used=_WARM, device="cpu")

    # The GPU has room for its want; RAM has 500 of the 1,000 it needs.
    decided = _plan(
        _spec("b", 4000, 2000, ram=1000), [cold, warm], _readings(cpu=2500)
    )

    assert decided.step is plan.Step.EVICT_WARM
    assert decided.grant_mb == 4000
    assert decided.victims == (warm,)


def test_warm_instances_are_evicted_when_not_even_the_least_fits() -> None:
    older = _instance("older", 5000, last_used=_WARM - 20)
    newer = _instance("newer", 4500, last_used=_WARM)

    decided = _plan(_spec("b", 6000, 2000), [older, newer])

    # One eviction makes room for 5.5 GB: enough, next to the other.
    assert decided.step is plan.Step.EVICT_WARM
    assert decided.victims == (older,)
    assert decided.grant_mb == 5500


def test_a_model_that_cannot_shrink_evicts_warm_instances() -> None:
    a = _instance("a", 6000, last_used=_WARM)

    decided = _plan(_spec("chat", 6000), [a])

    assert decided.step is plan.Step.EVICT_WARM
    assert decided.grant_mb == 6000
    assert decided.victims == (a,)


def test_what_a_grant_leaves_out_must_fit_in_ram() -> None:
    a = _instance("a", 6000, last_used=_WARM)
    spec = _spec("b", 6000, 2000, ram=500)

    roomy = _plan(spec, [a], _readings(cpu=2500))
    tight = _plan(spec, [a], _readings(cpu=2000))

    # 4.0 GB on the GPU keeps 500 + 2000 MiB in RAM.
    assert roomy.step is plan.Step.SHRINK
    assert roomy.grant_mb == 4000
    # With RAM for 2000, the GPU must take it whole.
    assert tight.step is plan.Step.EVICT_WARM
    assert tight.grant_mb == 6000
    assert tight.victims == (a,)


def _picture() -> ledger.Instance:
    """A warm picture model holding 8 GB of the GPU's 10; it runs in 5."""
    spec = _spec("picture", 8000, 5000)
    return _instance("picture", 8000, last_used=_WARM, spec=spec)


def test_a_warm_model_it_evicts_is_left_room_to_come_back() -> None:
    picture = _picture()

    decided = _plan(_spec("chat", 8000, 4000), [picture])

    # Its want would evict the picture back at its next turn; at 5 GB,
    # less what the driver will hold for it unlisted, the picture comes
    # back beside it at its least.
    assert decided.step is plan.Step.EVICT_WARM
    assert decided.victims == (picture,)
    assert decided.grant_mb == 5000 - plan._UNLISTED_MB


def test_no_room_is_left_where_the_two_would_not_fit_together() -> None:
    # Its least and the picture's are more than the GPU has.
    tight = _plan(_spec("chat", 8000, 6000), [_picture()])
    # Both fit on the GPU, but not in RAM: at 5 GB the chat leaves 3 GB of
    # its want there, and the picture at its least 3 GB of its own.
    short = _plan(_spec("chat", 8000, 4000), [_picture()], _readings(cpu=5000))

    assert (tight.step, tight.grant_mb) == (plan.Step.EVICT_WARM, 8000)
    assert (short.step, short.grant_mb) == (plan.Step.EVICT_WARM, 8000)


def test_room_is_left_only_for_what_comes_back_on_the_same_gpu() -> None:
    # Evicted for its RAM, a model on another GPU comes back there.
    other = _instance(
        "other",
        2000,
        last_used=_WARM - 20,
        spec=_spec("other", 2000, devices=("cuda:1",), ram=3000),
        device="cuda:1",
    )
    picture = _picture()

    # At 5 GB (less what the driver holds unlisted) the chat keeps 4 GB in
    # RAM and the picture 3: all there are.
    decided = _plan(
        _spec("chat", 8000, 4000, ram=1000),
        [other, picture],
        _readings(cpu=7000 + plan._UNLISTED_MB),
    )

    assert decided.step is plan.Step.EVICT_WARM
    assert set(decided.victims) == {other, picture}
    assert decided.grant_mb == 5000 - plan._UNLISTED_MB


def _experts() -> ledger.LoadSpec:
    """Qwen4 35B-A3B at 131,072 tokens: its experts may run from RAM."""
    need = ledger.Need(20_947, 10_027, 6234, regrows=False)
    return ledger.LoadSpec(
        key="qwen4",
        engine="fake",
        placements=(ledger.Placement("cuda:0", need),),
        keep_alive=300,
    )


@pytest.mark.parametrize(
    ("neighbour", "gpu", "step", "grant"),
    [
        # 24 GB: next to a warm model, with fewer experts on the GPU.
        ({"last_used": _WARM}, 24_064, plan.Step.SHRINK, 20_064),
        # 12 GB: not even its least fits next to it, so the model goes.
        ({"last_used": _WARM}, 11_397, plan.Step.EVICT_WARM, 11_397),
        ({"busy": 1}, 11_397, plan.Step.WAIT, 0),
        ({}, 24_064, plan.Step.EVICT, 20_947),
    ],
    ids=["shrink", "evict-warm", "wait", "evict-cold"],
)
def test_a_mixture_of_experts_shares_a_gpu_by_the_ladder(
    neighbour: dict[str, object], gpu: int, step: plan.Step, grant: int
) -> None:
    chat = _instance("chat", 4000, **neighbour)

    decided = _plan(_experts(), [chat], _readings(gpu=gpu, cpu=30_000))

    assert (decided.step, decided.grant_mb) == (step, grant)
    if grant:
        # The experts the grant leaves out are reserved in RAM.
        assert ledger.needs(decided.placement, grant)["cpu"] == (
            6234 + 20_947 - grant
        )


def test_an_instance_that_would_lose_its_state_is_not_regrown() -> None:
    spec = _experts()
    short = _instance("qwen4", 11_397, spec=spec)

    # Room for all it wants, but a restart would lose its KV cache.
    decided = _plan(spec, [short], _readings(gpu=24_064, cpu=30_000))

    assert decided.step is plan.Step.REUSE
    assert decided.grant_mb == 11_397


def test_a_free_second_gpu_beats_shrinking_on_the_first() -> None:
    spec = _spec("b", 6000, 2000, devices=("cuda:0", "cuda:1"))
    warm = _instance("a", 6000, last_used=_WARM)

    decided = _plan(spec, [warm], {**_readings(), "cuda:1": _reading(10_000)})

    assert decided.step is plan.Step.FREE
    assert decided.placement.device == "cuda:1"
    assert decided.grant_mb == 6000


def test_a_free_second_gpu_beats_evicting_a_warm_model() -> None:
    spec = _spec("chat", 6000, devices=("cuda:0", "cuda:1"))
    warm = _instance("a", 6000, last_used=_WARM)

    decided = _plan(spec, [warm], {**_readings(), "cuda:1": _reading(10_000)})

    assert decided.step is plan.Step.FREE
    assert decided.placement.device == "cuda:1"
    assert decided.victims == ()


def test_tries_every_gpu_before_it_waits() -> None:
    spec = _spec("b", 6000, devices=("cuda:0", "cuda:1", "cpu"))
    busy = _instance("a", 9000, busy=1)
    readings = {
        **_readings(),
        "cuda:1": _reading(10_000),
    }

    decided = _plan(spec, [busy], readings)

    assert decided.step is plan.Step.FREE
    assert decided.placement.device == "cuda:1"
    assert decided.notes == ()


def test_waits_for_a_busy_gpu_rather_than_use_the_cpu() -> None:
    a = _instance("a", 9000, busy=1)

    decided = _plan(_spec("b", 6000, 2000, devices=("cuda:0", "cpu")), [a])

    assert decided.step is plan.Step.WAIT


def test_waits_for_busy_gpus_rather_than_use_the_cpu() -> None:
    spec = _spec("b", 6000, devices=("cuda:0", "cuda:1", "cpu"))
    on_0 = _instance("a", 9000, busy=1)
    on_1 = _instance("c", 9000, busy=1, device="cuda:1")
    readings = {
        **_readings(),
        "cuda:1": _reading(10_000),
    }

    assert _plan(spec, [on_0, on_1], readings).step is plan.Step.WAIT


def test_a_pinned_instance_is_counted_once_in_what_could_ever_fit() -> None:
    pinned = _instance("p", 4000, pinned=True)
    busy = _instance("q", 4000, busy=1)
    # Where the driver cannot attribute memory and "p" was not measured,
    # it is counted at none in `sure_mb`, and at its whole grant once gone.
    readings = {
        "cuda:0": _reading(9_776, reach=11_776, frees={"p": 4000}),
        "cpu": _reading(100_000),
    }

    decided = _plan(
        _spec("r", 5000, devices=("cuda:0", "cpu")), [pinned, busy], readings
    )

    assert decided.step is plan.Step.WAIT


def test_the_cpu_only_when_the_gpu_can_never_hold_the_least() -> None:
    a = _instance("a", 9000, pinned=True)

    decided = _plan(_spec("b", 6000, 2000, devices=("cuda:0", "cpu")), [a])

    assert decided.step is plan.Step.SLOWER
    assert decided.placement.device == "cpu"
    assert decided.grant_mb == 6000
    assert [note.code for note in decided.notes] == ["cpu"]
    assert decided.notes[0].message == (
        "Runs on the CPU, slowly: it needs at least 2.0 GB on the GPU, where "
        "pinned models hold 8.8 GB, leaving 1.0 GB."
    )


def test_an_unreadable_gpu_is_passed_over_and_named() -> None:
    readings = {"cuda:0": None, "cpu": _reading(100_000)}

    slower = _plan(_spec("b", 6000, devices=("cuda:0", "cpu")), [], readings)
    refused = _plan(_spec("b", 6000), [], readings)

    assert slower.step is plan.Step.SLOWER
    assert slower.notes[0].message == (
        "Runs on the CPU, slowly: Bloom cannot read the GPU (the driver did "
        "not answer)."
    )
    assert refused.step is plan.Step.REFUSE
    assert refused.causes == {"unreadable"}
    assert refused.reason == (
        "Bloom cannot read the GPU (the driver did not answer)"
    )


def test_a_gpu_among_several_is_named_as_people_tell_it_apart() -> None:
    readings = {"cuda:0": _reading(4000), "cuda:1": None, "cpu": _reading(0)}
    names = {"cuda:0": "GPU 1 (RTX 3060)", "cuda:1": "GPU 2 (RTX 4090)"}

    refused = plan.plan(
        _spec("b", 6000, devices=("cuda:0", "cuda:1")),
        [],
        readings,
        _NOW,
        warm_for=_WARM_FOR,
        names=names,
    )

    assert refused.reason == (
        "it needs 5.9 GB on GPU 1 (RTX 3060), which has 3.9 GB for models; "
        "Bloom cannot read GPU 2 (RTX 4090) (the driver did not answer)"
    )


def test_refuses_when_no_placement_can_ever_hold_it() -> None:
    a = _instance("a", 9000, pinned=True)

    decided = _plan(_spec("b", 6000, 2000), [a])

    assert decided.step is plan.Step.REFUSE
    assert decided.causes == {"pinned"}
    assert decided.reason == (
        "it needs at least 2.0 GB on the GPU, where pinned models hold "
        "8.8 GB, leaving 1.0 GB"
    )


def test_a_refusal_names_even_a_small_pinned_model() -> None:
    pinned = _instance("p", 300, pinned=True)

    decided = _plan(_spec("b", 3900), [pinned], _readings(gpu=4000))

    assert decided.step is plan.Step.REFUSE
    assert decided.causes == {"pinned"}
    assert decided.reason == (
        "it needs 3.8 GB on the GPU, where pinned models hold 0.3 GB, "
        "leaving 3.6 GB"
    )


def test_a_refusal_gives_mib_where_gb_would_read_the_same() -> None:
    pinned = _instance("p", 400, pinned=True)

    decided = _plan(_spec("b", 11_000), [pinned], _readings(gpu=11_397))

    # Both read 10.7 GB, which would say nothing of the shortfall.
    assert decided.step is plan.Step.REFUSE
    assert decided.reason == (
        "it needs 11,000 MiB on the GPU, where pinned models hold 0.4 GB, "
        "leaving 10,997 MiB"
    )


def test_a_refusal_for_want_of_ram_says_so() -> None:
    readings = {
        "cuda:0": _reading(10_000),
        "cpu": _reading(2048, others=19_968),
    }

    decided = _plan(_spec("b", 4000, ram=3000), [], readings)

    assert decided.step is plan.Step.REFUSE
    assert decided.causes == {"others"}
    assert decided.reason == (
        "it needs 2.9 GB of RAM, where other programs use 19.5 GB, leaving "
        "2.0 GB"
    )


def test_regrows_an_instance_that_could_have_15_percent_more() -> None:
    spec = _spec("b", 6000, 2000)
    b = _instance("b", 4000, spec=spec)

    decided = _plan(spec, [b], _readings(gpu=7000))

    assert decided.step is plan.Step.RESTART
    assert decided.grant_mb == 6000
    assert decided.victims == (b,)


def test_a_regrow_never_unloads_a_neighbour_even_a_cold_one() -> None:
    spec = _spec("b", 6000, 2000)
    b = _instance("b", 4000, spec=spec)
    a = _instance("a", 2000)

    decided = _plan(spec, [b, a], _readings(gpu=7000))

    # Unloading it would undo the share at its next request.
    assert decided.step is plan.Step.REUSE


def test_does_not_regrow_for_less_than_15_percent_more() -> None:
    spec = _spec("b", 6000, 2000)
    b = _instance("b", 4000, spec=spec)
    a = _instance("a", 5600, last_used=_WARM)

    decided = _plan(spec, [b, a])

    # 4.4 GB is 10 % more.
    assert decided.step is plan.Step.REUSE
    assert decided.grant_mb == 4000


def test_regrows_into_what_is_free_next_to_a_warm_instance() -> None:
    spec = _spec("b", 6000, 2000)
    b = _instance("b", 2000, spec=spec)
    a = _instance("a", 7000, last_used=_WARM)

    decided = _plan(spec, [b, a])

    assert decided.step is plan.Step.RESTART
    assert decided.grant_mb == 3000
    assert decided.victims == (b,)


def test_a_regrow_never_evicts_a_warm_instance() -> None:
    spec = _spec("b", 8000, 2000, ram=600)
    b = _instance("b", 4000, spec=spec)
    c = _instance("c", 4000, spec=_spec("c", 4000, ram=1324), last_used=_WARM)

    # RAM has become tight: 4.5 GB on the GPU would need "c" gone.
    decided = _plan(spec, [b, c], _readings(gpu=10_000, cpu=3000))

    assert decided.step is plan.Step.REUSE


@pytest.mark.parametrize(
    "state", [{"busy": 1}, {"pinned": True}], ids=["busy", "pinned"]
)
def test_a_busy_or_pinned_instance_is_not_regrown(
    state: dict[str, object],
) -> None:
    spec = _spec("b", 6000, 2000)
    b = _instance("b", 2000, spec=spec, **state)

    assert _plan(spec, [b]).step is plan.Step.REUSE


def test_a_request_needing_more_than_the_grant_restarts_it_larger() -> None:
    b = _instance("b", 2000, spec=_spec("b", 6000, 2000))
    a = _instance("a", 5000, last_used=_WARM)

    # Reference pictures raise this request's least to 4 GB.
    pictures = _spec("b", 6000, 4000)
    decided = _plan(pictures, [b, a], _readings(gpu=9000))

    assert decided.step is plan.Step.RESTART
    assert decided.grant_mb == 4000
    assert decided.victims == (b,)
    assert decided.spec == pictures
    assert decided.placement == pictures.placements[0]
    # If it fails to start so, it starts again as it was.
    assert decided.fallback is b


def test_a_request_needing_more_than_the_grant_waits_while_it_is_busy() -> None:
    b = _instance("b", 2000, spec=_spec("b", 6000, 2000), busy=1)

    decided = _plan(_spec("b", 6000, 4000), [b])

    assert decided.step is plan.Step.WAIT


def test_a_request_within_the_grant_reuses_it() -> None:
    b = _instance("b", 4000, spec=_spec("b", 6000, 2000))
    a = _instance("a", 5000, last_used=_WARM)

    decided = _plan(_spec("b", 6000, 4000), [b, a], _readings(gpu=9000))

    assert decided.step is plan.Step.REUSE


def test_an_instance_seen_to_hold_more_than_its_want_is_reused() -> None:
    b = _instance("b", 6000, spec=_spec("b", 6000))
    a = _instance("a", 4000, last_used=_WARM)

    # What it held after its load is its want from its next load on.
    decided = _plan(_spec("b", 6500), [b, a])

    assert decided.step is plan.Step.REUSE


def _with_ram(least: int) -> ledger.LoadSpec:
    """A spec that holds 5 GB of RAM at its least, 1 GB at its want."""
    need = ledger.Need(6000, least, 1000, 5000)
    return ledger.LoadSpec(
        "b", "fake", (ledger.Placement("cuda:0", need),), 300
    )


def test_a_request_within_the_grant_holds_the_ram_it_needs_in_place() -> None:
    b = _instance("b", 4000, spec=_with_ram(2000), last_used=_WARM)
    assert ledger.held(b, "cpu") == 3000
    pictures = _with_ram(4000)

    decided = _plan(pictures, [b])

    # At its own least it holds 5 GB of RAM, not 3: no restart needed.
    assert decided.step is plan.Step.REUSE
    assert decided.spec == pictures
    assert ledger.needs(decided.placement, decided.grant_mb)["cpu"] == 5000


def test_ram_is_held_in_place_while_other_programs_crowd_the_gpu() -> None:
    b = _instance("b", 4000, spec=_with_ram(2000), last_used=_WARM)

    # Other programs took a little of what it holds on the GPU since.
    decided = _plan(_with_ram(4000), [b], _readings(gpu=3900))

    assert decided.step is plan.Step.REUSE


def test_without_ram_for_it_in_place_the_instance_restarts_larger() -> None:
    b = _instance("b", 4000, spec=_with_ram(2000))

    decided = _plan(_with_ram(4000), [b], _readings(gpu=10_000, cpu=4000))

    assert decided.step is plan.Step.RESTART
    assert decided.grant_mb == 6000


def _klein(cpu: bool = False) -> tuple[ledger.LoadSpec, ledger.LoadSpec]:
    """FLUX.2 klein 4B q4 as shipped, and as asked with two references.

    Args:
        cpu: Whether it may also run on the CPU.
    """
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    _, variant = shipped.variant("flux.2-klein-4b-q4_0")
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )
    placements = [ledger.Placement("cuda:0", engine.need(variant, "cuda", 0))]
    if cpu:
        placements.append(
            ledger.Placement("cpu", engine.need(variant, "cpu", 0))
        )
    spec = ledger.LoadSpec("klein", "sdcpp", tuple(placements), 300)
    return spec, sdcpp.for_references(spec, variant.memory, 2)


def _qwen(last_used: float, busy: int = 0) -> ledger.Instance:
    spec = ledger.LoadSpec(
        "qwen",
        "llamacpp",
        (ledger.Placement("cuda:0", ledger.Need(12_000, 8821, 2000)),),
        300,
    )
    return _instance("qwen", 8821, spec=spec, last_used=last_used, busy=busy)


@pytest.mark.parametrize(
    ("neighbours", "gpu", "step", "grant"),
    [
        ((_qwen(_WARM),), _reading(11_397), plan.Step.EVICT_WARM, 7856),
        ((_qwen(_COLD),), _reading(11_397), plan.Step.EVICT, 7856),
        ((_qwen(_NOW, busy=1),), _reading(11_397), plan.Step.WAIT, 0),
        ((), _reading(3000, reach=11_397, others=8397), plan.Step.WAIT, 0),
    ],
    ids=["warm", "cold", "busy", "other-programs"],
)
def test_a_request_needing_more_is_planned_as_a_first_load(
    neighbours: tuple[ledger.Instance, ...],
    gpu: ledger.Reading,
    step: plan.Step,
    grant: int,
) -> None:
    spec, two = _klein()
    klein = _instance("klein", 2568, spec=spec, last_used=_WARM)
    readings = {"cuda:0": gpu, "cpu": _reading(28_000)}

    fresh = _plan(two, list(neighbours), readings)
    loaded = _plan(two, [*neighbours, klein], readings)

    # Two reference pictures cannot run in what klein holds: the memory is
    # a need, as for a first load, whether or not klein is loaded.
    assert (fresh.step, fresh.grant_mb) == (step, grant)
    if step is plan.Step.WAIT:
        assert loaded.step is plan.Step.WAIT
    else:
        assert loaded.step is plan.Step.RESTART
        assert loaded.grant_mb == grant
        assert loaded.victims == (klein, *fresh.victims)
        assert loaded.fallback is klein


def _klein_q8() -> tuple[ledger.LoadSpec, catalog.Memory]:
    """FLUX.2 klein 4B q8 as shipped, on one GPU, and its memory."""
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    _, variant = shipped.variant("flux.2-klein-4b-q8_0")
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )
    need = engine.need(variant, "cuda", 0)
    spec = ledger.LoadSpec(
        "klein", "sdcpp", (ledger.Placement("cuda:0", need),), 300
    )
    return spec, variant.memory


def _qwen4(grant: int, **state: object) -> ledger.Instance:
    """Qwen4 35B-A3B at 32k as shipped: its experts may run from RAM.

    At its least, 8,807 on the GPU, it holds 15,618 of RAM.
    """
    spec = ledger.LoadSpec(
        "qwen",
        "llamacpp",
        (ledger.Placement("cuda:0", ledger.Need(19_727, 8807, 4698)),),
        300,
    )
    return _instance("qwen", grant, spec=spec, **state)


def test_klein_q8_shares_a_12_gb_card_with_qwen4_until_a_reference() -> None:
    text, memory = _klein_q8()
    one = sdcpp.for_references(text, memory, 1)
    qwen = _qwen4(8807, last_used=_WARM)
    readings = {"cuda:0": _reading(11_397), "cpu": _reading(28_000)}

    # Pictures without references fit beside it: no load either way.
    beside = _plan(text, [qwen], readings)
    assert beside.step is plan.Step.SHRINK
    assert beside.victims == ()
    klein = _instance("klein", beside.grant_mb, spec=text, last_used=_WARM)
    assert _plan(text, [qwen, klein], readings).step is plan.Step.REUSE

    # One reference needs 3,072: planned as a first load, Qwen4 unloaded.
    assert one.placements[0].need.min_mb == 3072
    decided = _plan(one, [qwen, klein], readings)
    assert decided.step is plan.Step.RESTART
    assert decided.victims == (klein, qwen)
    assert decided.grant_mb == text.placements[0].need.want_mb


@pytest.mark.parametrize(("ram", "settles"), [(23_422, False), (23_423, True)])
def test_the_default_pair_shares_only_where_ram_holds_both_at_their_least(
    ram: int, settles: bool
) -> None:
    """Qwen4 32k and klein 4B q8 on a 12 GB card, by what RAM holds.

    klein takes what Qwen4's least leaves, less the 16 MiB the driver
    holds for it unlisted: 2,566. Together (8,807 + 2,566 on the GPU) they
    hold 15,618 + 7,805 = 23,423 MiB of RAM.
    """
    text, _ = _klein_q8()
    readings = {"cuda:0": _reading(11_389), "cpu": _reading(ram)}
    qwen = _qwen4(11_389, last_used=_WARM)

    # Qwen4 holds the GPU and cannot shrink in place: klein unloads it.
    klein = _plan(text, [qwen], readings)

    assert klein.step is plan.Step.EVICT_WARM
    assert klein.victims == (qwen,)
    if not settles:
        # RAM cannot hold both: no room is kept for Qwen4 to come back.
        assert klein.grant_mb == 9610
        assert klein.room_for == ()
        return
    # Room is kept for Qwen4 to come back at its least, and it does,
    # though the driver then holds 12 MiB for klein that the reading counts
    # as other programs'.
    assert klein.grant_mb == 2566
    assert klein.room_for == (qwen,)
    loaded = _instance("klein", 2566, spec=text, last_used=_WARM)
    resident = {**readings, "cuda:0": _reading(11_389 - 12)}
    back = _plan(qwen.spec, [loaded], resident)
    assert (back.step, back.grant_mb, back.victims) == (
        plan.Step.SHRINK,
        8811,
        (),
    )


def test_the_room_left_for_a_model_is_not_taken_back_while_it_is_warm() -> None:
    text, _ = _klein_q8()
    readings = {"cuda:0": _reading(11_389), "cpu": _reading(28_000)}
    qwen = _qwen4(11_389, last_used=_WARM)
    first = _plan(text, [qwen], readings)
    assert first.room_for == (qwen,)
    klein = _instance("klein", first.grant_mb, spec=text, last_used=_WARM)
    klein.room_for = first.room_for

    # A second picture before the chat: the GPU is free, but not klein's.
    again = _plan(text, [klein], readings)
    back = _plan(qwen.spec, [klein], readings)

    assert again.step is plan.Step.REUSE
    assert (back.step, back.grant_mb, back.victims) == (
        plan.Step.SHRINK,
        8823,
        (),
    )
    # Once Qwen4 is cold, or loaded again, it is no longer awaited.
    assert plan.awaited(klein, [klein], _NOW, _WARM_FOR) == (qwen,)
    reloaded = _instance("qwen", 8807, spec=qwen.spec)
    assert plan.awaited(klein, [klein, reloaded], _NOW, _WARM_FOR) == ()
    cold = copy.copy(qwen)
    cold.last_used = _COLD
    klein.room_for = (cold,)
    assert _plan(text, [klein], readings).step is plan.Step.RESTART


class _Engine:
    """An engine's process, without children."""

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def children(self, recursive: bool) -> list:
        del recursive  # Unused.
        return []


def _ram(
    proc: pathlib.Path,
    others: int,
    engines: dict[ledger.Instance, tuple[int, int, int]],
) -> ledger.Reading:
    """RAM of the GPU run's machine, read as the scheduler reads it.

    Args:
        proc: Where to write each engine's `/proc/<pid>/status`.
        others: What other programs use.
        engines: Each instance's RSS: anonymous, file-backed, shared.
    """
    held = {}
    for pid, (instance, (anon, files, shmem)) in enumerate(engines.items()):
        instance.handle = types.SimpleNamespace(pid=pid, exited=False)
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "status").write_text(
            f"RssAnon:\t{anon * 1024} kB\nRssFile:\t{files * 1024} kB\n"
            f"RssShmem:\t{shmem * 1024} kB\n"
        )
        held[pid], _ = hardware._own_ram_mb(pid, proc)
    # File-backed pages are available: only the rest is used.
    used = others + sum(a + s for a, _, s in engines.values())
    usage = hardware.Usage(total_mb=31_988, used_mb=used, held_mb=held)
    return ledger.reading("cpu", usage, list(engines), reserve_mb=1024)


# RSS as measured on the GPU run: Qwen4's weights are its model file, in
# the page cache; klein q8 at its least keeps 6 GB in shared memory.
_QWEN4_RSS = (2000, 19_000, 68)
_KLEIN_RSS = (850, 200, 6010)


def test_the_default_pair_reads_the_same_ram_from_either_side(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(psutil, "Process", _Engine)
    text, _ = _klein_q8()
    qwen = _qwen4(11_389, last_used=_WARM)
    beside = _ram(tmp_path / "1", 6000, {qwen: _QWEN4_RSS})
    loaded = _instance("klein", 2566, spec=text, last_used=_WARM)
    behind = _ram(tmp_path / "2", 6000, {loaded: _KLEIN_RSS})

    # klein's shared memory is its own, not other programs'.
    assert (beside.others_mb, behind.others_mb) == (6000, 6000)
    klein = _plan(text, [qwen], {"cuda:0": _reading(11_389), "cpu": beside})
    # The GPU, as measured: 12 MiB of klein's the driver does not list.
    back = _plan(
        qwen.spec, [loaded], {"cuda:0": _reading(11_377), "cpu": behind}
    )

    # Each leaves the other room: the pair shares after one reload.
    assert (klein.step, klein.grant_mb, klein.room_for) == (
        plan.Step.EVICT_WARM,
        2566,
        (qwen,),
    )
    assert (back.step, back.grant_mb, back.victims) == (
        plan.Step.SHRINK,
        8811,
        (),
    )


def test_unloading_an_engine_frees_its_shared_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(psutil, "Process", _Engine)
    text, _ = _klein_q8()
    klein = _instance("klein", 2582, spec=text, last_used=_WARM)
    # Other programs leave too little RAM for both at their least.
    ram = _ram(tmp_path, 14_000, {klein: _KLEIN_RSS})

    decided = _plan(
        _qwen4(0).spec, [klein], {"cuda:0": _reading(11_389), "cpu": ram}
    )

    # What klein frees, shared memory and all, holds Qwen4's 13,028 of
    # RAM at 11,389 on the GPU.
    assert (decided.step, decided.grant_mb, decided.victims) == (
        plan.Step.EVICT_WARM,
        11_389,
        (klein,),
    )


def _applied(decided: plan.Plan, spec: ledger.LoadSpec) -> ledger.Instance:
    """The instance a restart leaves, idle."""
    assert decided.step is plan.Step.RESTART
    return ledger.Instance(
        spec=decided.spec,
        placement=decided.placement,
        state=ledger.State.READY,
        reserved_mb=decided.grant_mb,
        last_used=_WARM,
    )


def test_a_model_on_the_gpu_is_never_moved_to_the_cpu_for_references() -> None:
    text, two = _klein(cpu=True)
    qwen = _instance(
        "qwen", 8821, spec=_qwen(_WARM).spec, last_used=_WARM, pinned=True
    )
    klein = _instance("klein", 2568, spec=text, last_used=_WARM)
    readings = {"cuda:0": _reading(11_397), "cpu": _reading(22_000)}

    # Beside a pinned chat model, two references fit only on the CPU,
    # minutes a picture: refused, so that fewer can be sent instead.
    decided = _plan(two, [qwen, klein], readings)

    assert decided.step is plan.Step.REFUSE
    assert decided.causes == {"pinned"}


def test_a_first_load_for_references_stays_where_it_would_run_without() -> None:
    text, two = _klein(cpu=True)
    qwen = _instance(
        "qwen", 8821, spec=_qwen(_WARM).spec, last_used=_WARM, pinned=True
    )
    readings = {"cuda:0": _reading(11_397), "cpu": _reading(22_000)}

    # Without references it would share the GPU with the pinned model, so
    # with two it is refused, as it is when loaded: never the CPU.
    assert _plan(text, [qwen], readings).placement.device == "cuda:0"
    decided = _plan(two, [qwen], readings)

    assert decided.step is plan.Step.REFUSE
    assert decided.causes == {"pinned"}


def test_a_model_loaded_on_the_cpu_answers_references_as_unloaded() -> None:
    text, two = _klein(cpu=True)
    qwen = _instance(
        "qwen", 8821, spec=_qwen(_WARM).spec, last_used=_WARM, pinned=True
    )
    # Loaded on the CPU while the pinned model held more of the GPU.
    want = text.placements[1].need.want_mb
    on_cpu = _instance("klein", want, spec=text, last_used=_WARM, device="cpu")
    readings = {"cuda:0": _reading(11_397), "cpu": _reading(22_000)}

    loaded = _plan(two, [qwen, on_cpu], readings)
    fresh = _plan(two, [qwen], readings)

    # The GPU holds klein without references: refused either way, never
    # minutes on the CPU.
    assert (loaded.step, loaded.causes) == (plan.Step.REFUSE, {"pinned"})
    assert loaded.reason == fresh.reason
    # Pinned there, it stays, with references or without.
    on_cpu.pinned = True
    pinned = _plan(two, [qwen, on_cpu], readings)
    assert (pinned.step, pinned.placement.device) == (plan.Step.REUSE, "cpu")


def test_a_model_loaded_on_the_cpu_for_references_comes_back() -> None:
    text, two = _klein(cpu=True)
    qwen = _instance(
        "qwen",
        11_000,
        spec=_spec("qwen", 11_000, devices=("cuda:0",)),
        last_used=_WARM,
        pinned=True,
    )
    readings = {"cuda:0": _reading(11_397), "cpu": _reading(22_000)}

    # Where not even a picture without references fits the GPU, slow beats
    # refused, with references or without.
    loaded = _plan(two, [qwen], readings)
    assert loaded.step is plan.Step.SLOWER
    assert loaded.placement.device == "cpu"
    on_cpu = _instance(
        "klein",
        loaded.grant_mb,
        spec=two,
        last_used=_WARM,
        device="cpu",
    )

    # Nothing changed: more of the same stays there.
    assert _plan(two, [qwen, on_cpu], readings).step is plan.Step.REUSE

    # Once the GPU has room, the next picture that fits there goes back.
    back = _plan(text, [on_cpu], readings)

    assert back.placement.device == "cuda:0"
    assert back.spec is text
    on_gpu = _applied(back, text)
    assert _plan(text, [on_gpu], readings).step is plan.Step.REUSE


def test_an_instance_that_failed_on_the_gpu_grows_on_the_cpu() -> None:
    def spec(least: int, devices: tuple[str, ...]) -> ledger.LoadSpec:
        return ledger.LoadSpec(
            "a",
            "fake",
            tuple(
                ledger.Placement(d, ledger.Need(6000, least)) for d in devices
            ),
            300,
        )

    plain = spec(3000, ("cuda:0", "cpu"))
    more = dataclasses.replace(spec(4000, ("cuda:0", "cpu")), plain=plain)
    # Its own spec leaves out the GPU it failed on.
    failed = spec(3000, ("cpu",))
    on_cpu = _instance("a", 3000, spec=failed, last_used=_WARM, device="cpu")
    readings = {"cuda:0": _reading(10_000), "cpu": _reading(4500)}

    decided = _plan(more, [on_cpu], readings)

    # Not judged by the GPU, where it would fit but failed.
    assert decided.step is plan.Step.RESTART
    assert (decided.placement.device, decided.grant_mb) == ("cpu", 4500)


def test_kept_on_the_cpu_it_says_what_this_request_needs() -> None:
    text, two = _klein(cpu=True)
    qwen = _instance(
        "qwen",
        9000,
        spec=_spec("qwen", 9000, devices=("cuda:0",)),
        last_used=_WARM,
        pinned=True,
    )
    readings = {"cuda:0": _reading(11_397), "cpu": _reading(22_000)}
    loaded = _plan(two, [qwen], readings)
    assert "at least 3.5 GB" in loaded.notes[-1].message
    on_cpu = _instance(
        "klein", loaded.grant_mb, spec=two, last_used=_WARM, device="cpu"
    )

    kept = _plan(text, [qwen, on_cpu], readings)

    # Without references it needs 2.5 GB, which the GPU cannot hold either.
    assert kept.step is plan.Step.REUSE
    assert [n.code for n in kept.notes] == ["cpu"]
    assert kept.notes[0].message.startswith(
        "Runs on the CPU, slowly: it needs at least 2.5 GB on the GPU"
    )


def test_a_request_that_can_never_fit_is_refused_before_it_waits() -> None:
    b = _instance("b", 2000, spec=_spec("b", 6000, 2000), busy=1)
    a = _instance("a", 4000, pinned=True)

    decided = _plan(_spec("b", 6000, 5000), [b, a], _readings(gpu=8000))

    assert decided.step is plan.Step.REFUSE
    assert decided.causes == {"pinned"}


def test_a_pinned_instance_needing_more_is_not_in_its_own_way() -> None:
    b = _instance("b", 2000, spec=_spec("b", 6000, 2000), pinned=True)
    a = _instance("a", 2500, busy=1)

    decided = _plan(_spec("b", 6000, 4000), [b, a], _readings(gpu=5000))

    # Its own pin does not count against it: it waits for `a`.
    assert decided.step is plan.Step.WAIT


def test_a_regrown_instance_is_not_restarted_again_as_things_stand() -> None:
    """No thrash: restarting is a fixed point, and always worth 15 %.

    In random ledgers, applying a restart and planning again with the same
    readings reuses the instance.
    """
    rng = random.Random(7)
    restarts = 0
    for _ in range(2000):
        want = rng.randint(1000, 9000)
        spec = _spec("b", want, rng.randint(want // 4, want))
        b = _instance(
            "b", rng.randint(spec.placements[0].need.min_mb, want), spec=spec
        )
        others = [
            _instance(
                f"m{index}",
                rng.randint(500, 4000),
                last_used=rng.choice([_COLD, _WARM]),
                busy=rng.choice([0, 0, 1]),
                pinned=rng.random() < 0.1,
            )
            for index in range(rng.randint(0, 3))
        ]
        readings = _readings(
            gpu=max(rng.randint(2000, 12_000), b.reserved_mb + 1),
            cpu=rng.randint(1000, 20_000),
        )
        decided = _plan(spec, [b, *others], readings)
        if decided.step is not plan.Step.RESTART:
            continue
        restarts += 1
        assert decided.grant_mb >= 1.15 * b.reserved_mb
        assert all(not i.busy and not i.pinned for i in decided.victims)
        after = [i for i in others if i not in decided.victims]
        regrown = _instance("b", decided.grant_mb, spec=spec, last_used=_NOW)
        again = _plan(spec, [regrown, *after], readings)
        assert again.step is plan.Step.REUSE
    assert restarts > 50


def test_an_instance_on_the_cpu_moves_to_the_gpu_like_a_new_load() -> None:
    spec = _spec("b", 6000, 2000, devices=("cuda:0", "cpu"))
    b = _instance("b", 6000, spec=spec, device="cpu")
    a = _instance("a", 9000, last_used=_WARM)

    decided = _plan(spec, [b, a])

    assert decided.step is plan.Step.RESTART
    assert decided.placement.device == "cuda:0"
    assert decided.victims == (b, a)


def test_an_instance_on_the_cpu_stays_while_the_gpu_is_busy() -> None:
    spec = _spec("b", 6000, 2000, devices=("cuda:0", "cpu"))
    b = _instance("b", 6000, spec=spec, device="cpu")
    a = _instance("a", 9000, busy=1)

    assert _plan(spec, [b, a]).step is plan.Step.REUSE


def test_plan_is_pure() -> None:
    spec = _spec("b", 6000, 2000)
    instances = [
        _instance("a", 3000),
        _instance("c", 4000, last_used=_WARM),
        _instance("d", 2000, busy=1),
    ]
    readings = _readings()
    before = [copy.copy(vars(i)) for i in instances]
    readings_before = copy.deepcopy(readings)

    first = _plan(spec, instances, readings)
    second = _plan(spec, instances, readings)

    assert first == second
    assert [vars(i) for i in instances] == before
    assert readings == readings_before


def test_plan_reads_only_the_devices_it_needs() -> None:
    looked_up = []

    class Readings(dict):
        def __missing__(self, device: str) -> ledger.Reading:
            looked_up.append(device)
            return _readings()[device]

    plan.plan(_spec("b", 6000), [], Readings(), _NOW, warm_for=_WARM_FOR)

    assert set(looked_up) == {"cuda:0"}


# LoRAs: RAM beside the grant (`sdcpp.for_loras`), never a move to the CPU.

# Two LoRAs of 200 MiB that change 2,000 MiB of the model's weights.
_LORA_FILES, _LORA_COVERED = 400, 2000
# Two LoRAs klein applies as it samples.
_APPLIED = (
    sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0),
    sdcpp.Lora("b.safetensors", pathlib.Path("b"), 0.5),
)


def _klein_on_cpu() -> tuple[ledger.LoadSpec, ledger.LoadSpec]:
    """Klein on the CPU alone, and as asked with two LoRAs."""
    text, _ = _klein(cpu=True)
    text = dataclasses.replace(
        text, placements=tuple(p for p in text.placements if p.device == "cpu")
    )
    return text, sdcpp.for_loras(text, _APPLIED, _LORA_FILES, _LORA_COVERED)


def test_loras_on_a_cpu_instance_are_reserved_in_place() -> None:
    text, loras = _klein_on_cpu()
    want = text.placements[0].need.want_mb
    klein = _instance("klein", want, spec=text, last_used=_WARM, device="cpu")

    decided = _plan(loras, [klein], {"cpu": _reading(want + 3000)})

    assert (decided.step, decided.grant_mb) == (plan.Step.REUSE, want)
    assert decided.spec == loras
    assert ledger.needs(decided.placement, want) == {"cpu": want + 2400}


def test_loras_on_a_cpu_instance_unload_an_idle_neighbour() -> None:
    text, loras = _klein_on_cpu()
    want = text.placements[0].need.want_mb
    klein = _instance("klein", want, spec=text, last_used=_WARM, device="cpu")
    chat = _instance(
        "chat", 4000, device="cpu", spec=_spec("chat", 4000, devices=("cpu",))
    )

    decided = _plan(loras, [klein, chat], {"cpu": _reading(want + 4000)})

    assert decided.step is plan.Step.RESTART
    assert set(decided.victims) == {klein, chat}
    assert decided.spec == loras


def test_loras_a_cpu_can_never_hold_are_refused() -> None:
    text, loras = _klein_on_cpu()
    want = text.placements[0].need.want_mb
    klein = _instance("klein", want, spec=text, last_used=_WARM, device="cpu")

    decided = _plan(loras, [klein], {"cpu": _reading(want + 1000)})

    assert decided.step is plan.Step.REFUSE
    assert "of RAM" in decided.reason


@pytest.mark.parametrize("after_loras", [False, True])
def test_a_neighbour_never_takes_the_room_a_lora_request_reserved(
    after_loras: bool,
) -> None:
    # sd-server keeps the last request's LoRAs until another request with
    # LoRAs replaces them, so the instance keeps the spec it grew for.
    text, _ = _klein()
    loras = sdcpp.for_loras(text, _APPLIED, _LORA_FILES, _LORA_COVERED)
    want = text.placements[0].need.want_mb
    klein = _instance(
        "klein", want, spec=loras if after_loras else text, last_used=_WARM
    )
    plain_ram = ledger.held(_instance("klein", want, spec=text), "cpu")
    chat = _spec("chat", 4000, devices=("cpu",))
    # RAM for chat beside klein alone, not beside klein and its LoRAs.
    readings = {
        "cuda:0": _reading(want),
        "cpu": _reading(plain_ram + 4000 + _LORA_FILES),
    }

    decided = _plan(chat, [klein], readings)

    if after_loras:
        assert decided.step is not plan.Step.FREE
        assert klein in decided.victims
    else:
        assert (decided.step, decided.victims) == (plan.Step.FREE, ())


def test_a_request_without_loras_keeps_the_room_they_reserved() -> None:
    text, _ = _klein()
    loras = sdcpp.for_loras(text, _APPLIED, _LORA_FILES, _LORA_COVERED)
    want = text.placements[0].need.want_mb
    klein = _instance("klein", want, spec=loras, last_used=_WARM)

    decided = _plan(text, [klein])

    assert decided.step is plan.Step.REUSE
    assert decided.placement is klein.placement
    assert decided.spec is None


def test_a_model_on_the_gpu_is_never_moved_to_the_cpu_for_loras() -> None:
    text, _ = _klein(cpu=True)
    loras = sdcpp.for_loras(text, _APPLIED, _LORA_FILES, _LORA_COVERED)
    qwen = _instance(
        "qwen", 8821, spec=_spec("qwen", 8821), last_used=_WARM, pinned=True
    )
    klein = _instance("klein", 2576, spec=text, last_used=_WARM)
    # Beside the pinned model the GPU holds klein at its least, not with
    # the LoRAs' files as well. The CPU could, minutes a picture: refused.
    readings = {"cuda:0": _reading(11_397), "cpu": _reading(22_000)}
    assert _plan(text, [qwen], readings).placement.device == "cuda:0"

    loaded = _plan(loras, [qwen, klein], readings)
    fresh = _plan(loras, [qwen], readings)

    assert (loaded.step, loaded.causes) == (plan.Step.REFUSE, {"pinned"})
    assert (fresh.step, fresh.causes) == (plan.Step.REFUSE, {"pinned"})
    # Without `plain`, it would run on the CPU.
    slower = _plan(dataclasses.replace(loras, plain=None), [qwen], readings)
    assert (slower.step, slower.placement.device) == (plan.Step.SLOWER, "cpu")


# Merged LoRAs: an engine keeps a merged copy of the weights for every set
# it is asked for until it stops, so a set runs only on an engine started
# for it.


def _sdxl(*loras: tuple[str, float], file_mb: int = 163) -> ledger.LoadSpec:
    """SDXL Lightning fp16 as shipped, asked with merged LoRAs."""
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    _, variant = shipped.variant("sdxl-lightning-4step-fp16")
    engine = sdcpp.SdCpp(
        "sd-server", None, pathlib.Path("."), None, pathlib.Path(".")
    )
    need = engine.need(variant, "cuda", 0)
    spec = ledger.LoadSpec(
        "sdxl", "sdcpp", (ledger.Placement("cuda:0", need),), 300
    )
    merged = tuple(
        sdcpp.Lora(f"{name}.safetensors", pathlib.Path(name), strength, True)
        for name, strength in loras
    )
    return sdcpp.for_loras(spec, merged, file_mb, 4213)


def _sdxl_on(
    spec: ledger.LoadSpec, *, busy: int = 0, grant: int | None = None
) -> ledger.Instance:
    """An idle SDXL instance started for `spec`, granted its want."""
    want = spec.placements[0].need.want_mb
    return _instance(
        "sdxl", grant or want, spec=spec, last_used=_WARM, busy=busy
    )


@pytest.mark.parametrize("share", [False, True])
def test_an_instance_that_merged_nothing_takes_its_first_set_in_place(
    share: bool,
) -> None:
    pixel = _sdxl(("pixel", 1.0))
    plain = _sdxl()
    grant = plain.placements[0].need.min_mb if share else None
    sdxl = _sdxl_on(plain, grant=grant)
    past = pixel.placements[0].need.want_mb - plain.placements[0].need.want_mb

    decided = _plan(pixel, [sdxl], _readings(11_398, 26_000))

    # As an engine started for them would hold: what they add to the
    # grant is outside the budget its engine was told (`sdcpp.budget_mb`).
    assert (decided.step, decided.spec) == (plan.Step.REUSE, pixel)
    assert decided.grant_mb == sdxl.reserved_mb + past


def test_a_first_set_with_no_room_beside_restarts_the_instance() -> None:
    pixel = _sdxl(("pixel", 1.0))
    sdxl = _sdxl_on(_sdxl())
    want = sdxl.reserved_mb
    chat = _instance("chat", 11_398 - want, spec=_spec("chat", 11_398 - want))

    decided = _plan(pixel, [sdxl, chat], _readings(11_398, 26_000))

    assert decided.step is plan.Step.RESTART
    assert set(decided.victims) == {sdxl, chat}
    assert decided.spec == pixel
    assert decided.grant_mb == pixel.placements[0].need.want_mb
    assert decided.fallback is sdxl
    assert [note.code for note in decided.notes] == ["restarted"]
    assert "keeps every set it merged" in decided.notes[0].message


def test_a_request_merging_the_same_loras_reuses_their_instance() -> None:
    sdxl = _sdxl_on(_sdxl(("pixel", 1.0)))

    decided = _plan(_sdxl(("pixel", 1.0)), [sdxl], _readings(11_398, 26_000))

    assert decided.step is plan.Step.REUSE
    assert decided.spec is None


@pytest.mark.parametrize(
    "asked",
    [
        (("pixel", 0.5),),
        (("water", 1.0),),
        (("pixel", 1.0), ("water", 0.8)),
        (("water", 0.8), ("pixel", 1.0)),
    ],
)
def test_other_merged_loras_or_strengths_restart_the_instance(
    asked: tuple[tuple[str, float], ...],
) -> None:
    sdxl = _sdxl_on(_sdxl(("pixel", 1.0)))

    decided = _plan(_sdxl(*asked), [sdxl], _readings(11_398, 26_000))

    assert decided.step is plan.Step.RESTART
    assert sdxl in decided.victims


def test_a_busy_instance_with_other_merged_loras_is_waited_for() -> None:
    sdxl = _sdxl_on(_sdxl(("pixel", 1.0)), busy=1)

    decided = _plan(_sdxl(("pixel", 0.5)), [sdxl], _readings(11_398, 26_000))

    assert decided.step is plan.Step.WAIT


def test_a_request_merging_nothing_keeps_the_merged_loras_reservation() -> None:
    pixel = _sdxl(("pixel", 1.0))
    sdxl = _sdxl_on(pixel)

    decided = _plan(_sdxl(), [sdxl], _readings(11_398, 26_000))

    # Its engine keeps the merged copy, so it stays reserved.
    assert (decided.step, decided.spec) == (plan.Step.REUSE, None)
    assert decided.grant_mb == pixel.placements[0].need.want_mb


def test_merged_loras_that_could_never_fit_are_refused_before_a_restart() -> (
    None
):
    sdxl = _sdxl_on(_sdxl())

    # Room in RAM for the model, not for a merged copy of what it changes.
    decided = _plan(_sdxl(("pixel", 1.0)), [sdxl], _readings(11_398, 6000))

    assert decided.step is plan.Step.REFUSE
    assert "of RAM" in decided.reason


def _chat_gone(last_used: float) -> ledger.Instance:
    """A chat model SDXL's load unloaded, and left room for."""
    spec = _spec("chat", 6000, 3000)
    return _instance("chat", 6000, spec=spec, last_used=last_used)


def _sharing(spec: ledger.LoadSpec, chat: ledger.Instance) -> ledger.Instance:
    """SDXL granted less than its want to leave `chat` its least."""
    return dataclasses.replace(
        _sdxl_on(spec, grant=11_398 - 16 - 3000), room_for=(chat,)
    )


def test_a_new_lora_set_keeps_the_room_left_for_a_model_to_come_back() -> None:
    chat = _chat_gone(_WARM)
    sdxl = _sharing(_sdxl(("pixel", 1.0)), chat)
    half = _sdxl(("pixel", 0.5))
    readings = _readings(11_398, 26_000)

    decided = _plan(half, [sdxl], readings)

    assert (decided.step, decided.spec) == (plan.Step.RESTART, half)
    assert decided.victims == (sdxl,)
    assert decided.fallback is sdxl
    # In what it held, still leaving the room: the `shared` note says so.
    assert decided.grant_mb == sdxl.reserved_mb
    assert decided.room_for == (chat,)
    restarted = dataclasses.replace(
        sdxl, spec=half, room_for=decided.room_for, last_used=_NOW
    )
    back = _plan(chat.spec, [restarted], readings)
    assert (back.step, back.victims) == (plan.Step.SHRINK, ())


def test_a_new_lora_set_takes_its_least_where_more_than_the_room_left() -> None:
    chat = _chat_gone(_WARM)
    pixel = _sdxl(("pixel", 1.0))
    least = pixel.placements[0].need.min_mb
    sdxl = dataclasses.replace(_sdxl_on(pixel, grant=least), room_for=(chat,))
    larger = _sdxl(("water", 1.0), file_mb=400)

    decided = _plan(larger, [sdxl], _readings(11_398, 26_000))

    assert decided.step is plan.Step.RESTART
    assert decided.grant_mb == larger.placements[0].need.min_mb > least
    assert decided.room_for == (chat,)


def test_a_new_lora_set_takes_its_want_once_no_model_may_come_back() -> None:
    sdxl = _sharing(_sdxl(("pixel", 1.0)), _chat_gone(_COLD))
    half = _sdxl(("pixel", 0.5))

    decided = _plan(half, [sdxl], _readings(11_398, 26_000))

    assert decided.step is plan.Step.RESTART
    assert decided.grant_mb == half.placements[0].need.want_mb
    assert decided.room_for == ()


def test_a_new_lora_set_shrinks_beside_a_warm_neighbour() -> None:
    chat_spec = _spec("chat", 6000, 3000)
    chat = _instance("chat", 3000, spec=chat_spec, last_used=_WARM)
    sdxl = _sdxl_on(_sdxl(("pixel", 1.0)), grant=11_398 - 3000)
    half = _sdxl(("pixel", 0.5))

    decided = _plan(half, [chat, sdxl], _readings(11_398, 26_000))

    assert decided.step is plan.Step.RESTART
    assert decided.victims == (sdxl,)
    assert decided.grant_mb <= 11_398 - 3000


def test_a_pinned_instance_restarts_in_place_for_a_new_lora_set() -> None:
    sdxl = dataclasses.replace(_sdxl_on(_sdxl(("pixel", 1.0))), pinned=True)

    decided = _plan(_sdxl(("pixel", 0.5)), [sdxl], _readings(11_398, 26_000))

    # A restart stays pinned (`Scheduler._reserve`), on its own device.
    assert decided.step is plan.Step.RESTART
    assert decided.victims == (sdxl,)
    assert decided.placement.device == "cuda:0"


def test_a_new_lora_set_restarts_an_instance_on_the_cpu() -> None:
    text, _ = _klein_on_cpu()
    merged = tuple(dataclasses.replace(lora, merged=True) for lora in _APPLIED)
    started = sdcpp.for_loras(text, merged, _LORA_FILES, _LORA_COVERED)
    half = (dataclasses.replace(merged[0], multiplier=0.5), merged[1])
    asked = sdcpp.for_loras(text, half, _LORA_FILES, _LORA_COVERED)
    want = text.placements[0].need.want_mb
    klein = _instance(
        "klein", want, spec=started, last_used=_WARM, device="cpu"
    )

    # Room for both sets: restarted all the same, never merged beside.
    decided = _plan(asked, [klein], {"cpu": _reading(want + 10_000)})

    assert (decided.step, decided.spec) == (plan.Step.RESTART, asked)
    assert decided.placement.device == "cpu"


def _with_references(*, lora: bool) -> tuple[ledger.LoadSpec, ...]:
    """A model taking references as started, and as asked with four.

    Started with a merged LoRA or none; asked without LoRAs.
    """
    config = sdcpp.Config(pathlib.Path("m"), {}, 4, 1.0, references=True)
    plain = ledger.LoadSpec(
        "p",
        "sdcpp",
        (ledger.Placement("cuda:0", ledger.Need(9000, 2500, 2900, 8300)),),
        300,
        config=config,
    )
    merged = sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0, True)
    started = sdcpp.for_loras(plain, (merged,) if lora else (), 163, 4213)
    # References, as `for_references` adds them: least and RAM, here
    # past what the merged LoRA reserved.
    need = ledger.Need(9000, 4500, 9500, 14_900)
    refs = dataclasses.replace(
        plain, placements=(ledger.Placement("cuda:0", need),), plain=plain
    )
    return started, refs


@pytest.mark.parametrize("lora", [False, True])
def test_an_instance_below_a_requests_least_is_never_reused_for_it(
    lora: bool,
) -> None:
    started, refs = _with_references(lora=lora)
    least = started.placements[0].need.min_mb
    instance = _instance("p", least, spec=started, last_used=_WARM)

    decided = _plan(refs, [instance], _readings(3500, 26_000))

    # The same, merged LoRAs or none: it would run below its least.
    assert decided.step is plan.Step.REFUSE
    assert "4.4 GB" in decided.reason


def test_a_merged_set_is_never_dropped_to_grow_in_place() -> None:
    started, refs = _with_references(lora=True)
    want = started.placements[0].need.want_mb
    instance = _instance("p", want, spec=started, last_used=_WARM)
    # Its grant holds the references: only RAM is short of them.
    needed = ledger.needs(refs.placements[0], want)["cpu"]
    assert needed > ledger.held(instance, "cpu")

    decided = _plan(refs, [instance], _readings(11_398, 26_000))

    # In place, it would no longer reserve the set its engine keeps.
    assert (decided.step, decided.spec) == (plan.Step.RESTART, refs)


def test_a_first_set_never_takes_the_room_left_for_a_model_to_come_back() -> (
    None
):
    chat = _chat_gone(_WARM)
    sdxl = _sharing(_sdxl(), chat)
    pixel = _sdxl(("pixel", 1.0))
    readings = _readings(11_398, 26_000)

    decided = _plan(pixel, [sdxl], readings)

    # In place it would grow out of the chat model's room: it restarts in
    # what it held instead, and keeps leaving that room.
    assert (decided.step, decided.grant_mb) == (plan.Step.RESTART, 8382)
    assert decided.room_for == (chat,)
    restarted = dataclasses.replace(
        sdxl, spec=pixel, room_for=decided.room_for, last_used=_NOW
    )
    back = _plan(chat.spec, [restarted], readings)
    assert (back.step, back.victims) == (plan.Step.SHRINK, ())


def test_a_first_set_takes_in_place_what_the_room_left_spares() -> None:
    chat = _chat_gone(_WARM)
    sdxl = _sharing(_sdxl(), chat)
    pixel = _sdxl(("pixel", 1.0))

    # 1,000 MiB more on the GPU than SDXL and the chat model's least.
    decided = _plan(pixel, [sdxl], _readings(12_398, 26_000))

    assert decided.step is plan.Step.REUSE
    assert decided.grant_mb == 8382 + 734
    assert decided.room_for == (chat,)


def test_a_first_set_in_place_keeps_off_the_gpu_it_failed_on() -> None:
    full = _spec("m", 4000, 2000, devices=("cuda:0", "cpu"))
    # Failed on the GPU, it runs on the CPU (`Scheduler._load_instead`).
    on_cpu = dataclasses.replace(full, placements=full.placements[1:])
    m = _instance("m", 4000, spec=on_cpu, last_used=_WARM, device="cpu")
    lora = sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0, True)
    asked = sdcpp.for_loras(full, (lora,), 100, 500)
    readings = _readings(11_398, 40_000)

    decided = _plan(asked, [m], readings)

    assert decided.step is plan.Step.REUSE
    assert [p.device for p in decided.spec.placements] == ["cpu"]
    grown = dataclasses.replace(
        m,
        spec=decided.spec,
        placement=decided.placement,
        reserved_mb=decided.grant_mb,
    )
    again = _plan(asked, [grown], readings)
    assert (again.step, again.placement.device) == (plan.Step.REUSE, "cpu")


def test_a_first_set_in_place_keeps_what_references_grew() -> None:
    _, refs = _with_references(lora=False)
    m = _instance("p", 6000, spec=refs, last_used=_WARM)
    lora = sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0, True)
    asked = sdcpp.for_loras(refs.plain, (lora,), 163, 4213)
    past = asked.placements[0].need.want_mb - 9000

    decided = _plan(asked, [m], _readings(11_398, 40_000))

    # Its least and RAM, with what the set adds: never less than it held.
    assert decided.step is plan.Step.REUSE
    assert decided.grant_mb == 6000 + past
    assert decided.placement.need.min_mb == 4500 + past
    grown = ledger.needs(decided.placement, decided.grant_mb)["cpu"]
    assert grown > ledger.held(m, "cpu")


def test_a_first_set_short_of_ram_beside_the_room_left_grows_in_place() -> None:
    chat = _chat_gone(_WARM)
    sdxl = _sharing(_sdxl(), chat)
    pixel = _sdxl(("pixel", 1.0))

    # The GPU spares the chat model's room; RAM does not, and no restart
    # would keep it there: one in what SDXL held leaves more out in RAM.
    decided = _plan(pixel, [sdxl], _readings(12_398, 11_000))

    assert (decided.step, decided.grant_mb) == (plan.Step.REUSE, 8382 + 734)


def test_a_first_set_whose_restart_cannot_keep_the_room_grows_in_place() -> (
    None
):
    chat = _chat_gone(_WARM)
    sdxl = _sharing(_sdxl(), chat)
    pixel = _sdxl(("pixel", 1.0))

    # A restart in what SDXL held needs more RAM than there is; in place,
    # rather than a load that would forget the room left for the chat model.
    decided = _plan(pixel, [sdxl], _readings(11_398, 10_000))

    assert (decided.step, decided.grant_mb) == (plan.Step.REUSE, 8382 + 734)
    # That takes the chat model's room: it no longer leaves it.
    assert decided.room_for == ()


def test_references_beside_the_room_left_for_a_model_grow_in_place() -> None:
    chat = _chat_gone(_WARM)
    _, refs = _with_references(lora=False)
    p = dataclasses.replace(
        _instance("p", 11_398 - 16 - 3000, spec=refs.plain, last_used=_WARM),
        room_for=(chat,),
    )
    # RAM for the references, not for them and the chat model's least too:
    # they grow RAM alone, so no restart would keep that room either.
    readings = _readings(11_398, ledger.held(p, "cpu") + 9000)

    decided = _plan(refs, [p], readings)

    assert (decided.step, decided.grant_mb) == (plan.Step.REUSE, 8382)


def _on_cpu_after_failing_on_the_gpu(
    room_for: tuple[ledger.Instance, ...] = (),
) -> tuple[ledger.Instance, ledger.LoadSpec]:
    """A model that failed on the GPU, and the same asked with a LoRA."""
    full = _spec("m", 4000, 2000, devices=("cuda:0", "cpu"))
    on_cpu = dataclasses.replace(full, placements=full.placements[1:])
    m = _instance("m", 4000, spec=on_cpu, last_used=_WARM, device="cpu")
    lora = sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0, True)
    asked = sdcpp.for_loras(full, (lora,), 100, 500)
    return dataclasses.replace(m, room_for=room_for), asked


def _restarted(m: ledger.Instance, decided: plan.Plan) -> ledger.Instance:
    return dataclasses.replace(
        m,
        spec=decided.spec,
        placement=decided.placement,
        reserved_mb=decided.grant_mb,
        room_for=decided.room_for,
    )


def test_a_restart_in_what_it_held_keeps_off_the_gpu_it_failed_on() -> None:
    o_spec = _spec("o", 5000, devices=("cpu",))
    o = _instance("o", 5000, spec=o_spec, last_used=_WARM, device="cpu")
    m, asked = _on_cpu_after_failing_on_the_gpu(room_for=(o,))

    # RAM for m, the room it left for o, and a little more.
    decided = _plan(asked, [m], _readings(11_398, 4000 + 5000 + 200))

    assert (decided.step, decided.grant_mb) == (plan.Step.RESTART, 4000)
    assert [p.device for p in decided.spec.placements] == ["cpu"]
    again = _plan(asked, [_restarted(m, decided)], _readings(11_398, 40_000))
    assert (again.step, again.placement.device) == (plan.Step.REUSE, "cpu")


def test_a_planned_restart_keeps_off_the_gpu_it_failed_on() -> None:
    m, asked = _on_cpu_after_failing_on_the_gpu()
    n_spec = _spec("n", 3000, devices=("cpu",))
    n = _instance("n", 3000, spec=n_spec, last_used=_COLD, device="cpu")

    decided = _plan(asked, [m, n], _readings(11_398, 4000 + 3000 + 100))

    assert decided.step is plan.Step.RESTART
    assert {v.key for v in decided.victims} == {"m", "n"}
    assert [p.device for p in decided.spec.placements] == ["cpu"]
    again = _plan(asked, [_restarted(m, decided)], _readings(11_398, 40_000))
    assert (again.step, again.placement.device) == (plan.Step.REUSE, "cpu")


def test_a_request_for_none_of_its_instances_devices_is_planned_as_asked() -> (
    None
):
    on_1 = _spec("m", 4000, 2000, devices=("cuda:1",))
    m = _instance("m", 4000, spec=on_1, device="cuda:1", last_used=_WARM)
    lora = sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0, True)
    asked = sdcpp.for_loras(_spec("m", 4000, 2000), (lora,), 100, 500)
    readings = {**_readings(11_000, 40_000), "cuda:1": _reading(11_000)}

    decided = _plan(asked, [m], readings)

    # Never a refusal without a reason: it restarts where it is asked.
    assert decided.step is plan.Step.RESTART
    assert decided.placement.device == "cuda:0"
