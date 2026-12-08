"""The memory ledger: what each instance holds, and what a device may hold.

Each instance holds a grant in the ledger: memory between the least its
variant runs in (`Need.min_mb`) and what it wants for full speed
(`Need.want_mb`), handed to its engine as a hard budget. A placement on a
GPU also holds on `cpu` the RAM its engine holds, plus what of its want
the grant leaves out (`needs()`).

A device's reading says what the ledger may hold there in all: its size,
minus what other programs use, minus a fixed reserve, and at most an
admin's cap. What other programs use is the device's use minus our
engines'. Where the driver attributes memory to processes, our engines'
share is exact, each counted at most at its grant (more than that is not
ours to plan with). Where it cannot, each engine is taken to hold what it
held after its load, a figure kept only if nothing else on the device
changed meanwhile; that gives two bounds: the least our engines hold (for
what is free now) and the most (for what could ever be free, and for the
reaper).
"""

import asyncio
from collections.abc import Sequence
import dataclasses
import enum
import math
from typing import Any, Protocol

from app import catalog
from app import hardware


@dataclasses.dataclass(frozen=True)
class Need:
    """Memory a variant needs on one device, in MiB.

    Attributes:
        want_mb: For full speed and quality.
        min_mb: The least it runs in there, slower; `want_mb` for an engine
            that cannot run in less.
        ram_mb: System RAM it also holds beside its grant: away from the
            CPU, at its want; on the CPU, what a request adds to the
            model's own need there (`sdcpp.for_loras`), 0 for a model alone.
        min_ram_mb: The RAM it was measured to hold there granted its
            least. Granted more, it is reserved on a straight line from
            this down to `ram_mb` at its want, as measured RAM falls more
            slowly than the grant rises; never less than this less what
            the grant adds, the most of its weights that can leave RAM.
            If None, `ram_mb` plus what the grant leaves out of its want,
            which waits in RAM.
        regrows: Whether an idle instance granted less than its want is
            worth a restart to grow: not where a restart throws away what
            earlier requests built, such as a conversation's KV cache.
    """

    want_mb: int
    min_mb: int
    ram_mb: int = 0
    min_ram_mb: int | None = None
    regrows: bool = True


@dataclasses.dataclass(frozen=True)
class Placement:
    """A device an instance may load on, with what it needs there.

    Attributes:
        device: Device id, e.g. `cuda:0` or `cpu`.
        need: Its memory need on that device.
    """

    device: str
    need: Need


@dataclasses.dataclass(frozen=True)
class LoadSpec:
    """What to load.

    Attributes:
        key: Instance id; requests with the same key share one instance.
        engine: Name of the engine that runs it.
        placements: Candidate devices, preferred first.
        keep_alive: Seconds the instance stays loaded when idle.
        config: Engine-specific settings (files, context size, ...).
        name: What people call it; its key if empty.
        plain: For a request that needs more than the model's own least
            (reference pictures), the spec without that: the request runs
            on no slower kind of device than it would (`plan`).
        merged: The LoRAs a request merges into the weights, by name and
            strength, in order. An engine keeps a merged copy for every
            set it is asked for until it stops, so such a request runs
            only on an instance that merged the same set, or none yet
            (`plan`).
    """

    key: str
    engine: str
    placements: tuple[Placement, ...]
    keep_alive: float
    config: Any = None
    name: str = ""
    plain: "LoadSpec | None" = None
    merged: tuple[tuple[str, float], ...] = ()


@dataclasses.dataclass(frozen=True)
class Note:
    """Something an instance gave up to run, or why it loads, for people.

    Attributes:
        code: Stable identifier: `shared` (less memory than it wants, next
            to other models or programs) or `cpu` (on the CPU, slowly);
            while it loads, `reloaded` (unloaded earlier for another model
            or other programs) or `restarted` (to run faster, or with the
            memory a request needs).
        message: A sentence saying what and why.
    """

    code: str
    message: str


class Handle(Protocol):
    """A running engine process."""

    base_url: str

    @property
    def pid(self) -> int:
        """Its process id, as the device's driver reports it."""
        ...

    @property
    def exited(self) -> bool:
        """Whether the process has ended."""
        ...


class State(enum.StrEnum):
    """Lifecycle of an instance."""

    LOADING = "loading"
    READY = "ready"
    STOPPING = "stopping"


@dataclasses.dataclass(eq=False)
class Instance:
    """A loaded (or loading) variant.

    Attributes:
        spec: What was loaded.
        placement: Where it was loaded.
        state: Lifecycle state.
        reserved_mb: Its grant: memory held in the ledger on its device,
            from its need's least to its want, and its engine's budget.
        measured_mb: Memory it held right after the load, if measurable.
        measured_exactly: Whether the driver attributed `measured_mb` to
            its process, rather than it being the device's growth.
        shared_seen_mb: The most shared memory its engine was seen to hold
            in RAM since it loaded (`scheduler.Scheduler._ram_kept`).
        notes: What it gave up to run.
        room_for: The instances its load unloaded, and was granted less
            to leave room for (`plan.Plan.room_for`), as they were then.
        pinned: Never unloaded automatically.
        busy: Requests in flight.
        keep_alive: Seconds it stays loaded when idle.
        last_used: Clock time of the last request's end.
        loaded_at: Clock time the load finished.
        handle: The engine's handle once spawned.
        error: Why its load failed, for the requests that waited for it.
        settled: Set once its load has ended, however it ended.
    """

    spec: LoadSpec
    placement: Placement
    state: State = State.LOADING
    reserved_mb: int = 0
    measured_mb: int | None = None
    measured_exactly: bool = False
    shared_seen_mb: int = 0
    notes: tuple[Note, ...] = ()
    room_for: tuple["Instance", ...] = ()
    pinned: bool = False
    busy: int = 0
    keep_alive: float = 0
    last_used: float = 0
    loaded_at: float | None = None
    handle: Handle | None = None
    error: Exception | None = None
    settled: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)

    @property
    def key(self) -> str:
        """The instance id."""
        return self.spec.key

    @property
    def short(self) -> bool:
        """Whether it was granted less than its want."""
        return self.reserved_mb < self.placement.need.want_mb


class Engine(Protocol):
    """Starts and stops one kind of inference server."""

    def need(
        self,
        variant: catalog.Variant,
        kind: str,
        context: int,
        learned_mb: int | None = None,
    ) -> Need:
        """Returns the memory `variant` needs on a device of `kind`.

        Args:
            variant: What to run.
            kind: The device's kind.
            context: Context size in tokens; 0 for models without one.
            learned_mb: What it held after an earlier load at its whole
                want, for an engine that `learns`.
        """
        ...

    def learns(self, instance: Instance) -> bool:
        """Whether what `instance` held after its load is its footprint.

        True only for an engine that allocates at load all it will hold.
        """
        ...

    async def spawn(self, spec: LoadSpec, device: str, grant_mb: int) -> Handle:
        """Starts serving `spec` on `device` within `grant_mb` of memory."""
        ...

    async def health(self, handle: Handle) -> bool:
        """Returns whether the server answers; raises if it died."""
        ...

    async def stop(self, handle: Handle, keep: bool) -> None:
        """Stops the server and frees its memory.

        Args:
            handle: What `spawn` returned.
            keep: Whether to keep what it saves for its next load (a
                conversation); False when a person unloads it by hand.
        """
        ...


def needs(placement: Placement, grant: int) -> dict[str, int]:
    """Returns the MiB a placement holds per device, granted `grant`.

    Away from the CPU, its engine also holds RAM, and keeps there whatever
    of its want the grant leaves out (`Need.min_ram_mb`). On the CPU,
    `Need.ram_mb` is held beside the grant: what a request adds to the
    model's own need there, which no budget its engine is told covers.
    """
    if placement.device == "cpu":
        return {"cpu": grant + placement.need.ram_mb}
    need = placement.need
    ram = need.ram_mb
    if grant < need.want_mb:
        if need.min_ram_mb is None:
            ram += need.want_mb - grant
        else:
            above = max(0, grant - need.min_mb)
            span = max(1, need.want_mb - need.min_mb)
            # Measured RSS is a step, not a line: near the least's while
            # the budget binds, then at once the want's once the budget
            # covers the sampling peak (klein 4B with four references:
            # 4.8 GB up to 7,000, 3.3 from 7,500). The line falls more
            # slowly than the step, so it is safe, and over-reserves by up
            # to about 2 GB mid-grant.
            line = need.min_ram_mb - (need.min_ram_mb - ram) * above / span
            ram = max(ram, math.ceil(line), need.min_ram_mb - above)
    if ram:
        return {placement.device: grant, "cpu": ram}
    return {placement.device: grant}


def held(instance: Instance, device: str) -> int:
    """Returns the MiB the ledger holds for an instance on a device."""
    return needs(instance.placement, instance.reserved_mb).get(device, 0)


def idle(instance: Instance) -> bool:
    """Whether an instance is loaded and serving no request."""
    return instance.state is State.READY and not instance.busy


@dataclasses.dataclass(frozen=True)
class Reading:
    """What Bloom may reserve on a device, in all, as read just now.

    Attributes:
        sure_mb: Capacity with our engines counted at the least they may
            hold: what fits now, for sure.
        settled_mb: Capacity with our engines counted at the most they may
            hold once the loads under way are done: what the reaper
            defends.
        reach_mb: Capacity once every unpinned instance has gone, pinned
            ones counted as `sure_mb` counts them: the most the ladder
            could ever see.
        others_mb: The least other programs use.
        frees_mb: For each idle instance, by key, how much more than
            `sure_mb` counts its going may free: what it may hold unknown
            to the ledger, or what it is known to hold above its grant.
        stray_mb: What engines Bloom could not stop hold; neither in the
            ledger nor other programs'.
        capped: Whether an admin's cap is what bounds `settled_mb`.
    """

    sure_mb: int
    settled_mb: int
    reach_mb: int
    others_mb: int
    frees_mb: dict[str, int]
    stray_mb: int = 0
    capped: bool = False


def reading(
    device: str,
    usage: hardware.Usage,
    holders: Sequence[Instance],
    *,
    leaving: Sequence[Instance] = (),
    strays: Sequence[Instance] = (),
    reserve_mb: int,
    cap_mb: int | None = None,
) -> Reading:
    """Works out what the ledger may hold on a device from its usage.

    Args:
        device: The device.
        usage: What it holds now, and per process where the driver says.
        holders: The ledger's instances holding memory on it.
        leaving: A restart's old instances, out of the ledger while they
            stop, holding memory on it.
        strays: Instances Bloom could not stop, holding memory on it.
        reserve_mb: Memory kept free there.
        cap_mb: An admin's cap on what Bloom may use there.

    Returns:
        The reading.
    """
    least = most = reach = 0
    frees = {}
    for instance in holders:
        if usage.held_mb is not None:
            counted = _attributed(instance, device, usage.held_mb)
        else:
            counted = _by_growth(instance, device)
        sure, settled, reached, freed = counted
        least += sure
        most += settled
        reach += reached
        if freed:
            frees[instance.key] = freed
    # A restart's old engine, out of the ledger while it stops.
    for instance in leaving:
        mb = (
            held(instance, device)
            if usage.held_mb is None
            else usage.held_mb.get(instance.handle.pid, 0)
        )
        most += mb
        reach += mb
    stray = (
        0
        if usage.held_mb is None
        else sum(usage.held_mb.get(s.handle.pid, 0) for s in strays)
    )

    def room(ours: int) -> int:
        others = max(0, usage.used_mb - ours)
        return usage.total_mb - others - reserve_mb

    def capacity(ours: int) -> int:
        limit = room(ours) if cap_mb is None else cap_mb
        return max(0, min(room(ours), limit))

    return Reading(
        sure_mb=capacity(least),
        settled_mb=capacity(most),
        reach_mb=capacity(reach),
        others_mb=max(0, usage.used_mb - most - stray),
        frees_mb=frees,
        stray_mb=stray,
        capped=cap_mb is not None and cap_mb < room(most),
    )


def _attributed(
    instance: Instance, device: str, held_by_pid: dict[int, int]
) -> tuple[int, int, int, int]:
    """Counts an instance the driver attributes memory to.

    Returns:
        What it adds to the least and the most our engines hold, to what
        they hold once unpinned ones go, and what its going frees beyond
        its grant.
    """
    grant = held(instance, device)
    actual = (
        0
        if instance.handle is None
        else held_by_pid.get(instance.handle.pid, 0)
    )
    mine = min(actual, grant)
    reach = mine if instance.pinned else actual
    frees = actual - grant if idle(instance) and actual > grant else 0
    return mine, mine, reach, frees


def _by_growth(instance: Instance, device: str) -> tuple[int, int, int, int]:
    """Counts an instance by what its device grew by during its load.

    Returns:
        As `_attributed`.
    """
    if instance.handle is not None and instance.handle.exited:
        return 0, 0, 0, 0
    grant = held(instance, device)
    measured = (
        instance.measured_mb if instance.placement.device == device else None
    )
    known = 0 if measured is None else min(measured, grant)
    # Idle, it holds what it held after its load; working or loading, as
    # much as its grant.
    quiet = measured is not None and idle(instance)
    # A pinned one stays counted as `sure_mb` counts it.
    reach = known if instance.pinned or quiet else grant
    frees = grant - known if idle(instance) and not quiet else 0
    return known, known if quiet else grant, reach, frees
