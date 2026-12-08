"""Tests of the scheduler with fake engines and a fake clock."""

import asyncio
from collections.abc import Collection
import dataclasses
import itertools
import pathlib

import psutil
import pytest

from app import hardware
from app import ledger
from app import scheduler as sched
from app.engines import sdcpp
from tests import sim


@dataclasses.dataclass
class FakeHandle:
    base_url: str
    device: str
    pid: int
    exited: bool = False


class FakeEngine:
    """Records spawns and stops; fails on chosen devices."""

    def __init__(self, fail_on: tuple[str, ...] = ()) -> None:
        self.fail_on = fail_on
        self.spawned: list[tuple[str, str]] = []
        self.grants: list[int] = []
        self.stopped: list[str] = []
        # Stopped without keeping what they save: unloaded by hand.
        self.forgotten: list[str] = []
        self.gate: asyncio.Event | None = None
        self.stop_gate: asyncio.Event | None = None
        self._pids = itertools.count(1)

    async def spawn(
        self, spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> FakeHandle:
        if device in self.fail_on:
            raise RuntimeError("no CUDA libraries")
        self.spawned.append((spec.key, device))
        self.grants.append(grant_mb)
        return FakeHandle(f"http://{spec.key}", device, next(self._pids))

    async def health(self, handle: FakeHandle) -> bool:
        if self.gate is not None:
            await self.gate.wait()
        return True

    async def stop(self, handle: FakeHandle, keep: bool) -> None:
        if self.stop_gate is not None:
            await self.stop_gate.wait()
        self.stopped.append(handle.base_url.removeprefix("http://"))
        if not keep:
            self.forgotten.append(self.stopped[-1])


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeDevices:
    """Devices of a given size; other programs use `foreign` of them.

    Our engines hold nothing, and the driver says so per process.
    """

    def __init__(self, sizes: dict[str, int]) -> None:
        self.sizes = sizes
        self.foreign = dict.fromkeys(sizes, 0)

    def __call__(self, device: str, pids: object) -> hardware.Usage | None:
        if device not in self.sizes:
            return None
        return hardware.Usage(
            total_mb=self.sizes[device],
            used_mb=self.foreign[device],
            held_mb=dict.fromkeys(pids, 0),
        )


def _spec(
    key: str,
    mb: int,
    devices: tuple[str, ...] = ("cuda:0",),
    keep_alive: float = 300,
    ram_mb: int = 0,
    min_mb: int | None = None,
) -> ledger.LoadSpec:
    return ledger.LoadSpec(
        key=key,
        engine="fake",
        placements=tuple(
            ledger.Placement(
                device,
                ledger.Need(mb, mb, 0)
                if device == "cpu"
                else ledger.Need(mb, min_mb or mb, ram_mb),
            )
            for device in devices
        ),
        keep_alive=keep_alive,
    )


def _sim_spec(
    key: str,
    mb: int,
    devices: tuple[str, ...] = ("cuda:0",),
    min_mb: int | None = None,
) -> ledger.LoadSpec:
    return dataclasses.replace(
        _spec(key, mb, devices, min_mb=min_mb), engine="sim"
    )


def _sim_scheduler(
    machine: sim.Machine, engine: sim.Engine, **kwargs: object
) -> sched.Scheduler:
    return sched.Scheduler(
        {"sim": engine},
        machine.usage,
        reserve_mb={"cuda:0": 512, "cpu": 1024},
        **kwargs,
    )


async def _turns() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def _scheduler(
    engine: FakeEngine,
    clock: FakeClock,
    sizes: dict[str, int] | None = None,
    devices: FakeDevices | None = None,
    **kwargs: object,
) -> sched.Scheduler:
    devices = devices or FakeDevices(sizes or {"cuda:0": 10_000, "cpu": 20_000})
    return sched.Scheduler(
        {"fake": engine},
        devices,
        reserve_mb=dict.fromkeys(devices.sizes, 0),
        clock=clock,
        **kwargs,
    )


async def test_loads_on_demand_and_reserves_memory() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())

    async with scheduler.use(_spec("a", 4000)) as instance:
        assert instance.state is ledger.State.READY
        assert instance.busy == 1
        assert scheduler.used_mb("cuda:0") == 4000

    assert instance.busy == 0
    assert engine.spawned == [("a", "cuda:0")]


async def test_concurrent_requests_share_one_load() -> None:
    engine = FakeEngine()
    engine.gate = asyncio.Event()
    scheduler = _scheduler(engine, FakeClock())

    first = asyncio.create_task(scheduler.acquire(_spec("a", 4000)))
    second = asyncio.create_task(scheduler.acquire(_spec("a", 4000)))
    await asyncio.sleep(0)
    engine.gate.set()
    instances = await asyncio.gather(first, second)

    assert instances[0] is instances[1]
    assert instances[0].busy == 2
    assert engine.spawned == [("a", "cuda:0")]


async def test_measured_usage_is_kept_but_the_estimate_stays_reserved() -> None:
    machine = sim.Machine({"cuda:0": 10_000}, per_pid=True)
    events = []
    scheduler = sched.Scheduler(
        {"sim": sim.Engine(machine, {"a": 0.775})},
        machine.usage,
        reserve_mb={"cuda:0": 0},
        on_event=lambda kind, instance: events.append((kind, instance.key)),
    )

    async with scheduler.use(_sim_spec("a", 4000)) as instance:
        assert instance.measured_mb == 3100
        assert instance.measured_exactly
    # An idle engine holds less than a working one: the estimate stays.
    assert scheduler.used_mb("cuda:0") == 4000
    assert events == [("loading", "a"), ("loaded", "a")]


async def test_unloads_after_keep_alive() -> None:
    engine = FakeEngine()
    clock = FakeClock()
    scheduler = _scheduler(engine, clock)
    async with scheduler.use(_spec("a", 1000, keep_alive=60)):
        pass

    clock.now += 59
    await scheduler.reap()
    assert scheduler.get("a") is not None

    clock.now += 1
    await scheduler.reap()
    assert scheduler.get("a") is None
    assert engine.stopped == ["a"]
    assert engine.forgotten == []


async def test_only_an_unload_by_hand_stops_without_keeping() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    async with scheduler.use(_spec("a", 1000)):
        pass

    await scheduler.unload("a")

    assert engine.forgotten == ["a"]


async def test_keep_alive_is_the_longest_of_the_sharing_roles() -> None:
    clock = FakeClock()
    scheduler = _scheduler(FakeEngine(), clock)
    async with scheduler.use(_spec("a", 1000, keep_alive=60)):
        pass
    async with scheduler.use(_spec("a", 1000, keep_alive=600)):
        pass

    clock.now += 300
    await scheduler.reap()

    assert scheduler.get("a") is not None


async def test_busy_instances_are_not_reaped() -> None:
    clock = FakeClock()
    scheduler = _scheduler(FakeEngine(), clock)

    async with scheduler.use(_spec("a", 1000, keep_alive=1)):
        clock.now += 100
        await scheduler.reap()
        assert scheduler.get("a") is not None


async def test_pinned_instances_stay_loaded() -> None:
    clock = FakeClock()
    scheduler = _scheduler(FakeEngine(), clock)
    async with scheduler.use(_spec("a", 1000, keep_alive=1)):
        pass
    scheduler.pin("a", True)

    clock.now += 1000
    await scheduler.reap()

    assert scheduler.get("a") is not None


async def test_evicts_idle_instances_least_recently_used_first() -> None:
    engine = FakeEngine()
    clock = FakeClock()
    scheduler = _scheduler(engine, clock)
    for key in ("a", "b", "c"):
        clock.now += 1
        async with scheduler.use(_spec(key, 3000)):
            pass
    clock.now += 1
    async with scheduler.use(_spec("a", 3000)):
        pass

    async with scheduler.use(_spec("d", 5000)):
        pass

    assert engine.stopped == ["b", "c"]
    assert {i.key for i in scheduler.instances()} == {"a", "d"}


async def test_pinned_instances_are_not_evicted() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock(), {"cuda:0": 10_000})
    async with scheduler.use(_spec("a", 6000)):
        pass
    scheduler.pin("a", True)

    with pytest.raises(
        sched.InsufficientMemoryError,
        match="needs 5.9 GB on the GPU, where pinned models hold 5.9 GB, "
        "leaving 3.9 GB",
    ) as raised:
        await scheduler.acquire(_spec("b", 6000))
    assert raised.value.causes == {"pinned"}
    assert engine.stopped == []


async def test_waits_for_a_busy_gpu_instead_of_using_the_cpu() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock())
    held = await scheduler.acquire(_spec("a", 8000))

    waiting = asyncio.create_task(
        scheduler.acquire(_spec("b", 4000, ("cuda:0", "cpu")))
    )
    await _turns()
    assert not waiting.done()
    scheduler.release(held)
    instance = await asyncio.wait_for(waiting, 1)

    assert instance.placement.device == "cuda:0"
    scheduler.release(instance)


async def test_uses_the_cpu_when_pinned_models_leave_the_gpu_too_small() -> (
    None
):
    scheduler = _scheduler(FakeEngine(), FakeClock())
    async with scheduler.use(_spec("a", 8000)):
        pass
    scheduler.pin("a", True)

    async with scheduler.use(_spec("b", 4000, ("cuda:0", "cpu"))) as instance:
        assert instance.placement.device == "cpu"


async def test_uses_the_cpu_when_other_programs_leave_the_gpu_too_small() -> (
    None
):
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    devices.foreign["cuda:0"] = 7000
    scheduler = _scheduler(FakeEngine(), FakeClock(), devices=devices)

    async with scheduler.use(_spec("b", 4000, ("cuda:0", "cpu"))) as instance:
        assert instance.placement.device == "cpu"


async def test_falls_back_to_cpu_when_engine_fails_on_gpu() -> None:
    engine = FakeEngine(fail_on=("cuda:0",))
    scheduler = _scheduler(engine, FakeClock())

    async with scheduler.use(_spec("a", 1000, ("cuda:0", "cpu"))) as instance:
        assert instance.placement.device == "cpu"
    assert scheduler.used_mb("cuda:0") == 0


async def test_a_request_needing_more_falls_back_to_cpu_too() -> None:
    engine = FakeEngine(fail_on=("cuda:0",))
    scheduler = _scheduler(engine, FakeClock())
    plain = _spec("a", 1000, ("cuda:0", "cpu"))
    gpu, cpu = plain.placements
    gpu = dataclasses.replace(gpu, need=ledger.Need(3000, 3000))
    # As with reference pictures: more on the GPU, where the model alone
    # would fit.
    more = dataclasses.replace(plain, placements=(gpu, cpu), plain=plain)

    for _ in range(2):
        async with scheduler.use(more) as instance:
            assert instance.placement.device == "cpu"
            assert [n.code for n in scheduler.notes(instance)] == ["cpu"]

    assert engine.spawned == [("a", "cpu")]


async def test_a_model_moved_to_the_gpu_for_more_stays_on_cpu_if_it_fails() -> (
    None
):
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    plain = _spec("a", 2000, ("cuda:0", "cpu"))
    gpu, cpu = plain.placements
    gpu = dataclasses.replace(gpu, need=ledger.Need(3000, 3000))
    more = dataclasses.replace(plain, placements=(gpu, cpu), plain=plain)
    # Loaded on the CPU while other programs held the GPU.
    devices.foreign["cuda:0"] = 9000
    async with scheduler.use(plain) as instance:
        assert instance.placement.device == "cpu"
    devices.foreign["cuda:0"] = 0
    engine.fail_on = ("cuda:0",)

    # The GPU holds it now, with more: it moves there, fails, and stays
    # on the CPU, saying so, as any model that failed on the GPU.
    for _ in range(2):
        async with scheduler.use(more) as instance:
            assert instance.placement.device == "cpu"
            assert [n.code for n in scheduler.notes(instance)] == ["cpu"]
            assert "it failed on the GPU" in instance.notes[0].message

    assert engine.spawned == [("a", "cpu"), ("a", "cpu")]


async def test_load_failure_reaches_every_waiter() -> None:
    engine = FakeEngine(fail_on=("cuda:0",))
    events = []
    scheduler = _scheduler(
        engine, FakeClock(), on_event=lambda kind, _: events.append(kind)
    )

    results = await asyncio.gather(
        scheduler.acquire(_spec("a", 1000)),
        scheduler.acquire(_spec("a", 1000)),
        return_exceptions=True,
    )

    assert all(isinstance(r, sched.LoadFailedError) for r in results)
    assert scheduler.instances() == []
    assert events == ["loading", "failed"]


async def test_waits_for_busy_instance_then_evicts_it() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    held = await scheduler.acquire(_spec("a", 8000))

    waiting = asyncio.create_task(scheduler.acquire(_spec("b", 8000)))
    await _turns()
    assert not waiting.done()

    scheduler.release(held)
    instance = await asyncio.wait_for(waiting, 1)

    assert instance.key == "b"
    assert engine.stopped == ["a"]


async def test_queue_is_first_in_first_out() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock(), {"cuda:0": 10_000})
    held = await scheduler.acquire(_spec("a", 10_000))
    order = []

    async def request(key: str) -> None:
        instance = await scheduler.acquire(_spec(key, 10_000))
        order.append(key)
        await _turns()
        scheduler.release(instance)

    tasks = []
    for key in ("b", "c", "d"):
        tasks.append(asyncio.create_task(request(key)))
        await asyncio.sleep(0)
    scheduler.release(held)
    await asyncio.wait_for(asyncio.gather(*tasks), 2)

    assert order == ["b", "c", "d"]


async def test_full_queue_is_refused_with_retry_after() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock(), queue_max=1)
    held = await scheduler.acquire(_spec("a", 10_000))
    waiting = asyncio.create_task(scheduler.acquire(_spec("b", 10_000)))
    await asyncio.sleep(0)

    with pytest.raises(sched.QueueFullError) as raised:
        await scheduler.acquire(_spec("c", 10_000))

    assert raised.value.retry_after > 0
    waiting.cancel()
    scheduler.release(held)


async def test_queue_wait_times_out() -> None:
    scheduler = sched.Scheduler(
        {"fake": FakeEngine()},
        FakeDevices({"cuda:0": 10_000}),
        reserve_mb={"cuda:0": 0},
        queue_timeout=0.05,
    )
    held = await scheduler.acquire(_spec("a", 10_000))

    with pytest.raises(
        sched.QueueFullError,
        match="Waited 0.05 s for a model to finish or load",
    ):
        await scheduler.acquire(_spec("b", 10_000))
    scheduler.release(held)


async def test_too_large_for_every_device_is_refused() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock())

    with pytest.raises(sched.InsufficientMemoryError, match="needs 19.5 GB"):
        await scheduler.acquire(_spec("a", 20_000))


async def test_a_request_needing_more_restarts_its_instance_once_idle() -> None:
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 6000
    small = await scheduler.acquire(_spec("b", 8000, min_mb=2000))
    assert small.reserved_mb == 4000
    devices.foreign["cuda:0"] = 0

    # Its next request (more reference pictures) needs at least 5 GB.
    larger = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=5000))
    )
    await asyncio.sleep(0)
    assert not larger.done()
    scheduler.release(small)
    grown = await larger

    assert grown.reserved_mb == 8000
    assert engine.spawned[-1] == ("b", "cuda:0")
    assert "b" in engine.stopped
    scheduler.release(grown)


async def test_a_request_waiting_to_restart_its_instance_keeps_its_place() -> (
    None
):
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 6000
    first = await scheduler.acquire(_spec("b", 8000, min_mb=2000))
    devices.foreign["cuda:0"] = 0
    larger = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=5000))
    )
    await _turns()

    # Served now, it would keep the instance busy: it waits behind.
    later = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=2000))
    )
    await _turns()
    assert not later.done()
    scheduler.release(first)
    grown = await asyncio.wait_for(larger, 1)
    after = await asyncio.wait_for(later, 1)

    assert grown.reserved_mb == 8000
    assert after is grown
    scheduler.release(grown)
    scheduler.release(after)


async def test_a_request_waiting_on_its_instance_holds_up_no_other_load() -> (
    None
):
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 5000
    d = await scheduler.acquire(_spec("d", 3000))
    c = await scheduler.acquire(_spec("c", 1000))
    # Both queue behind "d"; then "b" loads in 4 GB, and "larger" waits for
    # it to be idle to restart it with 4.5.
    first = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=2000))
    )
    await _turns()
    larger = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=4500))
    )
    await _turns()
    scheduler.release(d)
    await scheduler.unload("d")
    b = await first
    assert b.reserved_mb == 4000
    await _turns()
    scheduler.release(c)
    await scheduler.unload("c")

    # Meanwhile "e" loads into what "c" left.
    e = await asyncio.wait_for(scheduler.acquire(_spec("e", 1000)), 1)

    assert not larger.done()
    scheduler.release(e)
    scheduler.release(b)
    scheduler.release(await larger)


async def test_a_request_behind_one_awaiting_its_loading_instance_plans() -> (
    None
):
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 5000
    d = await scheduler.acquire(_spec("d", 3000))
    c = await scheduler.acquire(_spec("c", 1000))
    first = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=2000))
    )
    await _turns()
    larger = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=4500))
    )
    await _turns()
    engine.gate = asyncio.Event()
    scheduler.release(d)
    await scheduler.unload("d")
    await _turns()
    assert scheduler.get("b").state is ledger.State.LOADING

    # "larger" waits for "b", still loading, out of the queue: "e" plans.
    scheduler.release(c)
    e = asyncio.create_task(scheduler.acquire(_spec("e", 1000)))
    await _turns()

    assert scheduler.get("e") is not None
    engine.gate.set()
    for task in (first, e, larger):
        scheduler.release(await task)


async def test_a_request_that_waited_for_its_instance_is_not_turned_away() -> (
    None
):
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock(), queue_max=1)
    async with scheduler.use(_spec("a", 9000)):
        pass
    engine.stop_gate = asyncio.Event()
    # "c" unloads "a"; a request for "a" waits for it to stop...
    c = asyncio.create_task(scheduler.acquire(_spec("c", 9000)))
    await _turns()
    again = asyncio.create_task(scheduler.acquire(_spec("a", 9000)))
    await _turns()
    # ...while another fills the queue.
    other = asyncio.create_task(scheduler.acquire(_spec("z", 5000)))
    await _turns()

    engine.stop_gate.set()
    await _turns()

    # Gone, "a" loads afresh: the request waits for it in the queue.
    assert not again.done()
    for task in (c, again, other):
        task.cancel()
    await asyncio.gather(c, again, other, return_exceptions=True)


async def test_a_request_needing_more_unloads_an_idle_neighbour() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    async with scheduler.use(_spec("a", 6000)):
        pass
    async with scheduler.use(_spec("b", 8000, min_mb=2000)) as small:
        assert small.reserved_mb == 4000

    # It cannot run in 4 GB: as for a first load, "a" goes.
    async with scheduler.use(_spec("b", 8000, min_mb=5000)) as grown:
        assert grown.reserved_mb >= 5000

    assert scheduler.get("a") is None
    assert "a" in engine.stopped
    # Its state is kept, as for any eviction.
    assert "a" not in engine.forgotten


async def test_a_pinned_instance_restarted_for_a_request_stays_pinned() -> None:
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 6000
    async with scheduler.use(_spec("b", 8000, min_mb=2000)):
        pass
    scheduler.pin("b", True)
    devices.foreign["cuda:0"] = 0

    async with scheduler.use(_spec("b", 8000, min_mb=5000)) as grown:
        assert grown.reserved_mb == 8000

    assert grown.pinned


async def test_a_pin_changed_while_a_restart_loads_holds() -> None:
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 6000
    async with scheduler.use(_spec("b", 8000, min_mb=2000)):
        pass
    scheduler.pin("b", True)
    devices.foreign["cuda:0"] = 0
    engine.gate = asyncio.Event()
    larger = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=5000))
    )
    await _turns()
    assert scheduler.get("b").pinned

    scheduler.pin("b", False)
    engine.gate.set()
    grown = await larger

    assert not grown.pinned
    scheduler.release(grown)


async def test_a_restart_whose_memory_does_not_come_back_starts_as_it_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    engine = FakeEngine()
    clock = FakeClock()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, clock, devices=devices)
    devices.foreign["cuda:0"] = 6000
    async with scheduler.use(_spec("b", 8000, min_mb=2000)):
        pass
    scheduler.pin("b", True)
    devices.foreign["cuda:0"] = 0
    engine.stop_gate = asyncio.Event()
    larger = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=5000))
    )
    await _turns()

    # Planned into 8 GB, then other programs take it back while it stops.
    devices.foreign["cuda:0"] = 6000
    engine.stop_gate.set()
    await _turns()
    clock.now += 31

    # Nothing failed: other programs took the memory.
    with pytest.raises(sched.InsufficientMemoryError) as refused:
        await larger
    assert str(refused.value) == (
        "other programs took back the memory it was to restart in, so it "
        "runs as it was"
    )
    assert refused.value.causes == {"others"}
    again = scheduler.get("b")
    assert again.reserved_mb == 4000
    assert again.pinned
    assert again.busy == 0


async def test_a_pin_outlasts_a_restart_whose_memory_never_comes_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    engine = FakeEngine()
    clock = FakeClock()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, clock, devices=devices)
    devices.foreign["cuda:0"] = 6000
    async with scheduler.use(_spec("b", 8000, min_mb=2000)):
        pass
    scheduler.pin("b", True)
    devices.foreign["cuda:0"] = 0
    engine.stop_gate = asyncio.Event()
    larger = asyncio.create_task(
        scheduler.acquire(_spec("b", 8000, min_mb=5000))
    )
    await _turns()

    # Other programs take even what it had, while it stops.
    devices.foreign["cuda:0"] = 7000
    engine.stop_gate.set()
    for _ in range(2):
        await _turns()
        clock.now += 31
    with pytest.raises(sched.InsufficientMemoryError):
        await larger
    assert scheduler.get("b") is None

    devices.foreign["cuda:0"] = 0
    async with scheduler.use(_spec("b", 8000, min_mb=2000)) as again:
        assert again.pinned


async def test_a_restart_for_a_request_that_fails_starts_again_as_it_was() -> (
    None
):
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 6000
    async with scheduler.use(_spec("b", 8000, min_mb=2000)):
        pass
    devices.foreign["cuda:0"] = 0
    failures = iter([True])
    spawn = engine.spawn

    async def flaky(
        spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> FakeHandle:
        if next(failures, False):
            raise RuntimeError("out of memory")
        return await spawn(spec, device, grant_mb)

    engine.spawn = flaky
    larger = dataclasses.replace(_spec("b", 8000, min_mb=5000), name="Klein")

    with pytest.raises(sched.LoadFailedError) as failed:
        await scheduler.acquire(larger)

    again = scheduler.get("b")
    assert again.reserved_mb == 4000
    assert again.placement.need.min_mb == 2000
    assert again.busy == 0
    assert str(failed.value) == (
        "Klein failed to start with the memory this request needs, and runs "
        "again as it was. Send fewer reference pictures or LoRAs, or try again"
    )


async def test_a_request_needing_more_ram_holds_it_in_place() -> None:
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 4000
    text = _spec("b", 8000, min_mb=2000, ram_mb=1000)
    async with scheduler.use(text) as instance:
        assert instance.reserved_mb == 6000
        assert scheduler.used_mb("cpu") == 3000
    # Its grant holds the request's least, not the RAM it needs there.
    pictures = dataclasses.replace(
        text,
        placements=(
            ledger.Placement("cuda:0", ledger.Need(8000, 5000, 1000, 6000)),
        ),
    )

    async with scheduler.use(pictures) as same:
        assert same is instance
        assert scheduler.used_mb("cpu") == 5000
    assert engine.spawned == [("b", "cuda:0")]


async def test_unload_refuses_busy_instance() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock())

    async with scheduler.use(_spec("a", 1000)):
        with pytest.raises(sched.BusyError):
            await scheduler.unload("a")
    await scheduler.unload("a")

    assert scheduler.instances() == []
    with pytest.raises(sched.NotLoadedError):
        await scheduler.unload("a")


async def test_cancelled_caller_does_not_abort_the_load() -> None:
    engine = FakeEngine()
    engine.gate = asyncio.Event()
    scheduler = _scheduler(engine, FakeClock())

    caller = asyncio.create_task(scheduler.acquire(_spec("a", 1000)))
    await asyncio.sleep(0)
    caller.cancel()
    engine.gate.set()
    await _turns()

    instance = scheduler.get("a")
    assert instance is not None
    assert instance.state is ledger.State.READY
    assert instance.busy == 0


async def test_shutdown_stops_everything() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    async with scheduler.use(_spec("a", 1000)):
        pass
    held = await scheduler.acquire(_spec("b", 1000))

    await scheduler.shutdown()

    assert sorted(engine.stopped) == ["a", "b"]
    del held


async def test_capacity_is_read_again_before_every_load() -> None:
    devices = FakeDevices({"cuda:0": 10_000})
    scheduler = _scheduler(FakeEngine(), FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 7000

    with pytest.raises(
        sched.InsufficientMemoryError,
        match="where other programs use 6.8 GB, leaving 2.9 GB",
    ) as raised:
        await scheduler.acquire(_spec("a", 4000))
    assert raised.value.causes == {"others"}

    devices.foreign["cuda:0"] = 0
    async with scheduler.use(_spec("a", 4000)) as instance:
        assert instance.placement.device == "cuda:0"


async def test_a_fixed_reserve_is_kept_free() -> None:
    scheduler = sched.Scheduler(
        {"fake": FakeEngine()},
        FakeDevices({"cuda:0": 10_000}),
        reserve_mb={"cuda:0": 512},
    )

    with pytest.raises(sched.InsufficientMemoryError):
        await scheduler.acquire(_spec("a", 9489))
    async with scheduler.use(_spec("a", 9488)):
        pass


async def test_an_admin_cap_limits_what_bloom_uses() -> None:
    scheduler = sched.Scheduler(
        {"fake": FakeEngine()},
        FakeDevices({"cuda:0": 10_000}),
        reserve_mb={"cuda:0": 0},
        cap_mb={"cuda:0": 5000},
    )

    with pytest.raises(
        sched.InsufficientMemoryError, match="which has 4.9 GB for models"
    ):
        await scheduler.acquire(_spec("a", 6000))


async def test_a_gpu_instance_reserves_its_ram_on_the_cpu() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock())

    async with scheduler.use(_spec("a", 4000, ram_mb=1324)):
        assert scheduler.used_mb("cuda:0") == 4000
        assert scheduler.used_mb("cpu") == 1324


async def test_a_gpu_instance_needs_room_for_its_ram_too() -> None:
    scheduler = _scheduler(
        FakeEngine(), FakeClock(), {"cuda:0": 10_000, "cpu": 1000}
    )

    with pytest.raises(
        sched.InsufficientMemoryError, match="needs 1.3 GB of RAM"
    ):
        await scheduler.acquire(_spec("a", 4000, ram_mb=1324))


async def test_an_idle_instance_is_evicted_for_ram() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock(), {"cuda:0": 10_000, "cpu": 5000})
    async with scheduler.use(_spec("a", 4000, ("cpu",))):
        pass

    async with scheduler.use(_spec("b", 4000, ram_mb=1324)):
        pass

    assert engine.stopped == ["a"]


async def test_reap_drops_an_engine_whose_process_exited() -> None:
    engine = FakeEngine()
    events = []
    scheduler = _scheduler(
        engine, FakeClock(), on_event=lambda kind, _: events.append(kind)
    )
    async with scheduler.use(_spec("a", 4000)) as instance:
        pass

    instance.handle.exited = True
    await scheduler.reap()

    assert scheduler.instances() == []
    assert scheduler.used_mb("cuda:0") == 0
    assert engine.stopped == ["a"]
    assert events[-1] == "unloaded"


async def test_an_exited_engine_is_started_again_on_the_next_request() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    async with scheduler.use(_spec("a", 4000)) as first:
        pass
    first.handle.exited = True

    async with scheduler.use(_spec("a", 4000)) as second:
        assert second is not first

    assert engine.spawned == [("a", "cuda:0"), ("a", "cuda:0")]


async def test_reap_unloads_idle_instances_other_programs_crowd_out() -> None:
    engine = FakeEngine()
    clock = FakeClock()
    devices = FakeDevices({"cuda:0": 10_000})
    scheduler = _scheduler(engine, clock, devices=devices)
    for key in ("a", "b"):
        clock.now += 1
        async with scheduler.use(_spec(key, 4000)):
            pass
    pinned = await scheduler.acquire(_spec("c", 1000))
    scheduler.pin("c", True)

    devices.foreign["cuda:0"] = 3000
    await scheduler.reap()

    assert engine.stopped == ["a"]
    assert scheduler.used_mb("cuda:0") == 5000
    scheduler.release(pinned)


async def test_a_request_for_an_instance_being_unloaded_waits_for_it() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock(), {"cuda:0": 10_000})
    async with scheduler.use(_spec("a", 6000)):
        pass
    engine.stop_gate = asyncio.Event()
    b = asyncio.create_task(scheduler.acquire(_spec("b", 6000)))
    await _turns()
    assert scheduler.get("a").state is ledger.State.STOPPING

    a = asyncio.create_task(scheduler.acquire(_spec("a", 6000)))
    await _turns()
    engine.stop_gate.set()
    scheduler.release(await asyncio.wait_for(b, 1))
    instance = await asyncio.wait_for(a, 1)

    assert instance.key == "a"
    assert engine.spawned == [("a", "cuda:0"), ("b", "cuda:0"), ("a", "cuda:0")]
    scheduler.release(instance)


async def test_a_request_for_a_load_that_never_ends_times_out() -> None:
    engine = FakeEngine()
    engine.gate = asyncio.Event()
    scheduler = sched.Scheduler(
        {"fake": engine},
        FakeDevices({"cuda:0": 10_000}),
        reserve_mb={"cuda:0": 0},
        queue_timeout=0.05,
    )
    first = asyncio.create_task(scheduler.acquire(_spec("a", 1000)))
    await _turns()

    with pytest.raises(
        sched.QueueFullError,
        match="Waited 0.05 s for a model to finish or load",
    ):
        await scheduler.acquire(_spec("a", 1000))
    first.cancel()


async def test_an_instance_put_on_the_cpu_for_want_of_memory_moves_back() -> (
    None
):
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    devices.foreign["cuda:0"] = 7000
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    async with scheduler.use(_spec("a", 4000, ("cuda:0", "cpu"))) as first:
        assert first.placement.device == "cpu"

    devices.foreign["cuda:0"] = 0
    async with scheduler.use(_spec("a", 4000, ("cuda:0", "cpu"))) as second:
        assert second.placement.device == "cuda:0"

    assert engine.spawned == [("a", "cpu"), ("a", "cuda:0")]
    assert engine.stopped == ["a"]


async def test_an_instance_on_the_cpu_after_a_failed_start_stays() -> None:
    engine = FakeEngine(fail_on=("cuda:0",))
    scheduler = _scheduler(engine, FakeClock())
    for _ in range(2):
        async with scheduler.use(_spec("a", 1000, ("cuda:0", "cpu"))) as one:
            assert one.placement.device == "cpu"

    assert engine.spawned == [("a", "cpu")]


async def test_a_load_is_measured_by_its_devices_growth_in_a_container() -> (
    None
):
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=False)
    machine.foreign["cuda:0"] = 2000
    scheduler = _sim_scheduler(machine, sim.Engine(machine, {"a": 0.75}))

    async with scheduler.use(_sim_spec("a", 4000)) as instance:
        assert instance.measured_mb == 3000
        assert not instance.measured_exactly

    # 12 288 - 2000 of other programs - the 512 reserve; "a" holds 3000 of
    # its 4000 and is counted at that, not as another program's.
    assert scheduler.capacity_mb("cuda:0") == 9776


async def test_a_load_in_progress_does_not_send_others_to_the_cpu() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=False)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    scheduler = _sim_scheduler(machine, engine)
    engine.gates["a"] = asyncio.Event()
    a = asyncio.create_task(scheduler.acquire(_sim_spec("a", 8000)))
    await _turns()

    # "a" already holds its 8000 but is not measured yet.
    b = asyncio.create_task(
        scheduler.acquire(_sim_spec("b", 5000, ("cuda:0", "cpu")))
    )
    await _turns()
    assert not b.done()
    engine.gates["a"].set()
    scheduler.release(await a)

    instance = await asyncio.wait_for(b, 1)
    assert instance.placement.device == "cuda:0"


async def test_a_load_in_progress_does_not_refuse_a_gpu_only_model() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=False)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    scheduler = _sim_scheduler(machine, engine)
    engine.gates["a"] = asyncio.Event()
    a = asyncio.create_task(scheduler.acquire(_sim_spec("a", 8000)))
    await _turns()

    b = asyncio.create_task(scheduler.acquire(_sim_spec("b", 5000)))
    await _turns()
    engine.gates["a"].set()
    scheduler.release(await a)

    # It waits for "a", then evicts it: never "insufficient memory".
    instance = await asyncio.wait_for(b, 1)
    assert instance.key == "b"


async def test_a_measurement_taken_while_another_engine_works_is_dropped() -> (
    None
):
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=False)
    machine.foreign["cuda:0"] = 1000
    engine = sim.Engine(machine, {"a": 0.5, "b": 0.5, "c": 0.5})
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 6000)))
    engine.gates["b"] = asyncio.Event()
    b = asyncio.create_task(scheduler.acquire(_sim_spec("b", 4000)))
    await _turns()

    # "a" grows by 3000 while "b" loads: that growth is not "b"'s.
    a = await scheduler.acquire(_sim_spec("a", 6000))
    engine.work(a)
    engine.gates["b"].set()
    b = await b
    scheduler.release(b)
    engine.rest(a)
    scheduler.release(a)
    assert b.measured_mb is None

    # Counted as all theirs, "b"'s memory makes room only by evicting it.
    await scheduler.acquire(_sim_spec("c", 1700))
    for instance in scheduler.instances():
        engine.work(instance)
    assert machine.raw_ooms == []


async def test_an_engine_above_its_reservation_does_not_hide_in_slack() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 0.5, "c": 1.0})
    engine.idle_mb["a"] = 1600
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 1000)))
    scheduler.release(await scheduler.acquire(_sim_spec("b", 6000)))

    # "a" holds 600 more than it reserved; "b" 3000 less.
    free = scheduler.capacity_mb("cuda:0") - scheduler.used_mb("cuda:0")
    assert free == 12_288 - 512 - 600 - 7000
    c = await scheduler.acquire(_sim_spec("c", free))
    b = await scheduler.acquire(_sim_spec("b", 6000))
    engine.work(c)
    engine.work(b)
    assert machine.raw_ooms == []


async def test_a_stop_that_fails_still_frees_the_ledger() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 3000)))
    scheduler.release(await scheduler.acquire(_sim_spec("b", 3000)))
    engine.stop_fails.add("a")

    clock.now += 1000
    await scheduler.reap()

    assert scheduler.instances() == []
    assert scheduler.used_mb("cuda:0") == 0


async def test_a_load_waits_until_its_victims_memory_is_back() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 8000)))
    engine.free_late = True

    b = asyncio.create_task(scheduler.acquire(_sim_spec("b", 8000)))
    await _turns()
    assert not b.done()
    engine.free()

    instance = await asyncio.wait_for(b, 1)
    assert instance.placement.device == "cuda:0"
    assert machine.raw_ooms == []


async def test_a_load_whose_memory_others_took_is_planned_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 8000)))
    engine.free_late = True

    b = asyncio.create_task(scheduler.acquire(_sim_spec("b", 8000)))
    await _turns()
    # Another program takes what "a" gave back before "b" could start.
    machine.foreign["cuda:0"] = 6000
    engine.free()
    clock.now += 31

    with pytest.raises(
        sched.InsufficientMemoryError, match="other programs use 5.9 GB"
    ) as raised:
        await asyncio.wait_for(b, 1)
    assert raised.value.causes == {"others"}
    assert scheduler.instances() == []
    assert machine.raw_ooms == []


async def test_the_reaper_relieves_a_device_while_an_engine_works() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=False)
    engine = sim.Engine(machine, {"a": 1.0, "b": 0.5})
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("b", 4000)))
    a = await scheduler.acquire(_sim_spec("a", 4000))
    engine.work(a)

    # Even counting "a" at its whole reservation, other programs now use
    # memory "b" was promised.
    machine.foreign["cuda:0"] = 5000
    await scheduler.reap()

    assert [i.key for i in scheduler.instances()] == ["a"]
    scheduler.release(a)


async def test_the_reaper_leaves_what_other_programs_take_of_half_the_reserve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"chat": 1.0, "small": 1.0, "image": 1.0})
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    chat = await scheduler.acquire(_sim_spec("chat", 6000))
    scheduler.release(await scheduler.acquire(_sim_spec("small", 300)))
    clock.now += 1
    scheduler.release(
        await scheduler.acquire(_sim_spec("image", 8000, min_mb=2000))
    )
    # The image was granted every MiB the others and the reserve left.
    assert scheduler.used_mb("cuda:0") == 12_288 - 512

    # Once the image's engine runs, the driver holds a few MiB it names no
    # process for.
    machine.foreign["cuda:0"] = 14
    await scheduler.reap()
    machine.foreign["cuda:0"] = 256
    await scheduler.reap()
    assert [i.key for i in scheduler.instances()] == ["chat", "small", "image"]

    # Past half the reserve: unloading "small" alone would leave less than
    # all of it.
    machine.foreign["cuda:0"] = 400
    await scheduler.reap()
    assert [i.key for i in scheduler.instances()] == ["chat"]
    assert scheduler.used_mb("cuda:0") <= scheduler.capacity_mb("cuda:0")
    assert machine.raw_ooms == []
    scheduler.release(chat)


async def test_a_shrunk_instance_regrows_once_its_neighbour_unloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    grants = []
    engine.on_spawn = lambda device, grant: grants.append(grant)
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 6000)))
    shrunk = await scheduler.acquire(_sim_spec("b", 8000, min_mb=2000))
    scheduler.release(shrunk)
    assert [note.code for note in scheduler.notes(shrunk)] == ["shared"]
    longer = dataclasses.replace(
        _sim_spec("b", 8000, min_mb=2000), keep_alive=900
    )
    scheduler.release(await scheduler.acquire(longer))

    clock.now += 61
    # Its neighbour is cold but loaded: unloading it to grow would undo the
    # share at its next request.
    kept = await scheduler.acquire(_sim_spec("b", 8000, min_mb=2000))
    assert kept.reserved_mb == 5776
    scheduler.release(kept)
    clock.now += 240
    await scheduler.reap()
    assert [i.key for i in scheduler.instances()] == ["b"]
    engine.free_late = True
    regrown = asyncio.create_task(
        scheduler.acquire(_sim_spec("b", 8000, min_mb=2000))
    )
    await _turns()
    # Not before its own memory is back.
    assert not regrown.done()
    engine.free()
    instance = await asyncio.wait_for(regrown, 1)

    assert grants == [6000, 5776, 8000]
    assert instance.reserved_mb == 8000
    # A restart keeps the longest keep-alive any request asked for.
    assert instance.keep_alive == 900
    assert scheduler.notes(instance) == ()
    assert [i.key for i in scheduler.instances()] == ["b"]
    assert machine.raw_ooms == []
    scheduler.release(instance)


@pytest.mark.parametrize(
    ("chat_least", "ram_mb", "grants", "loaded"),
    [
        # Qwen4 32k: both fit at their least, so the picture leaves the
        # chat room to come back shrunk beside it, and nothing loads again.
        (8807, 32_768, [11_397, 2574, 8823], [("image", 2574), ("chat", 8823)]),
        # Qwen4 131k: they never fit together, so each evicts the other.
        (10_027, 32_768, [11_397, 8488] * 3, [("image", 8488)]),
        # 32k, but RAM cannot hold the experts and the picture's weights
        # both leave out of the GPU (15,618 + 5,898 MiB): the picture takes
        # the whole GPU rather than shrink for nothing.
        (8807, 15_618 + 5898 + 1023, [11_397, 8488] * 3, [("image", 8488)]),
    ],
)
async def test_a_chat_and_pictures_in_turn_share_the_gpu_where_both_fit(
    monkeypatch: pytest.MonkeyPatch,
    chat_least: int,
    ram_mb: int,
    grants: list[int],
    loaded: list[tuple[str, int]],
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 11_397 + 512, "cpu": ram_mb}, per_pid=True)
    engine = sim.Engine(machine, {"chat": 1.0, "image": 1.0})
    spawned = []
    engine.on_spawn = lambda device, grant: spawned.append(grant)
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    chat = dataclasses.replace(
        _sim_spec("chat", 19_727),
        placements=(
            ledger.Placement(
                "cuda:0", ledger.Need(19_727, chat_least, 4698, regrows=True)
            ),
        ),
    )
    image = _regrowing(_sim_spec("image", 8488, min_mb=2560))

    for spec in [chat, image] * 3:
        clock.now += 10
        scheduler.release(await asyncio.wait_for(scheduler.acquire(spec), 1))
        engine.free()

    assert spawned == grants
    assert [(i.key, i.reserved_mb) for i in scheduler.instances()] == loaded
    assert machine.raw_ooms == []


def _regrowing(spec: ledger.LoadSpec) -> ledger.LoadSpec:
    """`spec`, restarted to grow when it could have 15 % more."""
    return dataclasses.replace(
        spec,
        placements=tuple(
            dataclasses.replace(
                p, need=dataclasses.replace(p.need, regrows=True)
            )
            for p in spec.placements
        ),
    )


@pytest.mark.parametrize("first", ["chat", "image"])
async def test_a_shared_gpu_stays_shared_after_a_pause(
    monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 11_397 + 512, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"chat": 1.0, "image": 1.0})
    spawned = []
    engine.on_spawn = lambda device, grant: spawned.append(grant)
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    chat = _regrowing(_sim_spec("chat", 19_727, min_mb=8807))
    image = _regrowing(_sim_spec("image", 8488, min_mb=2560))
    turns = [chat, image] if first == "chat" else [image, chat]

    async def turn(spec: ledger.LoadSpec) -> None:
        clock.now += 10
        scheduler.release(await asyncio.wait_for(scheduler.acquire(spec), 1))
        engine.free()

    for spec in turns * 3:
        await turn(spec)
    settled = len(spawned)
    # Both cold, both still loaded: neither unloads the other to grow.
    clock.now += 90
    for spec in turns * 2:
        await turn(spec)

    assert settled == 3
    assert len(spawned) == settled
    # Each at about its least: what the one asked for last left the other.
    assert (
        sorted(i.reserved_mb for i in scheduler.instances())
        == {
            "chat": [2574, 8823],
            "image": [2576, 8821],
        }[first]
    )
    assert machine.raw_ooms == []


async def test_capacity_wavering_less_than_15_percent_restarts_nothing() -> (
    None
):
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    grants = []
    engine.on_spawn = lambda device, grant: grants.append(grant)
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 6000)))
    scheduler.pin("a", True)

    for step in range(20):
        machine.foreign["cuda:0"] = 700 * ((step + 1) % 2)
        async with scheduler.use(_sim_spec("b", 8000, min_mb=2000)):
            pass

    # 5776 would be 13 % more than 5076.
    assert grants == [6000, 5076]


async def test_a_load_is_busy_before_a_waiting_request_can_evict_it() -> None:
    engine = FakeEngine()
    engine.gate = asyncio.Event()
    scheduler = _scheduler(engine, FakeClock())
    first = asyncio.create_task(scheduler.acquire(_spec("a", 6000)))
    await _turns()
    second = asyncio.create_task(scheduler.acquire(_spec("b", 6000)))
    await _turns()

    engine.gate.set()
    a = await asyncio.wait_for(first, 1)

    assert a.state is ledger.State.READY
    assert a.busy == 1
    assert engine.stopped == []
    scheduler.release(a)
    scheduler.release(await asyncio.wait_for(second, 1))
    assert engine.stopped == ["a"]


async def test_a_regrow_that_meets_less_memory_is_granted_what_is_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 6000)))
    shrunk = await scheduler.acquire(_sim_spec("b", 8000, min_mb=2000))
    scheduler.release(shrunk)
    assert shrunk.reserved_mb == 5776

    await scheduler.unload("a")  # "b" regrows at its next request.
    engine.free_late = True
    regrow = asyncio.create_task(
        scheduler.acquire(_sim_spec("b", 8000, min_mb=2000))
    )
    await _turns()
    # Another program takes 5 GB of what "a" and "b" gave back: 6.6 GB is
    # left, more than the 5.6 GB "b" was running in.
    machine.foreign["cuda:0"] = 5000
    engine.free()
    await _turns()
    clock.now += 31
    instance = await asyncio.wait_for(regrow, 1)

    assert instance.placement.device == "cuda:0"
    assert instance.reserved_mb == 12_288 - 512 - 5000
    assert machine.raw_ooms == []
    scheduler.release(instance)


async def test_an_elastic_load_whose_memory_was_taken_runs_in_less(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 8000)))
    clock.now += 61
    engine.free_late = True
    b = asyncio.create_task(
        scheduler.acquire(_sim_spec("b", 8000, min_mb=2000))
    )
    await _turns()
    machine.foreign["cuda:0"] = 4000
    engine.free()
    await _turns()
    clock.now += 31
    instance = await asyncio.wait_for(b, 1)

    assert 2000 <= instance.reserved_mb <= 12_288 - 512 - 4000
    assert machine.raw_ooms == []
    scheduler.release(instance)


class _FailsAbove(FakeEngine):
    """Fails to start "b" with a grant above `most`."""

    def __init__(self, most: int) -> None:
        super().__init__()
        self.most = most

    async def spawn(
        self, spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> FakeHandle:
        if spec.key == "b" and grant_mb > self.most:
            raise RuntimeError("out of memory")
        return await super().spawn(spec, device, grant_mb)


async def test_a_regrow_that_fails_to_start_starts_again_in_its_grant() -> None:
    engine = _FailsAbove(3000)
    clock = FakeClock()
    events = []
    scheduler = _scheduler(
        engine,
        clock,
        sizes={"cuda:0": 10_000, "cpu": 50_000},
        on_event=lambda kind, instance: events.append((kind, instance.key)),
    )
    spec = _spec("b", 6000, ("cuda:0", "cpu"), min_mb=2000)
    scheduler.release(await scheduler.acquire(_spec("a", 7000)))
    scheduler.release(await scheduler.acquire(spec))
    await scheduler.unload("a")  # "b" regrows at its next request.

    async with scheduler.use(spec) as instance:
        assert instance.placement.device == "cuda:0"
        assert instance.reserved_mb == 3000

    assert engine.grants == [7000, 3000, 3000]
    # One `loading` per attempt; never `unloaded` while its key is loading.
    assert [kind for kind, key in events if key == "b"] == [
        "loading",
        "loaded",
        "loading",
        "loading",
        "loaded",
    ]


async def test_a_load_waiting_for_room_does_not_hold_up_other_devices() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0, "c": 1.0})
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 8000)))
    engine.free_late = True
    b = asyncio.create_task(scheduler.acquire(_sim_spec("b", 8000)))
    await _turns()
    assert not b.done()  # Waiting for the memory of "a".

    c = asyncio.create_task(
        scheduler.acquire(_sim_spec("c", 1000, devices=("cpu",)))
    )
    await _turns()

    assert c.done()
    engine.free()
    for task in (b, c):
        scheduler.release(await asyncio.wait_for(task, 1))


async def test_a_busy_first_gpu_does_not_leave_the_second_idle() -> None:
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cuda:1": 10_000, "cpu": 50_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    both = ("cuda:0", "cuda:1", "cpu")
    a = await scheduler.acquire(_spec("a", 8000, both))

    b = await asyncio.wait_for(scheduler.acquire(_spec("b", 8000, both)), 1)

    assert b.placement.device == "cuda:1"
    assert scheduler.notes(b) == ()
    scheduler.release(a)
    scheduler.release(b)


async def test_an_instance_on_the_second_gpu_stays_there() -> None:
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cuda:1": 10_000, "cpu": 50_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    both = ("cuda:0", "cuda:1")
    a = await scheduler.acquire(_spec("a", 8000, both))
    scheduler.release(await scheduler.acquire(_spec("b", 8000, both)))
    scheduler.release(a)
    await scheduler.unload("a")

    async with scheduler.use(_spec("b", 8000, both)) as b:
        # As fast on cuda:1 as on cuda:0: not worth a restart.
        assert b.placement.device == "cuda:1"
    assert engine.spawned == [("a", "cuda:0"), ("b", "cuda:1")]


async def test_a_pinned_unmeasured_instance_is_counted_once() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=False)
    engine = sim.Engine(machine, {"p": 0.5, "q": 1.0, "r": 1.0})
    scheduler = _sim_scheduler(machine, engine)
    q = await scheduler.acquire(_sim_spec("q", 4000))
    engine.work(q)  # "q" works while "p" loads: no measure of "p".
    p = await scheduler.acquire(_sim_spec("p", 4000))
    assert p.measured_mb is None
    scheduler.release(p)
    scheduler.pin("p", True)

    # Once "q" is done, 11,776 - 4,000 ("p") = 7,776 >= 5,000: "r" waits.
    r = asyncio.create_task(
        scheduler.acquire(_sim_spec("r", 5000, devices=("cuda:0", "cpu")))
    )
    await _turns()
    assert not r.done()
    engine.rest(q)
    scheduler.release(q)
    instance = await asyncio.wait_for(r, 1)

    assert instance.placement.device == "cuda:0"
    scheduler.release(instance)


async def test_a_pinned_instance_above_its_grant_never_makes_room() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"p": 1.0, "r": 1.0})
    engine.idle_mb["p"] = 5000
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("p", 4000)))
    scheduler.pin("p", True)

    # 11,776 less the 5,000 "p" keeps leaves 6,776 < 7,000, for good.
    r = await asyncio.wait_for(
        scheduler.acquire(_sim_spec("r", 7000, devices=("cuda:0", "cpu"))), 1
    )

    assert r.placement.device == "cpu"
    scheduler.release(r)


async def test_a_restart_whose_need_changed_and_failed_ends_cleanly() -> None:
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    devices.foreign["cuda:0"] = 9000
    old = _spec("m", 4000, ("cuda:0", "cpu"))
    async with scheduler.use(old) as instance:
        assert instance.placement.device == "cpu"
    devices.foreign["cuda:0"] = 0
    engine.fail_on = ("cuda:0",)
    new = dataclasses.replace(
        old,
        placements=(
            ledger.Placement("cuda:0", ledger.Need(4100, 4100)),
            old.placements[1],
        ),
    )

    # Planned and run with its own spec: it fails on the GPU and comes
    # back to the CPU.
    instance = await asyncio.wait_for(scheduler.acquire(new), 1)

    assert instance.placement.device == "cpu"
    assert [note.code for note in instance.notes] == ["cpu"]
    scheduler.release(instance)


async def test_one_failed_reading_does_not_send_a_gpu_model_to_the_cpu() -> (
    None
):
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    failures = iter([True])

    def flaky(device: str, pids: object) -> hardware.Usage | None:
        if device == "cuda:0" and next(failures, False):
            return None
        return devices(device, pids)

    scheduler = sched.Scheduler(
        {"fake": engine},
        flaky,
        reserve_mb={"cuda:0": 0, "cpu": 0},
        clock=FakeClock(),
    )

    async with scheduler.use(_spec("m", 4000, ("cuda:0", "cpu"))) as m:
        assert m.placement.device == "cuda:0"


async def test_an_unreadable_gpu_stands_on_its_last_reading_for_a_while() -> (
    None
):
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    clock = FakeClock()
    broken = set()

    def reads(device: str, pids: object) -> hardware.Usage | None:
        return None if device in broken else devices(device, pids)

    scheduler = sched.Scheduler(
        {"fake": engine},
        reads,
        reserve_mb={"cuda:0": 0, "cpu": 0},
        clock=clock,
    )
    assert scheduler.capacity_mb("cuda:0") == 10_000
    broken.add("cuda:0")
    clock.now += 10

    async with scheduler.use(_spec("m", 4000, ("cuda:0", "cpu"))) as m:
        assert m.placement.device == "cuda:0"
    clock.now += 1

    assert scheduler.capacity_mb("cuda:0") is None


class _SlowStop(FakeEngine):
    """Stops of chosen keys wait for a gate."""

    def __init__(self) -> None:
        super().__init__()
        self.slow: dict[str, asyncio.Event] = {}

    async def stop(self, handle: FakeHandle, keep: bool) -> None:
        del keep  # Unused.
        key = handle.base_url.removeprefix("http://")
        if key in self.slow:
            await self.slow[key].wait()
        self.stopped.append(key)


async def test_a_reaper_tick_during_an_eviction_unloads_nobody_else() -> None:
    engine = _SlowStop()
    clock = FakeClock()
    scheduler = _scheduler(
        engine, clock, sizes={"cuda:0": 10_000, "cpu": 50_000}
    )
    scheduler.release(await scheduler.acquire(_spec("a", 3000)))
    clock.now += 100
    scheduler.release(await scheduler.acquire(_spec("chat", 4000)))
    clock.now += 5  # "a" is cold, "chat" warm.
    engine.slow["a"] = asyncio.Event()
    b = asyncio.create_task(scheduler.acquire(_spec("b", 6000)))
    await _turns()
    assert not b.done()

    await scheduler.reap()  # The tick lands while "a" stops.
    engine.slow["a"].set()
    scheduler.release(await asyncio.wait_for(b, 1))

    assert engine.stopped == ["a"]


async def test_an_engine_that_does_not_stop_is_named_and_asked_again() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0, "c": 1.0})
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 6000)))
    engine.stuck.add("a")
    await scheduler.unload("a")

    with pytest.raises(
        sched.InsufficientMemoryError,
        match="a model Bloom could not stop holds 5.9 GB",
    ) as raised:
        await scheduler.acquire(_sim_spec("b", 8000))
    assert raised.value.causes == {"stray"}
    async with scheduler.use(_sim_spec("c", 8000, min_mb=2000)) as c:
        assert [note.message for note in scheduler.notes(c)] == [
            "Runs in 5.6 GB of the 7.8 GB it wants on the GPU, next to a "
            "model Bloom could not stop, so it is slower."
        ]

    engine.stuck.clear()
    await scheduler.reap()
    async with scheduler.use(_sim_spec("b", 8000)) as b:
        assert b.placement.device == "cuda:0"
    assert machine.raw_ooms == []


async def test_a_shrunk_instance_says_what_it_shares_its_device_with() -> None:
    engine = _SlowStop()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 50_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    a = await scheduler.acquire(_spec("a", 4000))
    devices.foreign["cuda:0"] = 4000
    b = await scheduler.acquire(_spec("b", 6000, min_mb=1000))

    assert [note.message for note in scheduler.notes(b)] == [
        "Runs in 2.0 GB of the 5.9 GB it wants on the GPU, next to a and "
        "other programs, so it is slower."
    ]
    scheduler.release(a)
    engine.slow["a"] = asyncio.Event()
    unloading = asyncio.create_task(scheduler.unload("a"))
    await _turns()
    # A model on its way out is no longer next to it.
    assert [note.message for note in scheduler.notes(b)] == [
        "Runs in 2.0 GB of the 5.9 GB it wants on the GPU, next to other "
        "programs, so it is slower."
    ]
    engine.slow["a"].set()
    await unloading
    devices.foreign["cuda:0"] = 0
    assert [note.message for note in scheduler.notes(b)] == [
        "Runs in 2.0 GB of the 5.9 GB it wants on the GPU, which was all "
        "the GPU had for it when it loaded, so it is slower."
    ]
    scheduler.release(b)


async def test_an_instance_says_it_left_room_for_a_model_it_unloaded() -> None:
    clock = FakeClock()
    scheduler = _scheduler(FakeEngine(), clock)
    scheduler.release(await scheduler.acquire(_spec("a", 8000, min_mb=4000)))

    # `a` holds the GPU: `b` unloads it, and leaves it room to come back.
    b = await scheduler.acquire(_spec("b", 7000, min_mb=3000))

    assert b.reserved_mb == 5984
    assert [note.message for note in scheduler.notes(b)] == [
        "Runs in 5.8 GB of the 6.8 GB it wants on the GPU, leaving room for "
        "a to come back, so it is slower."
    ]
    assert [note.message for note in scheduler.notes(b, unnamed=True)] == [
        "Runs in 5.8 GB of the 6.8 GB it wants on the GPU, leaving room for "
        "other models to come back, so it is slower."
    ]
    scheduler.release(b)
    a = await scheduler.acquire(_spec("a", 8000, min_mb=4000))
    assert a.reserved_mb == 4016
    assert [note.message for note in scheduler.notes(b)] == [
        "Runs in 5.8 GB of the 6.8 GB it wants on the GPU, next to a, so it "
        "is slower."
    ]
    scheduler.release(a)


_ROOM = "leaving room for a to come back"


async def test_an_instance_leaves_room_only_while_the_model_may_come_back() -> (
    None
):
    clock = FakeClock()
    engine = FakeEngine()
    scheduler = _scheduler(
        engine, clock, sizes={"cuda:0": 10_000, "cuda:1": 10_000, "cpu": 20_000}
    )
    a = _spec("a", 8000, min_mb=4000)
    scheduler.release(await scheduler.acquire(a))
    b = await scheduler.acquire(_spec("b", 7000, min_mb=3000))
    scheduler.release(b)
    assert _ROOM in scheduler.notes(b)[0].message

    # A restart that fails starts again as it was, room and all.
    spawn = engine.spawn

    async def only_smaller(
        spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> FakeHandle:
        if grant_mb > b.reserved_mb:
            raise RuntimeError("out of memory")
        return await spawn(spec, device, grant_mb)

    engine.spawn = only_smaller
    with pytest.raises(sched.LoadFailedError, match="runs again as it was"):
        await scheduler.acquire(_spec("b", 7000, min_mb=6500))
    engine.spawn = spawn
    (b,) = scheduler.instances()
    assert _ROOM in scheduler.notes(b)[0].message

    # Loaded again elsewhere, `a` comes back no more.
    elsewhere = _spec("a", 8000, ("cuda:1",), min_mb=4000)
    scheduler.release(await scheduler.acquire(elsewhere))
    assert _ROOM not in scheduler.notes(b)[0].message
    await scheduler.unload("a")

    # Nor once it is cold.
    clock.now += 300
    assert scheduler.notes(b)[0].message == (
        "Runs in 5.8 GB of the 6.8 GB it wants on the GPU, which was all the "
        "GPU had for it when it loaded, so it is slower."
    )


async def test_an_unloaded_instance_leaves_room_for_no_one() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock())
    scheduler.release(await scheduler.acquire(_spec("c", 8000, min_mb=4000)))
    a = await scheduler.acquire(_spec("a", 8000, min_mb=4000))
    scheduler.release(a)
    assert [i.key for i in a.room_for] == ["c"]

    scheduler.release(await scheduler.acquire(_spec("b", 7000, min_mb=6500)))

    # Unloaded, or unloaded instances would hold each other, more at every
    # swap.
    assert a not in scheduler.instances()
    assert a.room_for == ()


class _Engine:
    """An engine's process, without children."""

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def children(self, recursive: bool) -> list:
        del recursive  # Unused.
        return []


@pytest.mark.parametrize(
    ("others", "klein", "shmem", "capacity"),
    [
        # Round seven: the kernel took sd-server's pages out of its RSS,
        # its anonymous ones to swap, but RAM still held its shared ones
        # (system Shmem did not move): they are still klein's, and both
        # models stay.
        (4338, 13 + 6010, 123 + 6010, 31_000 - 1024 - 4338),
        # Written out to swap, the shared ones left RAM too, as other
        # programs grew into it: that reads as theirs, less at most their
        # own shared memory (123 MiB of tmpfs), resident in no engine.
        (4338 + 6010, 13, 123, 31_000 - 1024 - (4338 + 6010 - 123)),
    ],
    ids=["reclaimed", "swapped"],
)
async def test_shared_memory_out_of_an_engine_counts_while_ram_holds_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    others: int,
    klein: int,
    shmem: int,
    capacity: int,
) -> None:
    monkeypatch.setattr(psutil, "Process", _Engine)

    def status(pid: int, anon: int, shmem: int, swap: int) -> None:
        (tmp_path / str(pid)).mkdir(exist_ok=True)
        (tmp_path / str(pid) / "status").write_text(
            f"VmSwap:\t{swap * 1024} kB\nRssAnon:\t{anon * 1024} kB\n"
            f"RssShmem:\t{shmem * 1024} kB\n"
        )

    # Qwen4 and klein q8 at their least, as measured, beside 4,338 MiB of
    # other programs, 123 of it their shared memory. `klein` is what
    # klein's engine holds in RAM.
    ram = {"others": 4338, "klein": 0, "shmem": 123}

    def reads(device: str, pids: Collection[int]) -> hardware.Usage:
        own = {pid: hardware._own_ram_mb(pid, tmp_path) for pid in pids}
        qwen = 2000 if 1 in pids else 0
        return hardware.Usage(
            total_mb=31_000,
            used_mb=ram["others"] + qwen + ram["klein"],
            held_mb={pid: held for pid, (held, _) in own.items()},
            shared_mb={pid: shared for pid, (_, shared) in own.items()},
            shmem_mb=ram["shmem"],
        )

    scheduler = sched.Scheduler(
        {"fake": FakeEngine()}, reads, reserve_mb={"cpu": 1024}
    )
    status(1, 2000, 0, 0)
    status(2, 846, 6010, 0)
    scheduler.release(await scheduler.acquire(_spec("qwen", 15_614, ("cpu",))))
    scheduler.release(await scheduler.acquire(_spec("klein", 7805, ("cpu",))))
    ram.update(klein=846 + 6010, shmem=123 + 6010)
    await scheduler.reap()

    # Qwen4 reads its weights: the kernel takes sd-server's pages out of
    # its resident set.
    status(2, 13, 0, 819)
    ram.update(others=others, klein=klein, shmem=shmem)

    assert scheduler.capacity_mb("cpu") == capacity
    await scheduler.reap()
    if others == 4338:
        assert {i.key for i in scheduler.instances()} == {"klein", "qwen"}
        # An engine that exited holds nothing, even before it is dropped.
        scheduler.get("klein").handle.exited = True
        assert scheduler.capacity_mb("cpu") == capacity - 6010


async def test_a_shrunk_instance_names_an_admin_cap() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(
        engine,
        FakeClock(),
        sizes={"cuda:0": 10_000, "cpu": 50_000},
        cap_mb={"cuda:0": 5000},
    )
    a = await scheduler.acquire(_spec("a", 3000))
    b = await scheduler.acquire(_spec("b", 6000, min_mb=1000))

    assert [note.message for note in scheduler.notes(b)] == [
        "Runs in 2.0 GB of the 5.9 GB it wants on the GPU, next to a, within "
        "the 4.9 GB an admin allows models there, so it is slower."
    ]
    scheduler.release(a)
    scheduler.release(b)


async def test_loads_on_one_device_start_one_at_a_time() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=False)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    engine.gates["a"] = asyncio.Event()
    scheduler = _sim_scheduler(machine, engine)
    a = asyncio.create_task(scheduler.acquire(_sim_spec("a", 3000)))
    b = asyncio.create_task(scheduler.acquire(_sim_spec("b", 4000)))
    await _turns()

    # "b" starts once "a" is loaded, so "a"'s growth is its own.
    assert [process.key for process in machine.processes] == ["a"]
    engine.gates["a"].set()
    a, b = await asyncio.wait_for(asyncio.gather(a, b), 1)
    assert a.measured_mb == 3000
    scheduler.release(a)
    scheduler.release(b)


async def test_a_measurement_taken_while_another_engine_stops_is_dropped() -> (
    None
):
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=False)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 3000)))
    engine.gates["b"] = asyncio.Event()
    b = asyncio.create_task(scheduler.acquire(_sim_spec("b", 4000)))
    await _turns()

    # "a" frees 3000 while "b" loads: "b"'s growth would read 1000.
    await scheduler.unload("a")
    engine.gates["b"].set()
    b = await asyncio.wait_for(b, 1)

    assert b.measured_mb is None
    scheduler.release(b)


class _SlowSimStop(sim.Engine):
    """Simulated engines whose stops of chosen keys wait for a gate."""

    def __init__(
        self, machine: sim.Machine, resident: dict[str, float]
    ) -> None:
        super().__init__(machine, resident)
        self.slow: dict[str, asyncio.Event] = {}

    async def stop(self, handle: sim.Process, keep: bool) -> None:
        if handle.key in self.slow:
            await self.slow[handle.key].wait()
        await super().stop(handle, keep)


async def test_a_restarts_old_engine_counts_as_ours_while_it_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = _SlowSimStop(machine, {"x": 1.0, "a": 1.0, "c": 1.0})
    scheduler = _sim_scheduler(machine, engine)
    scheduler.release(await scheduler.acquire(_sim_spec("x", 6000)))
    a = _sim_spec("a", 8000, min_mb=2000)
    scheduler.release(await scheduler.acquire(a))
    await scheduler.unload("x")
    engine.slow["a"] = asyncio.Event()
    regrown = asyncio.create_task(scheduler.acquire(a))
    await _turns()

    # The old "a" holds 5.6 GB until it has stopped: Bloom's, not another
    # program's, so "c" waits for it rather than being refused.
    c = asyncio.create_task(scheduler.acquire(_sim_spec("c", 7000)))
    await _turns()
    assert not c.done()
    engine.slow["a"].set()
    regrown = await asyncio.wait_for(regrown, 1)
    assert regrown.reserved_mb == 8000
    scheduler.release(regrown)
    c = await asyncio.wait_for(c, 1)

    assert c.placement.device == "cuda:0"
    assert machine.raw_ooms == []
    scheduler.release(c)


async def test_a_device_unreadable_when_a_load_starts_has_no_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    clock = FakeClock()
    broken = set()

    def reads(device: str, pids: object) -> hardware.Usage | None:
        if device in broken:
            clock.now += 10
            return None
        return devices(device, pids)

    def on_event(kind: str, instance: ledger.Instance) -> None:
        del instance  # Any.
        if kind == "loading":
            broken.add("cuda:0")

    scheduler = sched.Scheduler(
        {"fake": engine},
        reads,
        reserve_mb={"cuda:0": 0, "cpu": 0},
        clock=clock,
        on_event=on_event,
    )

    # Planned while it could be read; not started, then planned again.
    with pytest.raises(
        sched.InsufficientMemoryError, match="Bloom cannot read the GPU"
    ) as raised:
        await asyncio.wait_for(scheduler.acquire(_spec("m", 4000)), 1)
    assert raised.value.causes == {"unreadable"}
    assert engine.spawned == []


async def test_unpinning_lets_a_waiting_load_evict_the_model() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    scheduler.release(await scheduler.acquire(_spec("p", 5000)))
    scheduler.pin("p", True)
    busy = await scheduler.acquire(_spec("x", 4000))
    r = asyncio.create_task(scheduler.acquire(_spec("r", 5000)))
    await _turns()
    assert not r.done()

    scheduler.pin("p", False)
    r = await asyncio.wait_for(r, 1)

    assert engine.stopped == ["p"]
    scheduler.release(r)
    scheduler.release(busy)


async def test_a_model_unloaded_for_another_says_so_while_it_loads_again() -> (
    None
):
    engine = FakeEngine()
    clock = FakeClock()
    scheduler = _scheduler(engine, clock)
    async with scheduler.use(_spec("a", 6000)):
        pass
    clock.now += 1
    async with scheduler.use(dataclasses.replace(_spec("b", 6000), name="B")):
        pass
    assert engine.stopped == ["a"]

    engine.gate = asyncio.Event()
    again = asyncio.create_task(scheduler.acquire(_spec("a", 6000)))
    await _turns()
    loading = scheduler.get("a")
    assert loading.state is ledger.State.LOADING
    assert [note.message for note in scheduler.notes(loading)] == [
        "Loading again, because B needed the memory it was using."
    ]
    engine.gate.set()
    instance = await asyncio.wait_for(again, 1)

    # Said while it loads, not of what it does once loaded.
    assert scheduler.notes(instance) == ()
    assert instance.notes[0].code == "reloaded"
    scheduler.release(instance)


async def test_a_model_that_loads_again_elsewhere_still_says_why() -> None:
    engine = FakeEngine()
    clock = FakeClock()
    scheduler = _scheduler(engine, clock)
    devices = ("cuda:0", "cpu")
    async with scheduler.use(_spec("a", 6000, devices)):
        pass
    clock.now += 1
    async with scheduler.use(dataclasses.replace(_spec("b", 6000), name="B")):
        pass
    engine.fail_on = ("cuda:0",)

    async with scheduler.use(_spec("a", 6000, devices)) as instance:
        assert instance.placement.device == "cpu"
        assert [note.code for note in instance.notes] == ["reloaded", "cpu"]


async def test_no_reloaded_note_once_its_keep_alive_would_have_ended() -> None:
    engine = FakeEngine()
    clock = FakeClock()
    scheduler = _scheduler(engine, clock)
    async with scheduler.use(_spec("a", 6000, keep_alive=60)):
        pass
    async with scheduler.use(_spec("b", 6000)):
        pass

    clock.now += 60
    async with scheduler.use(_spec("a", 6000, keep_alive=60)) as instance:
        assert instance.notes == ()


async def test_no_reloaded_note_after_an_unload_by_hand_or_keep_alive() -> None:
    clock = FakeClock()
    scheduler = _scheduler(FakeEngine(), clock)
    async with scheduler.use(_spec("a", 6000, keep_alive=60)):
        pass
    await scheduler.unload("a")
    async with scheduler.use(_spec("a", 6000, keep_alive=60)) as instance:
        assert instance.notes == ()
    clock.now += 60
    await scheduler.reap()
    async with scheduler.use(_spec("a", 6000, keep_alive=60)) as instance:
        assert instance.notes == ()


async def test_a_model_unloaded_for_other_programs_says_so() -> None:
    devices = FakeDevices({"cuda:0": 10_000})
    scheduler = sched.Scheduler(
        {"fake": FakeEngine()}, devices, reserve_mb={"cuda:0": 512}
    )
    async with scheduler.use(_spec("a", 6000)):
        pass
    devices.foreign["cuda:0"] = 4000
    await scheduler.reap()
    assert scheduler.get("a") is None

    devices.foreign["cuda:0"] = 0
    async with scheduler.use(_spec("a", 6000)) as instance:
        assert [note.message for note in instance.notes] == [
            "Loading again, because other programs needed the memory it "
            "was using."
        ]


async def test_a_restart_says_why_while_it_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"a": 1.0, "b": 1.0})
    clock = FakeClock()
    scheduler = _sim_scheduler(machine, engine, clock=clock)
    scheduler.release(await scheduler.acquire(_sim_spec("a", 6000)))
    scheduler.release(
        await scheduler.acquire(_sim_spec("b", 8000, min_mb=2000))
    )

    await scheduler.unload("a")
    engine.free_late = True
    regrown = asyncio.create_task(
        scheduler.acquire(_sim_spec("b", 8000, min_mb=2000))
    )
    await _turns()
    restarting = scheduler.get("b")
    assert [note.message for note in scheduler.notes(restarting)] == [
        "Restarting with more memory, so that it runs faster."
    ]
    engine.free()
    instance = await asyncio.wait_for(regrown, 1)
    assert scheduler.notes(instance) == ()
    scheduler.release(instance)


# Merged LoRAs: an engine keeps every set it merged until it stops.


def _merged(
    strength: float, mb: int = 4000, min_mb: int = 2000
) -> ledger.LoadSpec:
    """A model asked with one LoRA merged into its weights at `strength`."""
    base = _spec("x", mb, ram_mb=100, min_mb=min_mb)
    lora = sdcpp.Lora("a.safetensors", pathlib.Path("a"), strength, True)
    return sdcpp.for_loras(base, (lora,), 100, 500)


class _FailOnce(FakeEngine):
    """Fails its next spawn once told to."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_next = False

    async def spawn(
        self, spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> FakeHandle:
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("out of memory")
        return await super().spawn(spec, device, grant_mb)


async def test_a_failed_restart_for_other_loras_runs_as_it_was() -> None:
    engine = _FailOnce()
    scheduler = _scheduler(engine, FakeClock())
    scheduler.release(await scheduler.acquire(_merged(1.0)))
    engine.fail_next = True

    with pytest.raises(
        sched.LoadFailedError,
        match="with these LoRAs merged into its weights, and runs again as "
        "it was, without them. Try again",
    ):
        await scheduler.acquire(_merged(0.5))

    (instance,) = scheduler.instances()
    assert instance.spec.merged == (("a.safetensors", 1.0),)
    assert instance.busy == 0


async def test_requests_for_other_loras_are_served_in_order() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    order = []
    first = await scheduler.acquire(_merged(1.0))

    async def ask(strength: float, tag: str) -> None:
        instance = await scheduler.acquire(_merged(strength))
        order.append((tag, instance.spec.merged[0][1]))
        await asyncio.sleep(0)
        scheduler.release(instance)

    other = asyncio.create_task(ask(0.5, "other"))
    await _turns()
    same = asyncio.create_task(ask(1.0, "same"))
    await _turns()
    # Behind the restart, though its set is loaded: none starves.
    assert order == []
    scheduler.release(first)
    await asyncio.gather(other, same)

    assert order == [("other", 0.5), ("same", 1.0)]
    assert len(engine.spawned) == 3


async def test_a_restart_for_other_loras_keeps_leaving_room() -> None:
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    scheduler.release(await scheduler.acquire(_spec("a", 8000, min_mb=4000)))
    # `x` unloads `a`, and leaves it room to come back.
    x = await scheduler.acquire(_merged(1.0, mb=7000, min_mb=3000))
    scheduler.release(x)
    assert x.reserved_mb == 5984

    x = await scheduler.acquire(_merged(0.5, mb=7000, min_mb=3000))

    assert x.spec.merged == (("a.safetensors", 0.5),)
    assert engine.grants[-1] == x.reserved_mb == 5984
    assert "leaving room for a to come back" in scheduler.notes(x)[-1].message
    scheduler.release(x)
    a = await scheduler.acquire(_spec("a", 8000, min_mb=4000))
    assert [i.key for i in scheduler.instances()] == ["x", "a"]
    scheduler.release(a)


async def test_an_engine_that_merged_nothing_takes_its_first_set_in_place() -> (
    None
):
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    scheduler.release(await scheduler.acquire(_spec("x", 4000, ram_mb=100)))

    x = await scheduler.acquire(_merged(1.0))

    # No restart: it reserves what the set adds to its want, and the RAM.
    assert engine.spawned == [("x", "cuda:0")]
    assert x.reserved_mb == _merged(1.0).placements[0].need.want_mb
    assert x.spec.merged == (("a.safetensors", 1.0),)
    scheduler.release(x)


async def test_a_first_set_keeps_leaving_room_for_a_model_to_come_back() -> (
    None
):
    engine = FakeEngine()
    scheduler = _scheduler(engine, FakeClock())
    scheduler.release(await scheduler.acquire(_spec("a", 8000, min_mb=4000)))
    # `x` unloads `a`, and leaves it room to come back.
    plain = _spec("x", 7000, ram_mb=100, min_mb=3000)
    scheduler.release(await scheduler.acquire(plain))

    x = await scheduler.acquire(_merged(1.0, mb=7000, min_mb=3000))

    # In place, the set would take what `a` comes back in: x restarts in
    # what it held instead.
    assert len(engine.spawned) == 3
    assert x.reserved_mb == 5984
    assert "leaving room for a to come back" in scheduler.notes(x)[-1].message
    scheduler.release(x)
    a = await scheduler.acquire(_spec("a", 8000, min_mb=4000))
    assert [i.key for i in scheduler.instances()] == ["x", "a"]
    scheduler.release(a)


async def test_a_first_set_in_place_all_the_same_says_it_left_no_room() -> None:
    engine = FakeEngine()
    devices = FakeDevices({"cuda:0": 10_000, "cpu": 20_000})
    scheduler = _scheduler(engine, FakeClock(), devices=devices)
    scheduler.release(await scheduler.acquire(_spec("a", 8000, min_mb=4000)))
    plain = _spec("x", 7000, ram_mb=100, min_mb=3000)
    scheduler.release(await scheduler.acquire(plain))
    # RAM for the set's copy, not for a restart in what x held.
    held = ledger.held(scheduler.instances()[0], "cpu")
    devices.foreign["cpu"] = 20_000 - held - 1000

    x = await scheduler.acquire(_merged(1.0, mb=7000, min_mb=3000))

    # In place all the same, it took the room left for `a`; its note no
    # longer says it leaves it.
    assert (len(engine.spawned), x.reserved_mb) == (2, 6434)
    assert x.room_for == ()
    assert "room for a" not in scheduler.notes(x)[-1].message
    scheduler.release(x)


async def test_a_restarts_old_engine_is_not_other_programs_in_the_gap() -> None:
    machine = sim.Machine({"cuda:0": 12_288, "cpu": 32_768}, per_pid=True)
    engine = sim.Engine(machine, {"x": 1.0, "y": 1.0})
    engine.copy_mb = {"x": 500}
    seen = []

    def on_event(kind: str, instance: ledger.Instance) -> None:
        # The restart is in the ledger; its old engine has not been asked
        # to stop yet.
        if kind == "loading" and instance.key == "x" and len(seen) < 2:
            reading = scheduler._read("cuda:0")
            refused = scheduler.refuses(_sim_spec("y", 6000))
            seen.append((reading.others_mb, refused))

    scheduler = _sim_scheduler(machine, engine, on_event=on_event)
    plain = _sim_spec("x", 6000, min_mb=6000)
    lora = sdcpp.Lora("a.safetensors", pathlib.Path("a"), 1.0, True)
    first = sdcpp.for_loras(plain, (lora,), 100, 500)
    other = sdcpp.for_loras(
        plain, (dataclasses.replace(lora, multiplier=0.5),), 100, 500
    )
    x = await scheduler.acquire(first)
    engine.work(x, first)
    engine.rest(x)
    scheduler.release(x)

    scheduler.release(await scheduler.acquire(other))

    # Counted as other programs', it would refuse a model that fits once
    # it has stopped.
    assert seen[-1] == (0, False)
