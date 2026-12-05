"""The scheduler never over-commits a device, and never stalls or strands.

Each run is a seeded random sequence of requests, finished requests, other
programs growing and shrinking, engines dying, pins and reaper ticks, on a
simulated machine (`tests/sim.py`): one or two GPUs, sometimes an admin's
cap, a driver that attributes memory to processes or one that cannot.
Engines take a few event-loop turns to start, answer and stop, sometimes
fail to stop, return their memory a little after they stopped, and one may
hold up to the reserve more than its estimate while it works. In half the
runs other programs also take memory Bloom reserved but nobody holds yet.

Checked:

- Admission: when an engine starts, what our engines hold or may grow to
  within their reservations, plus what other programs and ended engines
  hold, fits each device less its reserve; the ledger stays within caps.
- No engine runs out of memory, except where other programs took memory
  Bloom had reserved: no scheduler prevents that.
- The scheduler never sees more room on a device than there is; where the
  driver cannot attribute memory, no engine is counted as holding more
  than it does.
- After a reaper tick, no instance whose process exited holds memory, and
  where the driver attributes memory, the ledger fits what other programs
  leave, unless nothing idle is left to unload.
- Where the driver attributes memory, a request goes to a later device
  (the CPU) only when no earlier one could hold it next to pinned instances
  and other programs, even after a wait.
- Liveness: once every request has ended, none is left waiting; then each
  model loads on its preferred device whenever that device could hold it.

Where the driver cannot attribute memory, a load is measured by how much
its device grew; another program allocating during a load would be counted
as the load's, and nothing can tell. Here other programs do not grow while
an engine loads on that device in those runs.
"""

import asyncio
import random

import pytest

from app import scheduler as sched
from tests import sim

_STEPS = 80
_GPU_RESERVE = 512
_RAM_RESERVE = 1024


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class World:
    """One run: the machine, the scheduler and what the checks need."""

    def __init__(self, rng: random.Random) -> None:
        gpus = [f"cuda:{i}" for i in range(rng.choice([1, 1, 2]))]
        sizes = {
            gpu: rng.choice([4096, 6144, 8192, 12_288, 24_576]) for gpu in gpus
        }
        sizes["cpu"] = rng.choice([8192, 16_384, 32_768])
        self.machine = sim.Machine(sizes, per_pid=rng.random() < 0.5)
        self.reserve = {
            d: _RAM_RESERVE if d == "cpu" else _GPU_RESERVE for d in sizes
        }
        self.cap = {
            d: rng.randint(size // 3, size)
            for d, size in sizes.items()
            if rng.random() < 0.2
        }
        self.rude = rng.random() < 0.5
        self.tainted: set[str] = set()
        self.specs, resident, over = _specs(rng, gpus)
        self.engine = sim.Engine(self.machine, resident, over, rng)
        if rng.random() < 0.5:
            # Above its reservation even when idle: its CUDA context alone
            # is larger than the estimate allows for.
            for spec in self.specs:
                if spec.key in over:
                    mb = spec.placements[0].estimate_mb + over[spec.key]
                    self.engine.idle_mb[spec.key] = mb
        self.engine.on_spawn = self.check_admission
        self.clock = Clock()
        self.scheduler = sched.Scheduler(
            {"sim": self.engine},
            self.machine.usage,
            reserve_mb=self.reserve,
            cap_mb=self.cap,
            clock=self.clock,
            on_event=self.check_placement,
        )

    def actual(self, instance: sched.Instance, device: str) -> int:
        """Returns what an instance's process holds on a device now."""
        handle = instance.handle
        return 0 if handle is None else handle.held.get(device, 0)

    def committed(self, device: str) -> int:
        """Returns what is held on a device, or reserved to be held."""
        machine = self.machine
        promised = sum(
            max(0, sched._held(i, device) - self.actual(i, device))
            for i in self.scheduler.instances()
            if i.state is not sched.State.STOPPING
        )
        return machine.foreign[device] + machine.held(device) + promised

    def overshoot(self, device: str) -> int:
        return sum(
            max(0, self.actual(i, device) - sched._held(i, device))
            for i in self.scheduler.instances()
        )

    def room(self, device: str) -> int:
        """Returns what Bloom may hold on a device as things stand."""
        machine = self.machine
        room = (
            machine.sizes[device]
            - self.reserve[device]
            - machine.foreign[device]
            - machine.lingering(device)
            - self.overshoot(device)
        )
        return min(room, self.cap.get(device, room))

    def check_measured(self) -> None:
        """No engine is counted as holding more than it does.

        Where the driver cannot attribute memory, the rest of a device's
        use is other programs': counting an engine above its holding would
        leave room that is not there.
        """
        if self.machine.per_pid:
            return
        for instance in self.scheduler.instances():
            handle, device = instance.handle, instance.placement.device
            if instance.measured_mb is None or handle.exited:
                continue
            counted = min(instance.measured_mb, sched._held(instance, device))
            assert counted <= self.actual(instance, device), instance.key

    def check_capacity(self) -> None:
        """The scheduler never sees more room than there is."""
        for device in self.machine.sizes:
            capacity = self.scheduler.capacity_mb(device)
            assert capacity <= max(0, self.room(device)), device

    def check_admission(self, placement: sched.Placement) -> None:
        for device in sched._needs(placement, placement.estimate_mb):
            limit = self.machine.sizes[device] - self.reserve[device]
            assert self.committed(device) <= limit, ("admission", device)
            assert self.scheduler.used_mb(device) <= self.cap.get(
                device, limit
            ), ("cap", device)

    def check_placement(self, kind: str, instance: sched.Instance) -> None:
        """A later device only when no earlier one could ever hold it."""
        if kind != "loading" or not self.machine.per_pid:
            return
        placements = instance.spec.placements
        for placement in placements[: placements.index(instance.placement)]:
            needs = sched._needs(placement, placement.estimate_mb)
            if any(d not in self.machine.sizes for d in needs):
                continue
            pinned = {
                d: sum(
                    sched._held(i, d)
                    for i in self.scheduler.instances()
                    if i.pinned
                )
                for d in needs
            }
            assert any(
                need > self.room(d) - pinned[d] for d, need in needs.items()
            ), ("went past", placement.device, instance.placement.device)

    def check_relieved(self, before: dict) -> None:
        """After a tick, the ledger fits what other programs leave."""
        instances = self.scheduler.instances()
        assert not any(
            i.handle.exited for i in instances if i.state is sched.State.READY
        )
        for device in self.machine.sizes:
            if not (self.machine.per_pid or device == "cpu"):
                continue
            holders = [i for i in instances if sched._held(i, device)]
            if any(before.get(i) != (i.state, i.busy) for i in holders):
                continue  # Changed during the tick: decided on other facts.
            stuck = sum(
                sched._held(i, device)
                for i in holders
                if i.pinned or not sched._idle(i)
            )
            room = self.room(device)
            assert self.scheduler.used_mb(device) <= room or stuck > room, (
                "not relieved",
                device,
            )

    def foreign_room(self, device: str, *, rude: bool) -> int:
        """Returns the most other programs may use on a device now.

        Politely, what Bloom neither holds nor reserved; rudely, anything
        nobody holds.
        """
        machine = self.machine
        if rude:
            return machine.sizes[device] - machine.held(device)
        limit = machine.sizes[device] - self.reserve[device]
        return limit - (self.committed(device) - machine.foreign[device])


def _specs(
    rng: random.Random, gpus: list[str]
) -> tuple[list[sched.LoadSpec], dict[str, float], dict[str, int]]:
    specs, resident, over = [], {}, {}
    orders = [(*gpus, "cpu"), tuple(gpus), ("cpu",), (gpus[-1], "cpu")]
    for index in range(rng.randint(3, 7)):
        key = f"m{index}"
        mb = rng.randint(300, 14_000)
        ram = rng.choice([0, 600, 1324])
        specs.append(
            sched.LoadSpec(
                key=key,
                engine="sim",
                placements=tuple(
                    sched.Placement(d, mb, ram) for d in rng.choice(orders)
                ),
                keep_alive=rng.choice([30, 300]),
            )
        )
        resident[key] = rng.uniform(0.5, 1.0)
    # One estimate is too small: its engine works above its reservation.
    over[rng.choice(specs).key] = rng.randint(0, _GPU_RESERVE - 1)
    return specs, resident, over


async def _request(
    world: World, spec: sched.LoadSpec, done: asyncio.Event
) -> None:
    scheduler, engine = world.scheduler, world.engine
    try:
        instance = await scheduler.acquire(spec)
    except sched.SchedulerError:
        return
    engine.work(instance)
    try:
        await done.wait()
    finally:
        engine.rest(instance)
        scheduler.release(instance)


async def _turns(count: int = 5) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


async def _step(world: World, rng: random.Random, running: list) -> None:
    machine, scheduler = world.machine, world.scheduler
    step = rng.choice(
        ["request"] * 4 + ["finish"] * 3 + ["foreign", "kill", "tick", "pin"]
    )
    if step == "request":
        done = asyncio.Event()
        spec = rng.choice(world.specs)
        task = asyncio.create_task(_request(world, spec, done))
        running.append((task, done))
    elif step == "finish" and running:
        running[rng.randrange(len(running))][1].set()
    elif step == "foreign":
        device = rng.choice(list(machine.sizes))
        polite = world.foreign_room(device, rude=False)
        wanted = rng.randint(
            0, max(0, world.foreign_room(device, rude=world.rude))
        )
        if not machine.per_pid and device != "cpu" and machine.loading(device):
            wanted = min(wanted, machine.foreign[device])
        if wanted > polite:
            world.tainted.add(device)
        machine.foreign[device] = wanted
    elif step == "kill":
        ready = [
            i for i in scheduler.instances() if i.state is sched.State.READY
        ]
        if ready:
            process = rng.choice(ready).handle
            process.exited = True
            process.held.clear()
    elif step == "tick":
        world.clock.now += rng.choice([1, 10, 100])
        before = {i: (i.state, i.busy) for i in scheduler.instances()}
        await scheduler.reap()
        await world.engine.settle()
        world.check_relieved(before)
    elif step == "pin" and scheduler.instances():
        instance = rng.choice(scheduler.instances())
        scheduler.pin(instance.key, not instance.pinned)


async def _run(seed: int) -> None:
    rng = random.Random(seed)
    world = World(rng)
    machine, scheduler = world.machine, world.scheduler
    running: list[tuple[asyncio.Task, asyncio.Event]] = []
    for _ in range(_STEPS):
        await _step(world, rng, running)
        await _turns()
        world.check_measured()
        world.check_capacity()
        oom_devices = {oom.rsplit(" ", 1)[1] for oom in machine.raw_ooms}
        assert oom_devices <= world.tainted, machine.raw_ooms

    # Every request ends; nothing may be left waiting.
    for _, done in running:
        done.set()
    for _ in range(50):
        if all(task.done() for task, _ in running):
            break
        world.clock.now += 50
        await scheduler.reap()
        await _turns(10)
    assert all(task.done() for task, _ in running), "a request never ended"
    await world.engine.settle()

    # Then each model goes where it is preferred, if that could hold it.
    machine.foreign = dict.fromkeys(machine.sizes, 0)
    for instance in scheduler.instances():
        scheduler.pin(instance.key, False)
        if not machine.per_pid and instance.state is sched.State.READY:
            # Measured by device growth, which other programs leaving
            # during a load made smaller than true: start afresh.
            await scheduler.unload(instance.key)
    await world.engine.settle()
    for spec in world.specs:
        first = spec.placements[0]
        needs = sched._needs(first, first.estimate_mb)
        fits = all(
            d in machine.sizes and need <= world.room(d)
            for d, need in needs.items()
        )
        try:
            async with scheduler.use(spec) as instance:
                fell_back = instance.spec.placements != spec.placements
                assert not fits or fell_back or instance.placement == first
        except sched.SchedulerError as error:
            assert not fits, (spec.key, error)
        await world.engine.settle()
    await scheduler.shutdown()


@pytest.mark.parametrize("seed", range(300))
async def test_no_sequence_over_commits_or_stalls(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    await _run(seed)
