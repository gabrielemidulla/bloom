"""A simulated machine for the scheduler, with no GPU and no processes.

Devices have a size; other programs use a scriptable amount of each; engine
"processes" hold memory on them. An engine that would allocate past a
device's size dies of an out-of-memory, as a real one would, and the machine
records it as a raw OOM: what the scheduler exists to prevent.

Its driver either attributes GPU memory to processes (`per_pid`) or, as
where it cannot, reports only each GPU's total; RAM is always attributed.

Engines honour their grant as real ones do: one granted less than it wants
keeps the rest in RAM and works more slowly, and never holds more than its
grant on its device, but for a modelled overshoot. Idle, a process holds
part of its RAM reservation; working, all of it. As sd-server does, a
process keeps in RAM a merged copy for every LoRA set it was asked for
(`LoadSpec.merged`), until it ends.
"""

import asyncio
import dataclasses
import itertools
import math
import random

from app import hardware
from app import ledger


@dataclasses.dataclass(eq=False)
class Process:
    """One simulated engine process.

    Attributes:
        pid: Its id.
        key: The instance it serves.
        base_url: Where it would listen.
        device: Device it runs on.
        held: MiB it holds, per device; an ended process keeps holding
            them until the driver has returned them.
        exited: Whether it has ended.
        loading: Whether it is between its start and its first health.
        sets: The merged LoRA sets it was asked for, each held in RAM.
    """

    pid: int
    key: str
    base_url: str
    device: str
    held: dict[str, int] = dataclasses.field(default_factory=dict)
    exited: bool = False
    loading: bool = True
    sets: set[tuple[tuple[str, float], ...]] = dataclasses.field(
        default_factory=set
    )


class Machine:
    """Devices, other programs, and the engine processes on them.

    Args:
        sizes: Size of each device, in MiB.
        per_pid: Whether the GPU driver attributes memory to processes.
    """

    def __init__(self, sizes: dict[str, int], *, per_pid: bool) -> None:
        self.sizes = sizes
        self.per_pid = per_pid
        self.foreign = dict.fromkeys(sizes, 0)
        self.processes: list[Process] = []
        self.raw_ooms: list[str] = []

    def held(self, device: str) -> int:
        """Returns the MiB every engine process holds on a device."""
        return sum(process.held.get(device, 0) for process in self.processes)

    def lingering(self, device: str) -> int:
        """Returns the MiB ended processes hold until the driver frees it."""
        return sum(
            process.held.get(device, 0)
            for process in self.processes
            if process.exited
        )

    def loading(self, device: str) -> bool:
        """Whether an engine is loading on a device."""
        return any(
            process.loading and not process.exited and process.device == device
            for process in self.processes
        )

    def usage(self, device: str, pids: object = ()) -> hardware.Usage | None:
        """Reads a device as `hardware.usage` would."""
        if device not in self.sizes:
            return None
        listed = {
            process.pid: process.held[device]
            for process in self.processes
            if not process.exited and process.held.get(device)
        }
        if device == "cpu":
            held = {pid: listed.get(pid, 0) for pid in pids}
        elif self.per_pid:
            held = {pid: listed[pid] for pid in pids if pid in listed}
            held = held if held or not pids else None
        else:
            held = None
        return hardware.Usage(
            total_mb=self.sizes[device],
            used_mb=self.foreign[device] + self.held(device),
            held_mb=held,
        )

    def hold(self, process: Process, device: str, mb: int) -> bool:
        """Sets what a process holds on a device; False if it died of OOM."""
        grow = mb - process.held.get(device, 0)
        if self.foreign[device] + self.held(device) + grow > self.sizes[device]:
            self.raw_ooms.append(f"pid {process.pid} on {device}")
            # A crash: the driver frees its memory at once.
            process.exited = True
            process.held.clear()
            return False
        process.held[device] = mb
        return True


class Engine:
    """Engines whose processes hold part of their grant when idle.

    An idle process holds `resident` (a share of what it wants, per key, at
    most its grant) on its device and, on a GPU, its `ram_mb` and what its
    grant falls short of its want in RAM; working, it holds the grant it
    was started with and `over` more (per key; a too-small estimate). Every
    merged LoRA set it was asked for adds `copy_mb` (per key) of RAM it
    never gives back.
    Like sd-server, a process started for a set runs in its grant less
    `past_mb` (per key, the set's GPU extra), and a process on a GPU that
    merged a set, or works one, holds `past_mb` beyond that working any
    request.

    With an `rng`, starting, answering and stopping each take a few event
    loop turns, and a stop now and then takes many; a start sometimes
    fails, a stop sometimes fails, and then the process sometimes keeps
    running; the driver returns a stopped process's memory a few turns
    after the stop. Without, everything is immediate unless a test says
    otherwise.

    Args:
        machine: Where processes run.
        resident: Share of its want a process holds idle, per key.
        over: MiB a working process holds beyond its estimate, per key.
        rng: Source of delays and failures.

    Attributes:
        gates: Per key, an event a load's health check waits for.
        idle_mb: Per key, MiB held idle instead of the resident share.
        stop_fails: Keys whose stop raises (the process still ends).
        stuck: Keys whose stop raises and whose process keeps running.
        chaos: Whether, with an `rng`, starts and stops fail at random.
        free_late: Whether a stopped process's memory comes back only when
            the test calls `free`.
        on_spawn: Called with each device and grant as a spawn starts.
        copy_mb: Per key, the RAM a merged copy of its weights holds.
        past_mb: Per key, what working a merged set holds on a GPU beyond
            the budget the engine was started with.
    """

    def __init__(
        self,
        machine: Machine,
        resident: dict[str, float],
        over: dict[str, int] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._machine = machine
        self._resident = resident
        self._over = over or {}
        self._rng = rng
        self._pids = itertools.count(100)
        self._grants: dict[int, tuple[ledger.Placement, int]] = {}
        self._tasks: set[asyncio.Task] = set()
        self.gates: dict[str, asyncio.Event] = {}
        self.idle_mb: dict[str, int] = {}
        self.stop_fails: set[str] = set()
        self.stuck: set[str] = set()
        self.chaos = rng is not None
        self.free_late = False
        self.on_spawn = lambda device, grant: None
        self.copy_mb: dict[str, int] = {}
        self.past_mb: dict[str, int] = {}

    def need(self, variant: object, kind: str, context: int) -> None:
        """Unused: the tests' specs carry their needs."""
        raise NotImplementedError

    async def spawn(
        self, spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> Process:
        """Starts a process; it allocates while it loads."""
        self.on_spawn(device, grant_mb)
        placement = next(p for p in spec.placements if p.device == device)
        need = placement.need
        assert need.min_mb <= grant_mb <= need.want_mb, (spec.key, grant_mb)
        if self.chaos and self._rng.random() < 0.03:
            raise RuntimeError("the engine failed to start")
        process = Process(
            next(self._pids), spec.key, f"http://{spec.key}", device
        )
        if spec.merged:
            process.sets.add(spec.merged)
        self._machine.processes.append(process)
        # What the model alone holds, in the budget it runs in: its sets'
        # copies, and what working one holds on a GPU, come on top.
        alone = (spec.plain or spec).placements
        self._grants[process.pid] = (
            next(p for p in alone if p.device == device),
            grant_mb - self._past(process, spec),
        )
        await self._turns()
        return process

    async def health(self, handle: Process) -> bool:
        """Loads on the first call; raises if the process died."""
        await self._turns()
        if handle.loading and not handle.exited:
            self._hold_idle(handle)
        gate = self.gates.get(handle.key)
        if gate is not None:
            await gate.wait()
        if handle.exited:
            raise RuntimeError("the engine exited")
        handle.loading = False
        return True

    async def stop(self, handle: Process, keep: bool) -> None:
        """Ends the process; its memory comes back now or a little later."""
        del keep  # Unused.
        await self._turns()
        if self.chaos and self._rng.random() < 0.1:
            for _ in range(self._rng.randint(20, 60)):
                await asyncio.sleep(0)
        if handle.key in self.stuck or (
            self.chaos and self._rng.random() < 0.025
        ):
            raise RuntimeError("stop failed; the engine still runs")
        handle.exited = True
        if self._rng is not None:
            task = asyncio.create_task(self._free_later(handle))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif not self.free_late:
            handle.held.clear()
        if handle.key in self.stop_fails or (
            self.chaos and self._rng.random() < 0.025
        ):
            raise RuntimeError("stop failed")

    def free(self) -> None:
        """The driver returns the memory of every ended process."""
        for process in self._machine.processes:
            if process.exited:
                process.held.clear()

    async def settle(self) -> None:
        """Waits until every stopped process's memory is back."""
        await asyncio.gather(*self._tasks)

    def work(
        self, instance: ledger.Instance, spec: ledger.LoadSpec | None = None
    ) -> int:
        """A request (`spec`) starts: the process grows to its whole grant.

        Returns:
            How many units of work the request takes: more, the less of
            what it wants it was granted.
        """
        process = instance.handle
        if spec is not None and spec.merged and not process.exited:
            process.sets.add(spec.merged)
        over = self._over.get(process.key, 0)
        if process.device == "cpu":
            on_device = instance.reserved_mb + over + self._copies(process)
        else:
            # What it was started to run in, not what the ledger says now.
            _, budget = self._grants[process.pid]
            on_device = budget + self._past(process, spec) + over
        if not process.exited and self._machine.hold(
            process, process.device, on_device
        ):
            ram = self._ram(process)
            if ram:
                self._machine.hold(process, "cpu", ram)
        return math.ceil(
            instance.placement.need.want_mb / max(1, instance.reserved_mb)
        )

    def rest(self, instance: ledger.Instance) -> None:
        """The request ended: the process goes back to its idle memory."""
        process = instance.handle
        if not process.exited:
            self._hold_idle(process)

    def _hold_idle(self, process: Process) -> None:
        """Holds what a process holds idle: its sets' copies all the same."""
        placement, grant = self._grants[process.pid]
        idle = self._idle(process.key, placement.need, grant)
        copies = self._copies(process)
        if process.device == "cpu":
            self._machine.hold(process, "cpu", idle + copies)
            return
        alone = self._ram(process) - copies
        ram = int(alone * self._resident[process.key]) + copies
        if self._machine.hold(process, process.device, idle) and ram:
            self._machine.hold(process, "cpu", ram)

    def _ram(self, process: Process) -> int:
        """Returns the RAM a GPU process holds working.

        The model's own reservation, and a copy for every merged set.
        """
        placement, grant = self._grants[process.pid]
        if process.device == "cpu":
            return 0
        alone = ledger.needs(placement, grant).get("cpu", 0)
        return alone + self._copies(process)

    def _past(self, process: Process, spec: ledger.LoadSpec | None) -> int:
        """Returns what working `spec` holds on the GPU beyond the budget."""
        # As measured, a request without LoRAs on an engine that merged a
        # set peaks as the set did.
        merged = process.sets or (spec is not None and spec.merged)
        if process.device == "cpu" or not merged:
            return 0
        return self.past_mb.get(process.key, 0)

    def _copies(self, process: Process) -> int:
        """Returns the RAM the merged copies a process keeps hold."""
        return self.copy_mb.get(process.key, 0) * len(process.sets)

    def _idle(self, key: str, need: ledger.Need, grant: int) -> int:
        if key in self.idle_mb:
            return self.idle_mb[key]
        return min(grant, int(need.want_mb * self._resident[key]))

    async def _turns(self) -> None:
        for _ in range(self._rng.randint(0, 3) if self._rng else 0):
            await asyncio.sleep(0)

    async def _free_later(self, process: Process) -> None:
        for _ in range(self._rng.randint(1, 3)):
            await asyncio.sleep(0)
        process.held.clear()
