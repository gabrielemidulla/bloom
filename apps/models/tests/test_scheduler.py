"""Tests of the scheduler with fake engines and a fake clock."""

import asyncio
import dataclasses
import itertools

import pytest

from app import hardware
from app import scheduler as sched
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
        self.stopped: list[str] = []
        self.gate: asyncio.Event | None = None
        self.stop_gate: asyncio.Event | None = None
        self._pids = itertools.count(1)

    async def spawn(
        self, spec: sched.LoadSpec, placement: sched.Placement
    ) -> FakeHandle:
        if placement.device in self.fail_on:
            raise RuntimeError("no CUDA libraries")
        self.spawned.append((spec.key, placement.device))
        return FakeHandle(
            f"http://{spec.key}", placement.device, next(self._pids)
        )

    async def health(self, handle: FakeHandle) -> bool:
        if self.gate is not None:
            await self.gate.wait()
        return True

    async def stop(self, handle: FakeHandle) -> None:
        if self.stop_gate is not None:
            await self.stop_gate.wait()
        self.stopped.append(handle.base_url.removeprefix("http://"))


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
) -> sched.LoadSpec:
    return sched.LoadSpec(
        key=key,
        engine="fake",
        placements=tuple(
            sched.Placement(device, mb, 0 if device == "cpu" else ram_mb)
            for device in devices
        ),
        keep_alive=keep_alive,
    )


def _sim_spec(
    key: str, mb: int, devices: tuple[str, ...] = ("cuda:0",)
) -> sched.LoadSpec:
    return dataclasses.replace(_spec(key, mb, devices), engine="sim")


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
        assert instance.state is sched.State.READY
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
        match="needs 5.9 GB on cuda:0, where pinned models hold 5.9 GB, "
        "leaving 3.9 GB",
    ) as raised:
        await scheduler.acquire(_spec("b", 6000))
    assert raised.value.pinned
    assert not raised.value.others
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

    with pytest.raises(sched.QueueFullError, match="Timed out"):
        await scheduler.acquire(_spec("b", 10_000))
    scheduler.release(held)


async def test_too_large_for_every_device_is_refused() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock())

    with pytest.raises(sched.InsufficientMemoryError, match="needs 19.5 GB"):
        await scheduler.acquire(_spec("a", 20_000))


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
    assert instance.state is sched.State.READY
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
    assert raised.value.others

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
        sched.InsufficientMemoryError, match="needs 1.3 GB on cpu"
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
    assert scheduler.get("a").state is sched.State.STOPPING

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

    with pytest.raises(sched.QueueFullError, match="Timed out"):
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


async def test_a_load_fails_when_other_programs_keep_its_memory(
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
    clock.now += 31

    with pytest.raises(
        sched.InsufficientMemoryError, match="other programs took"
    ) as raised:
        await asyncio.wait_for(b, 1)
    assert raised.value.others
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
