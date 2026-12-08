"""The scheduler never over-commits a device, and never stalls or strands.

Each run is a seeded random sequence of requests, finished requests, other
programs growing and shrinking, engines dying, pins, reaper ticks and the
clock moving on, on a simulated machine (`tests/sim.py`): one or two GPUs,
sometimes an admin's cap, a driver that attributes memory to processes or
one that cannot. Some models run in less than they want: granted less,
they hold no more than the grant and work more slowly, keeping what it
leaves out in RAM, and they are restarted larger once they could have
15 % more, but for a mixture of experts, which keeps its grant until it
loads again. Some are asked with LoRAs merged into their weights, at
two strengths: like sd-server, an engine keeps a copy in RAM for every set
it was asked for until it ends, and working a set holds more on a GPU than
the budget it was started with. Engines take a few
event-loop turns to start, answer and stop, and a stop now and then many;
they sometimes fail to start, sometimes fail to stop (and then sometimes
keep running), return their memory a little after they stopped, hold more
RAM working than idle, and one may hold up to the reserve more than its
grant while it works. In half the runs other programs also take memory
Bloom reserved but nobody holds yet.

Checked, as violations recorded while the run goes on (a check that
raised inside the scheduler's callbacks would be taken for an engine's
failure) and asserted at its end:

- Admission: when an engine starts, what our running engines and the one
  starting hold or may grow to within their reservations, plus what other
  programs and ended engines hold, fits each of its devices less its
  reserve; the ledger stays within caps.
- No engine runs out of memory, except where other programs took memory
  Bloom had reserved: no scheduler prevents that.
- The scheduler never sees more room on a device than there is; where the
  driver cannot attribute memory, no engine is counted as holding more
  than it does.
- After a reaper tick, no instance whose process exited holds memory, and
  where the driver attributes memory, the ledger exceeds what other
  programs leave by no more than half the device's reserve, and by
  nothing where the reaper unloaded for them, unless nothing idle is left
  to unload or a load or stop is under way there.
- The reaper unloads nothing for other programs while the ledger, less
  what is being stopped, exceeds what they leave by no more than half the
  device's reserve.
- Where the driver attributes memory, a request goes to a slower kind of
  device (the CPU) only when no device of the faster kind could hold even
  the least it runs in next to pinned instances and other programs; and
  is refused only when no device it may use could.
- A model granted less than it wants got at least its least, and no idle
  instance unused for the warm window was left on that device.
- No thrash: an instance restarted on the same device is granted at least
  15 % more than before, unless it restarted for another merged set.
- No engine is asked for a merged set other than the one it started for,
  and no engine on a GPU holds more than its reservation there, beyond
  what its estimate is short of.
- A restart for another merged set, while its instance left room for a
  model that may come back, grows past what it held only if it still
  leaves that room. Restarts only: growing in place is no event, and
  `test_plan` pins it. A restart in what it held that does not fit (more
  RAM than is free, say) rightly falls through to a load that may take
  that room; no run here meets one, and one that did would be flagged.
- No request task ends with an error other than the scheduler's own.
- Liveness: once every request has ended, none is left waiting; then each
  model loads on its preferred kind of device whenever its preferred
  device could hold it.

Where the driver cannot attribute memory, a load is measured by how much
its device grew; another program allocating during a load would be counted
as the load's, and nothing can tell. Here other programs do not grow while
an engine loads on that device in those runs.

The simulated engine holds the RAM the scheduler's own formula reserves
(`ledger.needs`), so a wrong formula cannot fail these properties:
only `test_catalog.test_shipped_image_needs_cover_what_was_measured` ties
it to what engines were measured to hold.
"""

import asyncio
from collections.abc import Callable
import dataclasses
import random

import pytest

from app import hardware
from app import ledger
from app import plan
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

    def __init__(self, rng: random.Random, warm_for: int) -> None:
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
        # Devices the reaper unloaded instances from for other programs.
        self.relieved: set[str] = set()
        self.violations: list[tuple] = []
        self.specs, resident, self.over, copies, past = _specs(rng, gpus)
        self.engine = sim.Engine(self.machine, resident, self.over, rng)
        self.engine.copy_mb = copies
        self.engine.past_mb = past
        if rng.random() < 0.5:
            # Above its reservation even when idle: its CUDA context alone
            # is larger than the estimate allows for.
            for spec in self.specs:
                if spec.key in self.over and spec.plain is None:
                    mb = spec.placements[0].need.min_mb + self.over[spec.key]
                    self.engine.idle_mb[spec.key] = mb
        self.engine.on_spawn = self.check_admission
        self.clock = Clock()
        self.warm_for = warm_for
        self.live: dict[str, ledger.Instance] = {}
        self.scheduler = sched.Scheduler(
            {"sim": self.engine},
            self.machine.usage,
            reserve_mb=self.reserve,
            cap_mb=self.cap,
            warm_for=warm_for,
            clock=self.clock,
            on_event=self.check_placement,
        )
        self._watch_refusals()
        self._watch_relief()

    def violate(self, *what: object) -> None:
        self.violations.append(what)

    def actual(self, instance: ledger.Instance, device: str) -> int:
        """Returns what an instance's process holds on a device now."""
        handle = instance.handle
        return 0 if handle is None else handle.held.get(device, 0)

    def committed(self, device: str) -> int:
        """Returns what is held on a device, or reserved to be held."""
        machine = self.machine
        promised = sum(
            max(0, ledger.held(i, device) - self.actual(i, device))
            for i in self.scheduler.instances()
            if i.state is not ledger.State.STOPPING
        )
        return machine.foreign[device] + machine.held(device) + promised

    def overshoot(self, device: str, *, stopping: bool = True) -> int:
        return sum(
            max(0, self.actual(i, device) - ledger.held(i, device))
            for i in self.scheduler.instances()
            if stopping or i.state is not ledger.State.STOPPING
        )

    def unledgered(self, device: str, *, stopping: bool = True) -> int:
        """Returns what running processes outside the ledger hold.

        Engines that did not stop, and a restart's old engine while it
        stops (with `stopping`).
        """
        known = {i.handle for i in self.scheduler.instances()}
        strays = {i.handle for i in self.scheduler._strays}
        return sum(
            process.held.get(device, 0)
            for process in self.machine.processes
            if not process.exited
            and process not in known
            and (stopping or process in strays)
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
            - self.unledgered(device)
        )
        return min(room, self.cap.get(device, room))

    def room_after_stops(self, device: str) -> int:
        """Returns what Bloom may hold once every stop under way is done."""
        machine = self.machine
        room = (
            machine.sizes[device]
            - self.reserve[device]
            - machine.foreign[device]
            - machine.lingering(device)
            - self.overshoot(device, stopping=False)
            - self.unledgered(device, stopping=False)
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
            counted = min(instance.measured_mb, ledger.held(instance, device))
            if counted > self.actual(instance, device):
                self.violate("measured", instance.key)

    def check_merged(self) -> None:
        """No engine is asked for a merged LoRA set it was not started for.

        It would keep a second merged copy that nothing reserved.
        """
        for process in self.machine.processes:
            if not process.exited and len(process.sets) > 1:
                self.violate("merged", process.key, process.sets)
        for instance in self.scheduler.instances():
            device = instance.placement.device
            if (
                hardware.kind(device) == "cpu"
                or instance.handle is None
                or instance.handle.exited
            ):
                continue
            held = self.actual(instance, device)
            short = self.over.get(instance.key, 0)
            if held > ledger.held(instance, device) + short:
                self.violate("held", instance.key, device, held)

    def check_capacity(self) -> None:
        """The scheduler never sees more room than there is."""
        for device in self.machine.sizes:
            capacity = self.scheduler.capacity_mb(device)
            if capacity > max(0, self.room(device)):
                self.violate("capacity", device, capacity, self.room(device))

    def check_admission(self, spawned_on: str, grant: int) -> None:
        """What runs, and what is starting, fits the starting one's devices.

        Loads that have not started yet are not counted: they start only
        once their devices are read to fit them.
        """
        spawning = next(
            i
            for i in self.scheduler.instances()
            if i.state is ledger.State.LOADING
            and i.handle is None
            and i.placement.device == spawned_on
            and i.reserved_mb == grant
        )
        for device in ledger.needs(spawning.placement, grant):
            promised = sum(
                max(0, ledger.held(i, device) - self.actual(i, device))
                for i in self.scheduler.instances()
                if i.state is not ledger.State.STOPPING
                and (i.handle is not None or i is spawning)
            )
            machine = self.machine
            committed = machine.foreign[device] + machine.held(device)
            limit = machine.sizes[device] - self.reserve[device]
            if committed + promised > limit and device not in self.tainted:
                self.violate("admission", device, committed + promised, limit)
            if self.scheduler.used_mb(device) > self.cap.get(device, limit):
                self.violate("cap", device)

    def check_placement(self, kind: str, instance: ledger.Instance) -> None:
        """A slower device only when no faster one could ever hold it.

        And a grant below the want only once nothing cold was left there,
        and a restart in place only for 15 % more; one for another merged
        set grows past what it held only if it keeps the room its instance
        left for models that may come back.
        """
        if (
            kind in ("unloaded", "failed")
            and self.live.get(instance.key) is instance
        ):
            del self.live[instance.key]
        if kind != "loading":
            return
        before = self.live.get(instance.key)
        self.live[instance.key] = instance
        need = instance.placement.need
        if not need.min_mb <= instance.reserved_mb <= need.want_mb:
            self.violate("grant", instance.key, instance.reserved_mb)
        self._check_room_kept(before, instance)
        if before is not None and before.placement == instance.placement:
            if before.state is ledger.State.LOADING:
                return  # It failed to start: again, in the grant it had.
            # One for another merged LoRA set restarts to run it at all.
            grew = before.spec.merged == instance.spec.merged
            if grew and instance.reserved_mb < 1.15 * before.reserved_mb:
                self.violate("thrash", instance.key)
        if instance.reserved_mb < need.want_mb:
            device = instance.placement.device
            cold = [
                i.key
                for i in self.scheduler.instances()
                if ledger.idle(i)
                and not i.pinned
                and self.clock.now - i.last_used >= self.warm_for
                and ledger.held(i, device)
            ]
            if cold:
                self.violate("cold left", instance.key, cold)
        if not self.machine.per_pid:
            return
        placements = instance.spec.placements
        kind = hardware.kind(instance.placement.device)
        if instance.pinned and before is not None:
            return  # A pinned model restarts where it is, never moved.
        # Nor is one that failed on a device tried there again.
        tried = {p.device for p in (before or instance).spec.placements}
        for placement in placements[: placements.index(instance.placement)]:
            if (
                hardware.kind(placement.device) != kind
                and placement.device in tried
                and self._could_hold(placement, self.room)
                and not self._held_back(instance.spec, placement, self.room)
            ):
                self.violate(
                    "went past", placement.device, instance.placement.device
                )

    def _check_room_kept(
        self, before: ledger.Instance | None, instance: ledger.Instance
    ) -> None:
        if (
            before is None
            or before.state is ledger.State.LOADING
            or before.spec.merged == instance.spec.merged
        ):
            return
        instances = self.scheduler.instances()
        back = plan.awaited(before, instances, self.clock.now, self.warm_for)
        kept = set(back) <= set(instance.room_for)
        least = max(before.reserved_mb, instance.placement.need.min_mb)
        if back and instance.reserved_mb > least and not kept:
            self.violate("room taken", instance.key, back)

    def _could_hold(
        self, placement: ledger.Placement, room: Callable[[str], int]
    ) -> bool:
        """Whether a placement could ever hold its least, given `room`.

        Next to pinned instances; the largest grant leaves the least in
        RAM.
        """
        devices = ledger.needs(placement, placement.need.min_mb)
        if any(d not in self.machine.sizes for d in devices):
            return False
        pinned = [i for i in self.scheduler.instances() if i.pinned]
        rooms = {
            d: room(d) - sum(ledger.held(i, d) for i in pinned) for d in devices
        }
        need = placement.need
        grant = max(need.min_mb, min(need.want_mb, rooms[placement.device]))
        return all(
            mb <= rooms[d] for d, mb in ledger.needs(placement, grant).items()
        )

    def _held_back(
        self,
        spec: ledger.LoadSpec,
        placement: ledger.Placement,
        room: Callable[[str], int],
    ) -> bool:
        """Whether a request is kept off `placement`, on a slower kind.

        A request that needs more than its model's own least (`plain`)
        runs on no slower kind than the model alone could, nor than its
        model is loaded on: it is refused there instead.
        """
        if spec.plain is None:
            return False
        kinds = [hardware.kind(p.device) for p in spec.plain.placements]
        kind = hardware.kind(placement.device)
        faster = set(kinds[: kinds.index(kind)] if kind in kinds else kinds)
        return any(
            i.key == spec.key
            and i.state is not ledger.State.STOPPING
            and hardware.kind(i.placement.device) in faster
            for i in self.scheduler.instances()
        ) or any(
            hardware.kind(p.device) in faster and self._could_hold(p, room)
            for p in spec.plain.placements
        )

    def _watch_refusals(self) -> None:
        """No refusal while a grant of at least the least fits somewhere."""
        decide = self.scheduler._plan

        def watched(spec: ledger.LoadSpec) -> plan.Plan:
            decided = decide(spec)
            if decided.step is plan.Step.REFUSE and self.machine.per_pid:
                for placement in spec.placements:
                    devices = ledger.needs(placement, placement.need.min_mb)
                    if self.tainted & devices.keys():
                        continue
                    if self._could_hold(
                        placement, self.room_after_stops
                    ) and not self._held_back(
                        spec, placement, self.room_after_stops
                    ):
                        self.violate(
                            "refused", spec.key, placement.device, decided
                        )
            return decided

        self.scheduler._plan = watched

    def _watch_relief(self) -> None:
        """The reaper unloads for other programs only what they need."""
        relieve, stop_all = self.scheduler._relieve, self.scheduler._stop_all
        relieving = []

        async def relieve_one(device: str) -> None:
            relieving.append(device)
            try:
                await relieve(device)
            finally:
                relieving.remove(device)

        async def stop(instances: list[ledger.Instance]) -> None:
            if relieving and instances:
                self.check_needless(relieving[-1], instances)
                self.relieved.add(relieving[-1])
            await stop_all(instances)

        self.scheduler._relieve = relieve_one
        self.scheduler._stop_all = stop

    def check_needless(
        self, device: str, victims: list[ledger.Instance]
    ) -> None:
        if device in self.tainted or not (
            self.machine.per_pid or device == "cpu"
        ):
            return
        held = sum(
            ledger.held(i, device)
            for i in self.scheduler.instances()
            if i.state is not ledger.State.STOPPING
        )
        slack = self.reserve[device] // 2
        if held <= self.room_after_stops(device) + slack:
            self.violate("needless eviction", device, [i.key for i in victims])

    def check_relieved(self, before: dict) -> None:
        """After a tick, the ledger fits what other programs leave.

        Within half the reserve; wholly where the reaper unloaded for them.
        """
        instances = self.scheduler.instances()
        if any(
            i.handle.exited for i in instances if i.state is ledger.State.READY
        ):
            self.violate("exited kept")
        for device in self.machine.sizes:
            if not (self.machine.per_pid or device == "cpu"):
                continue
            holders = [i for i in instances if ledger.held(i, device)]
            if any(before.get(i) != (i.state, i.busy) for i in holders):
                continue  # Changed during the tick: decided on other facts.
            if self.scheduler._stopping[device] or any(
                i.state is not ledger.State.READY for i in holders
            ):
                continue  # Relieved once the load or stop is done.
            stuck = sum(
                ledger.held(i, device)
                for i in holders
                if i.pinned or not ledger.idle(i)
            )
            room = self.room(device)
            limit = room
            if device not in self.relieved:
                limit += self.reserve[device] // 2
            if self.scheduler.used_mb(device) > limit and stuck <= room:
                self.violate("not relieved", device)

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
) -> tuple[
    list[ledger.LoadSpec],
    dict[str, float],
    dict[str, int],
    dict[str, int],
    dict[str, int],
]:
    specs, resident, over, copies, past = [], {}, {}, {}, {}
    orders = [(*gpus, "cpu"), tuple(gpus), ("cpu",), (gpus[-1], "cpu")]
    for index in range(rng.randint(3, 7)):
        key = f"m{index}"
        mb = rng.randint(300, 14_000)
        # RAM at its want, and below it besides what the grant leaves out;
        # a mixture of experts is never restarted to grow.
        ram, short, regrows = rng.choice(
            [(0, None, True), (600, None, True), (1324, None, True)] * 2
            + [(2560, 600, True), (6234, None, False)]
        )
        # Half run in as little as a quarter of what they want, off the CPU.
        least = rng.choice([mb, rng.randint(mb // 4, mb)])
        alone = ledger.LoadSpec(
            key=key,
            engine="sim",
            placements=tuple(
                ledger.Placement(
                    d,
                    ledger.Need(mb, mb)
                    if d == "cpu"
                    else ledger.Need(mb, least, ram, short, regrows=regrows),
                )
                for d in rng.choice(orders)
            ),
            keep_alive=rng.choice([30, 300]),
        )
        specs.append(alone)
        resident[key] = rng.uniform(0.5, 1.0)
        if rng.random() < 0.4:
            # Asked with LoRAs merged into its weights, at two strengths:
            # a copy in RAM for each set and more on a GPU working it,
            # priced as `sdcpp.for_loras` does.
            copies[key] = copy = rng.randint(100, 3000)
            past[key] = extra = rng.randint(50, 1500)
            specs += [
                _merged(alone, copy, extra, strength) for strength in (1, 0.5)
            ]
    # One estimate is too small: its engine works above its reservation.
    over[rng.choice(specs).key] = rng.randint(0, _GPU_RESERVE - 1)
    return specs, resident, over, copies, past


def _merged(
    alone: ledger.LoadSpec, copy: int, past: int, strength: float
) -> ledger.LoadSpec:
    """`alone` asked with a LoRA merged at `strength`, priced for it.

    Its copy in RAM, and on a GPU what working it holds there besides.
    """

    def priced(device: str, need: ledger.Need) -> ledger.Need:
        least_ram = need.min_ram_mb
        extra = 0 if device == "cpu" else past
        return dataclasses.replace(
            need,
            want_mb=need.want_mb + extra,
            min_mb=need.min_mb + extra,
            ram_mb=need.ram_mb + copy,
            min_ram_mb=None if least_ram is None else least_ram + copy,
        )

    return dataclasses.replace(
        alone,
        placements=tuple(
            dataclasses.replace(p, need=priced(p.device, p.need))
            for p in alone.placements
        ),
        plain=alone,
        merged=(("lora", strength),),
    )


class _Job:
    """One request: done once each unit of its work was finished."""

    def __init__(self) -> None:
        self.units = 1
        self.done = asyncio.Event()

    def finish_one(self) -> None:
        self.units -= 1
        if self.units <= 0:
            self.done.set()


async def _request(world: World, spec: ledger.LoadSpec, job: _Job) -> None:
    scheduler, engine = world.scheduler, world.engine
    try:
        instance = await scheduler.acquire(spec)
    except sched.SchedulerError:
        return
    job.units = engine.work(instance, spec)
    try:
        await job.done.wait()
    finally:
        engine.rest(instance)
        scheduler.release(instance)


async def _turns(count: int = 5) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


async def _step(world: World, rng: random.Random, running: list) -> None:
    machine, scheduler = world.machine, world.scheduler
    step = rng.choice(
        ["request"] * 4
        + ["finish"] * 4
        + ["foreign", "kill", "tick", "stray tick", "pin", "wait"]
    )
    if step == "request":
        job = _Job()
        spec = rng.choice(world.specs)
        task = asyncio.create_task(_request(world, spec, job))
        running.append((task, job))
    elif step == "finish" and running:
        running[rng.randrange(len(running))][1].finish_one()
    elif step == "wait":
        world.clock.now += rng.choice([5, 30, world.warm_for])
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
            i for i in scheduler.instances() if i.state is ledger.State.READY
        ]
        if ready:
            process = rng.choice(ready).handle
            process.exited = True
            process.held.clear()
    elif step == "tick":
        world.clock.now += rng.choice([1, 10, 100])
        before = {i: (i.state, i.busy) for i in scheduler.instances()}
        world.relieved.clear()
        await scheduler.reap()
        await world.engine.settle()
        world.check_relieved(before)
    elif step == "stray tick":
        # A tick that lands among loads and stops under way, as the
        # reaper's do.
        await scheduler.reap()
    elif step == "pin" and scheduler.instances():
        instance = rng.choice(scheduler.instances())
        scheduler.pin(instance.key, not instance.pinned)


async def _run(seed: int, warm_for: int) -> None:
    rng = random.Random(seed)
    world = World(rng, warm_for)
    machine, scheduler = world.machine, world.scheduler
    running: list[tuple[asyncio.Task, _Job]] = []
    for _ in range(_STEPS):
        await _step(world, rng, running)
        await _turns()
        world.check_measured()
        world.check_merged()
        world.check_capacity()
        oom_devices = {oom.rsplit(" ", 1)[1] for oom in machine.raw_ooms}
        assert oom_devices <= world.tainted, machine.raw_ooms
        assert not world.violations, world.violations

    # Every request ends; nothing may be left waiting.
    for _, job in running:
        job.done.set()
    for _ in range(50):
        if all(task.done() for task, _ in running):
            break
        world.clock.now += 50
        await scheduler.reap()
        await _turns(10)
    assert all(task.done() for task, _ in running), "a request never ended"
    for task, _ in running:
        assert task.exception() is None, task.exception()
    await world.engine.settle()

    # Then each model goes where it is preferred, if that could hold it.
    world.engine.chaos = False
    await scheduler.reap()
    machine.foreign = dict.fromkeys(machine.sizes, 0)
    for instance in scheduler.instances():
        scheduler.pin(instance.key, False)
    # Nor pinned again as they load: a pin outlives an engine that died.
    scheduler._repin.clear()
    for spec in world.specs:
        if not machine.per_pid:
            # Measured by device growth, which other programs leaving, or
            # an evicted engine's memory coming back, during a load made
            # smaller than true: start afresh.
            for instance in scheduler.instances():
                await scheduler.unload(instance.key)
        await world.engine.settle()
        first = spec.placements[0]
        needs = ledger.needs(first, first.need.min_mb)
        fits = all(
            d in machine.sizes and need <= world.room(d)
            for d, need in needs.items()
        )
        try:
            async with scheduler.use(spec) as instance:
                fell_back = instance.spec.placements != spec.placements
                # Another device of its kind is as good as the first.
                kind = hardware.kind(instance.placement.device)
                same = kind == hardware.kind(first.device)
                assert not fits or fell_back or same
        except sched.SchedulerError as error:
            assert not fits, (spec.key, error)
        await world.engine.settle()
    await scheduler.shutdown()
    assert not world.violations, world.violations


@pytest.mark.parametrize("warm_for", [60, 300])
@pytest.mark.parametrize("seed", range(300))
async def test_no_sequence_over_commits_or_stalls(
    seed: int, warm_for: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sched, "_ROOM_POLL", 0)
    # A request that waits for ever stalls the run: a failure too.
    await asyncio.wait_for(_run(seed, warm_for), 10)
