"""Tests of the scheduler with fake engines and a fake clock."""

import asyncio
import dataclasses

import pytest

from app import scheduler as sched


@dataclasses.dataclass
class FakeHandle:
    base_url: str
    device: str


class FakeEngine:
    """Records spawns and stops; fails on chosen devices."""

    def __init__(self, fail_on: tuple[str, ...] = ()) -> None:
        self.fail_on = fail_on
        self.spawned: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.gate: asyncio.Event | None = None

    async def spawn(
        self, spec: sched.LoadSpec, placement: sched.Placement
    ) -> FakeHandle:
        if placement.device in self.fail_on:
            raise RuntimeError("no CUDA libraries")
        self.spawned.append((spec.key, placement.device))
        return FakeHandle(f"http://{spec.key}", placement.device)

    async def health(self, handle: FakeHandle) -> bool:
        if self.gate is not None:
            await self.gate.wait()
        return True

    async def stop(self, handle: FakeHandle) -> None:
        self.stopped.append(handle.base_url.removeprefix("http://"))


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _spec(
    key: str,
    mb: int,
    devices: tuple[str, ...] = ("cuda:0",),
    keep_alive: float = 300,
) -> sched.LoadSpec:
    return sched.LoadSpec(
        key=key,
        engine="fake",
        placements=tuple(sched.Placement(device, mb) for device in devices),
        keep_alive=keep_alive,
    )


def _scheduler(
    engine: FakeEngine,
    clock: FakeClock,
    budgets: dict[str, int] | None = None,
    **kwargs: object,
) -> sched.Scheduler:
    return sched.Scheduler(
        budgets or {"cuda:0": 10_000, "cpu": 20_000},
        {"fake": engine},
        clock=clock,
        health_interval=0,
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


async def test_measured_usage_replaces_estimate() -> None:
    async def measure(instance: sched.Instance) -> int:
        del instance
        return 3100

    events = []
    scheduler = _scheduler(
        FakeEngine(),
        FakeClock(),
        measure=measure,
        on_event=lambda kind, instance: events.append((kind, instance.key)),
    )

    async with scheduler.use(_spec("a", 4000)) as instance:
        assert instance.measured_mb == 3100
    assert scheduler.used_mb("cuda:0") == 3100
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

    with pytest.raises(sched.InsufficientMemoryError, match="needs 5.9 GB"):
        await scheduler.acquire(_spec("b", 6000))
    assert engine.stopped == []


async def test_falls_back_to_cpu_when_gpu_is_held_by_busy_instance() -> None:
    scheduler = _scheduler(FakeEngine(), FakeClock())
    held = await scheduler.acquire(_spec("a", 8000))

    instance = await scheduler.acquire(_spec("b", 4000, ("cuda:0", "cpu")))

    assert instance.placement.device == "cpu"
    scheduler.release(held)
    scheduler.release(instance)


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
    await asyncio.sleep(0.01)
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
        await asyncio.sleep(0.01)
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
        {"cuda:0": 10_000},
        {"fake": FakeEngine()},
        queue_timeout=0.05,
        health_interval=0,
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
    await asyncio.sleep(0.01)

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
