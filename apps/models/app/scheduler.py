"""Decides which model instances are loaded, where, and with how much memory.

The scheduler keeps a memory ledger per device and loads instances on demand:

- An instance is one loaded variant; every role bound to that variant shares
  it. Loads are single-flight: concurrent requests wait for the same load.
- Each instance holds a grant in the ledger: memory between the least its
  variant runs in (`Need.min_mb`) and what it wants for full speed
  (`Need.want_mb`), handed to its engine as a hard budget. Capacity is read
  before every decision: the device's size, minus what other programs use
  now, minus a fixed reserve, and at most an admin's cap. A placement on a
  GPU also reserves on `cpu` the RAM its engine holds, plus its share
  (`Need.spill`) of what of its want the grant leaves out.
- `plan()` decides, without side effects, by walking a ladder on every
  placement of the fastest kind of device: reuse the loaded instance;
  grant its want out of free memory; evict idle instances that are cold
  (unused for `warm_for`), least recently used first; grant less than its
  want, if at least its least, next to warm, busy and pinned instances;
  evict warm idle ones. It takes the highest rung any device of that kind
  offers, the first device on a tie: a free second GPU before shrinking
  on the first. Where none fits, it waits for busy or loading instances
  rather than use a slower kind (the CPU), unless no device of the faster
  kind can ever hold even its least next to pinned instances and other
  programs: a model on the CPU runs many times slower than a short wait
  for the GPU. Past the last kind it refuses, saying why.
- What was given up is said in notes: less memory than it wants and what
  it shares the device with, as things are when asked; or the CPU, and
  why, as things were when it loaded.
- An idle instance granted less than its want is restarted at its next
  request once it could get 15 % more without evicting a warm instance;
  one put on a slower kind of device for want of memory, once a faster one
  could hold it again. A restart is planned and run with the instance's
  own spec; if the larger grant fails to start, it starts again in the
  grant it had.
- Waiting requests form a bounded FIFO queue; past its length or its timeout
  the caller gets `QueueFullError`.
- Just before an engine starts, its devices are read again, and it starts
  only once the ledger fits them: an evicted engine's memory, or another
  program's, may take a moment to come back. Spawns on one device run one
  at a time; that re-read and the spawn happen with nothing in between.
  A device that cannot be read has no room. If the memory does not come
  back within `_ROOM_TIMEOUT`, the reservation is dropped and the request
  planned again, in its turn, with what is there: smaller, elsewhere, or
  refused with the reason.
- Idle instances unload after their keep-alive; pinned ones stay. The
  reaper also drops instances whose process exited, and unloads idle ones
  when other programs have grown into memory the ledger holds; never on a
  device where a load or a stop is under way, since until it ends the
  ledger holds both the old and the new by design. An engine that does
  not stop when asked is asked again at every reaper tick; meanwhile its
  memory is named as such, not as other programs'.
- Events per key: `loading`, then `loaded` or `failed`; `unloaded` when it
  goes. A restart is `loading` then `loaded` (or `failed`) for a key that
  was loaded, with no `unloaded` for the instance it replaces; a load
  whose memory never came back is `unloaded` before it is planned again.

What other programs use is the device's use minus our engines'. Where the
driver attributes memory to processes, our engines' share is exact, each
counted at most at its grant (more than that is not ours to plan with).
Where it cannot, each engine is taken to hold what it held after its load, a
figure kept only if nothing else on the device changed meanwhile; that gives
two bounds: the least our engines hold (for what is free now) and the most
(for what could ever be free, and for the reaper).

The scheduler starts no tasks and owns no processes: engines spawn them, and
the caller drives `reap()` periodically. That keeps it testable with fake
engines and a fake clock.
"""

import asyncio
import collections
from collections.abc import (
    AsyncIterator,
    Callable,
    Collection,
    Mapping,
    Sequence,
)
import contextlib
import dataclasses
import enum
import itertools
import logging
import math
import time
from typing import Any, Protocol

from app import catalog
from app import hardware

_LOG = logging.getLogger(__name__)
_HEALTH_INTERVAL = 0.25
# How often and how long a load re-reads its devices before it starts;
# past that, it is planned again with what is there.
_ROOM_POLL = 0.25
_ROOM_TIMEOUT = 30
# How long the last good reading of a device stands in for one that fails:
# a driver that errs once must not send a GPU model to the CPU.
_STALE = 10
# Less than this used by other programs is a desktop's own use of a GPU:
# not worth naming as the reason a model does not fit.
_NOTABLE_MB = 512
# A restart costs a load; an instance granted less than it wants is
# restarted only for at least this much more. That margin also keeps
# capacity that wavers around a grant from restarting it back and forth.
_REGROW = 1.15
# Seconds a caller turned away for a full queue should wait.
_RETRY_AFTER = 5
_HELD_BY = {
    "others": "other programs use {}",
    "stray": "a model Bloom could not stop holds {}",
    "pinned": "pinned models hold {}",
}


@dataclasses.dataclass(frozen=True)
class Need:
    """Memory a variant needs on one device, in MiB.

    Attributes:
        want_mb: For full speed and quality.
        min_mb: The least it runs in there, slower; `want_mb` for an engine
            that cannot run in less.
        ram_mb: System RAM it also holds when the device is not `cpu`, at
            its want.
        short_ram_mb: Granted less than its want, the RAM it holds besides
            its share of what the grant leaves out; `ram_mb` if None. It is
            reserved the larger of the two.
        spill: The share of what the grant leaves out of its want that its
            engine then holds in RAM of its own: 1 for weights it copies
            there, 0 for weights it maps from their file.
    """

    want_mb: int
    min_mb: int
    ram_mb: int = 0
    short_ram_mb: int | None = None
    spill: float = 1.0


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
    """

    key: str
    engine: str
    placements: tuple[Placement, ...]
    keep_alive: float
    config: Any = None


@dataclasses.dataclass(frozen=True)
class Note:
    """Something an instance gave up to run, said for people.

    Attributes:
        code: Stable identifier: `shared` (less memory than it wants, next
            to other models or programs) or `cpu` (on the CPU, slowly).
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
        notes: What it gave up to run.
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
    notes: tuple[Note, ...] = ()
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

    async def stop(self, handle: Handle) -> None:
        """Stops the server and frees its memory."""
        ...


class SchedulerError(Exception):
    """Base of the errors a caller turns into problem documents."""


class QueueFullError(SchedulerError):
    """Too many requests are waiting for memory; retry later.

    Attributes:
        retry_after: Seconds the caller should wait before retrying.
    """

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class InsufficientMemoryError(SchedulerError):
    """No device can hold the instance.

    Attributes:
        causes: What stands in the way, besides the devices' size (see
            `Plan.causes`).
    """

    def __init__(
        self, message: str, causes: frozenset[str] = frozenset()
    ) -> None:
        super().__init__(message)
        self.causes = causes


class LoadFailedError(SchedulerError):
    """The engine failed to start or never became healthy."""


class BusyError(SchedulerError):
    """The instance is serving requests or still loading."""


class NotLoadedError(SchedulerError):
    """No instance has this id."""


ReadUsage = Callable[[str, Collection[int]], hardware.Usage | None]
OnEvent = Callable[[str, Instance], None]


@dataclasses.dataclass(frozen=True)
class Reading:
    """What Bloom may reserve on a device, in all, as read just now.

    Attributes:
        now: Capacity with our engines counted at the least they may hold:
            what fits now, for sure.
        ever: Capacity with our engines counted at the most they may hold
            once the loads under way are done: what the reaper defends.
        reach: Capacity once every unpinned instance has gone, pinned ones
            counted as `now` counts them: the most the ladder could ever
            see.
        others_mb: The least other programs use.
        unsure_mb: For each idle instance, by key, how much more than `now`
            counts its going may free: what it may hold unknown to the
            ledger, or what it is known to hold above its grant.
        stray_mb: What engines Bloom could not stop hold; neither in the
            ledger nor other programs'.
        capped: Whether an admin's cap is what bounds `ever`.
    """

    now: int
    ever: int
    reach: int
    others_mb: int
    unsure_mb: dict[str, int]
    stray_mb: int = 0
    capped: bool = False


class Step(enum.StrEnum):
    """The rungs of the ladder `plan()` walks, top first."""

    REUSE = "reuse"
    RESTART = "restart"
    FREE = "free"
    EVICT = "evict"
    SHRINK = "shrink"
    EVICT_WARM = "evict_warm"
    WAIT = "wait"
    SLOWER = "slower"
    REFUSE = "refuse"


# The rungs that load, highest first: a request takes the highest any
# device of the fastest kind that can hold it offers.
_RUNGS = (Step.FREE, Step.EVICT, Step.SHRINK, Step.EVICT_WARM)


@dataclasses.dataclass(frozen=True)
class Plan:
    """What to do for one request, decided without side effects.

    Attributes:
        step: The rung taken. `RESTART` loads the instance anew, with the
            old one among the victims; `WAIT` waits for busy or loading
            instances; `SLOWER` is a rung on a slower kind of device.
        placement: Where it runs, for a load or `REUSE`.
        grant_mb: Device memory granted.
        victims: Idle instances to stop first.
        notes: What the instance gives up to run, besides memory on its
            device (`Scheduler.notes` says that as things stand).
        reason: Why, for people (`RESTART`, `REFUSE`).
        causes: `REFUSE` only, what stands in the way besides the devices'
            size: `pinned` instances, `others` (other programs), a `stray`
            (an engine Bloom could not stop), an `unreadable` device.
        fallback_mb: A restart in place: the grant the instance ran in, to
            start again in if the larger one fails.
    """

    step: Step
    placement: Placement | None = None
    grant_mb: int = 0
    victims: tuple[Instance, ...] = ()
    notes: tuple[Note, ...] = ()
    reason: str = ""
    causes: frozenset[str] = frozenset()
    fallback_mb: int = 0


def plan(
    spec: LoadSpec,
    instances: Sequence[Instance],
    readings: Mapping[str, Reading | None],
    now: float,
    *,
    warm_for: float,
) -> Plan:
    """Decides how to serve a request for `spec`; changes no state.

    Args:
        spec: What the request needs.
        instances: Every instance in the ledger. One with `spec.key`, if
            any, is ready: the caller waits out any other state first.
        readings: Each device's reading, None where it cannot be read. Only
            the devices the decision needs are looked up, so a mapping that
            reads a device on first lookup (as the scheduler's does, from
            the driver and `/proc`) reads no more than that.
        now: Clock time.
        warm_for: Seconds an idle instance counts as in use after its last
            request: next to it, others are granted less instead.

    Returns:
        The plan.
    """
    existing = next((i for i in instances if i.key == spec.key), None)
    if existing is not None:
        return _keep_or_restart(existing, instances, readings, now, warm_for)
    reasons = []
    causes = set()
    wait = False
    for group in _by_kind(spec.placements):
        found = []
        for placement in group:
            devices = _needs(placement, placement.need.min_mb)
            unknown = [d for d in devices if readings[d] is None]
            if unknown:
                reasons.append(
                    f"Bloom cannot read {unknown[0]} (the driver did not "
                    "answer)"
                )
                causes.add("unreadable")
                continue
            rung = _ladder(placement, instances, readings, now, warm_for)
            if rung is not None:
                found.append(rung)
                continue
            shortfalls = _short(placement, instances, readings)
            if shortfalls:
                reasons.append(_refusal(shortfalls))
                causes.update(c for s in shortfalls for c in s.held_mb)
            else:
                wait = True
        if found:
            best = min(found, key=_rung)
            if group[0] is spec.placements[0]:
                return best
            notes = best.notes
            if best.placement.device == "cpu":
                why = "; ".join(reasons)
                note = Note("cpu", f"Runs on the CPU, slowly: {why}.")
                notes = (*notes, note)
            return dataclasses.replace(best, step=Step.SLOWER, notes=notes)
        if wait:
            # Busy or loading instances will make room on this faster kind.
            return Plan(Step.WAIT)
    return Plan(
        Step.REFUSE, reason="; ".join(reasons), causes=frozenset(causes)
    )


def _by_kind(placements: Sequence[Placement]) -> list[list[Placement]]:
    """Groups placements by their device's kind, keeping their order."""
    return [
        list(group)
        for _, group in itertools.groupby(
            placements, key=lambda p: hardware.kind(p.device)
        )
    ]


def _rung(found: Plan) -> int:
    """Ranks a rung: the higher up the ladder, the smaller."""
    return _RUNGS.index(found.step)


def _keep_or_restart(
    existing: Instance,
    instances: Sequence[Instance],
    readings: Mapping[str, Reading | None],
    now: float,
    warm_for: float,
) -> Plan:
    """Reuses a ready instance, unless it should restart elsewhere or larger.

    Only an idle, unpinned one is restarted, with its own spec, and only
    when that needs no wait: on a faster kind of device that can hold it,
    as a new load would be (another device of its own kind is no faster),
    or where it is when that grants it at least `_REGROW` times as much
    without evicting a warm instance.
    """
    keep = Plan(Step.REUSE, existing.placement, existing.reserved_mb)
    if existing.busy or existing.pinned:
        return keep
    placements = existing.spec.placements
    earlier = placements[: placements.index(existing.placement)]
    kind = hardware.kind(existing.placement.device)
    for group in _by_kind(earlier):
        if hardware.kind(group[0].device) == kind:
            continue
        found = [
            rung
            for placement in group
            if all(
                readings[d] is not None
                for d in _needs(placement, placement.need.min_mb)
            )
            and (
                rung := _ladder(
                    placement, instances, readings, now, warm_for, gone=existing
                )
            )
            is not None
        ]
        if found:
            best = min(found, key=_rung)
            return _restart(
                best, existing, f"{best.placement.device} can hold it"
            )
    if not existing.short:
        return keep
    found = _ladder(
        existing.placement,
        instances,
        readings,
        now,
        warm_for,
        gone=existing,
    )
    if (
        found is None
        or found.step is Step.EVICT_WARM
        or found.grant_mb < _REGROW * existing.reserved_mb
    ):
        return keep
    restart = _restart(
        found,
        existing,
        f"it can have {_gb(found.grant_mb)} instead of "
        f"{_gb(existing.reserved_mb)}",
    )
    return dataclasses.replace(restart, fallback_mb=existing.reserved_mb)


def _restart(found: Plan, existing: Instance, reason: str) -> Plan:
    """Returns `found` as a restart that stops `existing` first."""
    return dataclasses.replace(
        found,
        step=Step.RESTART,
        victims=(existing, *found.victims),
        reason=reason,
    )


def _ladder(
    placement: Placement,
    instances: Sequence[Instance],
    readings: Mapping[str, Reading | None],
    now: float,
    warm_for: float,
    *,
    gone: Instance | None = None,
) -> Plan | None:
    """Walks free, evict cold, shrink and evict warm on one placement.

    Args:
        placement: Where.
        instances: Every instance in the ledger.
        readings: Device readings; those `placement` needs are readable.
        now: Clock time.
        warm_for: Seconds an idle instance stays warm.
        gone: An instance counted as stopped: what a restart of `gone`
            could have now.

    Returns:
        The first rung that fits, or None if it must wait or never fits.
    """
    need, device = placement.need, placement.device
    devices = _needs(placement, need.min_mb)

    def free(victims: Sequence[Instance]) -> dict[str, int]:
        """Returns the MiB free per device once `victims` (and `gone`) go."""
        going = [*victims] if gone is None else [gone, *victims]
        out = {}
        for d in devices:
            reading = readings[d]
            freed = sum(reading.unsure_mb.get(i.key, 0) for i in going)
            held = sum(_held(i, d) for i in instances if i not in going)
            out[d] = min(reading.now + freed, reading.reach) - held
        return out

    idle = sorted(
        (i for i in instances if _idle(i) and not i.pinned and i is not gone),
        key=lambda i: i.last_used,
    )
    cold = [i for i in idle if now - i.last_used >= warm_for]
    victims = _victims(_needs(placement, need.want_mb), free, cold)
    if victims is not None:
        step = Step.EVICT if victims else Step.FREE
        return Plan(step, placement, need.want_mb, tuple(victims))
    # Short of its want. One that runs in less first has every cold
    # instance on its device go, since each MiB they free is speed; then
    # idle ones go, least recently used (so cold) first, until some grant
    # fits: on the device, and in RAM with what the device leaves out.
    victims = []
    if need.min_mb < need.want_mb and free([])[device] < need.want_mb:
        victims = [i for i in cold if _held(i, device)]
    left = [i for i in idle if i not in victims]
    while True:
        room = free(victims)
        grant = max(need.min_mb, min(need.want_mb, room[device]))
        short = [
            d for d, mb in _needs(placement, grant).items() if mb > room[d]
        ]
        if short and grant < need.want_mb:
            # More on the device also leaves less to keep in RAM.
            short.append(device)
        if not short:
            warm = any(now - i.last_used < warm_for for i in victims)
            step = Step.EVICT_WARM if warm else Step.SHRINK
            return Plan(step, placement, grant, tuple(victims))
        victim = next(
            (i for i in left if any(_held(i, d) for d in short)), None
        )
        if victim is None:
            return None
        left.remove(victim)
        victims.append(victim)


@dataclasses.dataclass(frozen=True)
class _Shortfall:
    """A device that can never hold what a placement needs there.

    Attributes:
        device: The device.
        need_mb: What the placement needs there at the largest grant the
            device allows, which leaves the least in RAM.
        least: Whether `need_mb` is less than its want: the least it runs
            in.
        room_mb: What the device has for it for good.
        held_mb: What stands in the way, by cause (`Plan.causes`), where
            the device would hold it without them; else empty.
    """

    device: str
    need_mb: int
    least: bool
    room_mb: int
    held_mb: dict[str, int]


def _short(
    placement: Placement,
    instances: Sequence[Instance],
    readings: Mapping[str, Reading | None],
) -> list[_Shortfall]:
    """Finds the devices that can never hold a placement, if any.

    Each can if some grant from its least to its want fits, next to pinned
    instances, other programs and engines Bloom could not stop, once every
    other instance has gone (`Reading.reach`).

    Returns:
        One shortfall per device too small; none if the placement only has
        to wait.
    """
    need = placement.need
    pinned = {
        device: sum(_held(i, device) for i in instances if i.pinned)
        for device in _needs(placement, need.min_mb)
    }
    rooms = {d: readings[d].reach - mb for d, mb in pinned.items()}
    grant = max(need.min_mb, min(need.want_mb, rooms[placement.device]))
    shortfalls = []
    for device, mb in _needs(placement, grant).items():
        room = rooms[device]
        if mb <= room:
            continue
        reading = readings[device]
        held = {
            "others": reading.others_mb,
            "stray": reading.stray_mb,
            "pinned": pinned[device],
        }
        # Any pinned amount is worth naming: unpinning frees it.
        held = {
            cause: held_mb
            for cause, held_mb in held.items()
            if held_mb >= _NOTABLE_MB or (cause == "pinned" and held_mb)
        }
        shortfalls.append(
            _Shortfall(
                device=device,
                need_mb=mb,
                least=device == placement.device and mb < need.want_mb,
                room_mb=room,
                held_mb=held if mb <= room + sum(held.values()) else {},
            )
        )
    return shortfalls


def _refusal(shortfalls: Sequence[_Shortfall]) -> str:
    """Says why devices can never hold a placement, one clause each."""
    clauses = []
    for shortfall in shortfalls:
        amount = ("at least " if shortfall.least else "") + _gb(
            shortfall.need_mb
        )
        where = (
            "of RAM" if shortfall.device == "cpu" else f"on {shortfall.device}"
        )
        if shortfall.held_mb:
            by = " and ".join(
                _HELD_BY[cause].format(_gb(mb))
                for cause, mb in shortfall.held_mb.items()
            )
            clauses.append(
                f"it needs {amount} {where}, where {by}, leaving "
                f"{_gb(shortfall.room_mb)}"
            )
        else:
            clauses.append(
                f"it needs {amount} {where}, which has "
                f"{_gb(shortfall.room_mb)} for models"
            )
    return "; ".join(clauses)


def _victims(
    needs: dict[str, int],
    free: Callable[[Sequence[Instance]], dict[str, int]],
    candidates: Sequence[Instance],
) -> list[Instance] | None:
    """Picks instances to evict, in order, until `needs` fit.

    Args:
        needs: MiB to find free, per device.
        free: Returns the MiB free per device once the given instances
            have gone; at least the devices of `needs`.
        candidates: Instances that may go, in the order they would.

    Returns:
        The instances to evict (possibly none), or None if evicting every
        candidate does not make room.
    """
    victims = []
    room = free(victims)
    if all(needs[d] <= room[d] for d in needs):
        return victims
    for instance in candidates:
        if not any(needs[d] > room[d] and _held(instance, d) for d in needs):
            continue
        victims.append(instance)
        room = free(victims)
        if all(needs[d] <= room[d] for d in needs):
            return victims
    return None


def _no_event(kind: str, instance: Instance) -> None:
    del kind, instance  # Unused.


class _Readings(dict):
    """Device readings, each read on first use."""

    def __init__(self, read: Callable[[str], Reading | None]) -> None:
        super().__init__()
        self._read = read

    def __missing__(self, device: str) -> Reading | None:
        self[device] = reading = self._read(device)
        return reading


class Scheduler:
    """Places, loads, shares and unloads instances.

    Args:
        engines: Engines by name.
        read_usage: Reads what a device holds now, and what each of the
            given processes holds there; None if it cannot be read.
        reserve_mb: Memory kept free per device id; the devices to use.
        cap_mb: Admin caps on what Bloom may use, per device id.
        warm_for: Seconds an idle instance counts as in use after its last
            request: others are granted less next to it rather than evict
            it.
        clock: Monotonic clock in seconds; injectable for tests.
        on_event: Called with `loading` (memory reserved), `loaded`,
            `unloaded` or `failed`.
        queue_max: Requests that may wait for memory at once.
        queue_timeout: Seconds a request may wait for memory.
        load_timeout: Seconds an engine may take to become healthy.
    """

    def __init__(
        self,
        engines: dict[str, Engine],
        read_usage: ReadUsage,
        *,
        reserve_mb: dict[str, int],
        cap_mb: dict[str, int] | None = None,
        warm_for: float = 60,
        clock: Callable[[], float] = time.monotonic,
        on_event: OnEvent = _no_event,
        queue_max: int = 8,
        queue_timeout: float = 300,
        load_timeout: float = 300,
    ) -> None:
        self._engines = engines
        self._read_usage = read_usage
        self._reserve_mb = dict(reserve_mb)
        self._cap_mb = dict(cap_mb or {})
        self._warm_for = warm_for
        self._clock = clock
        self._on_event = on_event
        self._queue_max = queue_max
        self._queue_timeout = queue_timeout
        self._load_timeout = load_timeout
        self._instances: dict[str, Instance] = {}
        self._queue: collections.deque[object] = collections.deque()
        self._changed = asyncio.Condition()
        # Spawns on a device run one at a time, so its growth during a load
        # is that load's when nothing else there started, ended or stopped
        # (which bumps its count here) meanwhile.
        self._spawning: collections.defaultdict[str, asyncio.Lock] = (
            collections.defaultdict(asyncio.Lock)
        )
        self._activity: collections.Counter[str] = collections.Counter()
        # Stops under way per device, a restart's old instance included,
        # which has left the ledger already.
        self._stopping: collections.Counter[str] = collections.Counter()
        self._strays: list[Instance] = []
        self._leaving: list[Instance] = []
        self._last_usage: dict[str, tuple[float, hardware.Usage]] = {}

    def instances(self) -> list[Instance]:
        """Returns the instances, loaded or loading, oldest first."""
        return list(self._instances.values())

    def get(self, key: str) -> Instance | None:
        """Returns the instance with this id, if any."""
        return self._instances.get(key)

    def used_mb(self, device: str) -> int:
        """Returns the MiB reserved on a device."""
        return sum(
            _held(instance, device) for instance in self._instances.values()
        )

    def capacity_mb(self, device: str) -> int | None:
        """Returns what Bloom may surely reserve on a device now, in all.

        That is its size, minus what other programs use, minus the reserve,
        and at most the admin's cap.

        Returns:
            MiB, or None if the device is not used or cannot be read.
        """
        reading = self._read(device)
        return None if reading is None else reading.now

    def notes(self, instance: Instance) -> tuple[Note, ...]:
        """Returns what an instance gives up to run, as things are now.

        Its notes from the load, and, if it was granted less than it
        wants, what it shares its device with now: other models, other
        programs, an admin's cap; or, if nothing is there any more, that
        it was all the device had when it loaded.
        """
        need, device = instance.placement.need, instance.placement.device
        if not instance.short:
            return instance.notes
        sharing = [
            other.key
            for other in self._instances.values()
            if other is not instance
            and other.state is not State.STOPPING
            and _held(other, device)
        ]
        reading = self._read(device)
        if reading is not None and reading.others_mb >= _NOTABLE_MB:
            sharing.append("other programs")
        if reading is not None and reading.stray_mb >= _NOTABLE_MB:
            sharing.append("a model Bloom could not stop")
        why = [f"next to {' and '.join(sharing)}"] if sharing else []
        if reading is not None and reading.capped:
            cap = _gb(self._cap_mb[device])
            why.append(f"within the {cap} an admin allows models there")
        if not why:
            why.append(f"which was all {device} had for it when it loaded")
        note = Note(
            "shared",
            f"Runs in {_gb(instance.reserved_mb)} of the {_gb(need.want_mb)} "
            f"it wants on {device}, {', '.join(why)}, so it is slower.",
        )
        return (*instance.notes, note)

    def _read(self, device: str) -> Reading | None:
        """Reads a device and works out the capacity bounds."""
        if device not in self._reserve_mb:
            return None
        holders = [
            instance
            for instance in self._instances.values()
            if _held(instance, device)
        ]
        strays = [stray for stray in self._strays if _held(stray, device)]
        leaving = [i for i in self._leaving if _held(i, device)]
        usage = self._usage(
            device,
            [
                i.handle.pid
                for i in (*holders, *strays, *leaving)
                if i.handle is not None
            ],
        )
        if usage is None:
            return None
        least = most = reach = 0
        unsure = {}
        for instance in holders:
            held = _held(instance, device)
            if usage.held_mb is not None:
                actual = (
                    0
                    if instance.handle is None
                    else usage.held_mb.get(instance.handle.pid, 0)
                )
                mine = min(actual, held)
                least += mine
                most += mine
                reach += mine if instance.pinned else actual
                if _idle(instance) and actual > held:
                    unsure[instance.key] = actual - held
            elif instance.handle is None or not instance.handle.exited:
                measured = (
                    instance.measured_mb
                    if instance.placement.device == device
                    else None
                )
                known = 0 if measured is None else min(measured, held)
                # Idle, it holds what it held after its load; working or
                # loading, as much as its grant.
                quiet = measured is not None and _idle(instance)
                least += known
                most += known if quiet else held
                # A pinned one stays counted as `now` counts it.
                reach += known if instance.pinned or quiet else held
                if _idle(instance) and not quiet:
                    unsure[instance.key] = held - known
        # A restart's old engine, out of the ledger while it stops.
        for instance in leaving:
            mb = (
                _held(instance, device)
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
            return usage.total_mb - others - self._reserve_mb[device]

        def capacity(ours: int) -> int:
            return max(0, min(room(ours), self._cap_mb.get(device, room(ours))))

        return Reading(
            now=capacity(least),
            ever=capacity(most),
            reach=capacity(reach),
            others_mb=max(0, usage.used_mb - most - stray),
            unsure_mb=unsure,
            stray_mb=stray,
            capped=self._cap_mb.get(device, room(most)) < room(most),
        )

    def _usage(
        self, device: str, pids: Collection[int]
    ) -> hardware.Usage | None:
        """Reads a device, standing a recent reading in for a failed one.

        A failed read is tried once more; then the last good reading stands
        in for `_STALE` seconds. It may miss what other programs took
        since; every engine still starts only once its devices are read
        to fit, and processes it does not list count as other programs.
        """
        for _ in range(2):
            usage = self._read_usage(device, pids)
            if usage is not None:
                self._last_usage[device] = (self._clock(), usage)
                return usage
        read_at, usage = self._last_usage.get(device, (None, None))
        if read_at is None or self._clock() - read_at > _STALE:
            return None
        return usage

    def _plan(self, spec: LoadSpec) -> Plan:
        return plan(
            spec,
            list(self._instances.values()),
            _Readings(self._read),
            self._clock(),
            warm_for=self._warm_for,
        )

    @contextlib.asynccontextmanager
    async def use(self, spec: LoadSpec) -> AsyncIterator[Instance]:
        """Loads `spec` if needed and holds it busy for the block.

        Args:
            spec: What to load.

        Yields:
            The ready instance; it is not unloaded while the block runs.
        """
        instance = await self.acquire(spec)
        try:
            yield instance
        finally:
            self.release(instance)

    async def acquire(self, spec: LoadSpec) -> Instance:
        """Returns a ready instance for `spec`, marked busy.

        Pair every call with `release`, or use `use`.

        Args:
            spec: What to load.

        Returns:
            The ready instance.

        Raises:
            QueueFullError: Too many waiters, or the wait timed out.
            InsufficientMemoryError: No candidate device can hold it.
            LoadFailedError: The engine failed on every candidate device.
        """
        deadline = self._clock() + self._queue_timeout
        ticket = object()
        try:
            while True:
                instance = await self._live(spec.key)
                if instance is not None:
                    reused = await self._reuse(instance, spec, deadline)
                    if reused is not None:
                        return reused
                    continue
                if not self._queue or self._queue[0] is ticket:
                    decided = self._plan(spec)
                    if decided.step is Step.REFUSE:
                        raise InsufficientMemoryError(
                            decided.reason, decided.causes
                        )
                    if decided.step is not Step.WAIT:
                        if self._queue and self._queue[0] is ticket:
                            self._queue.popleft()
                        placed = await self._place(spec, decided)
                        if placed is not None:
                            return placed
                        # Its memory did not come back: planned again.
                        continue
                if ticket not in self._queue:
                    if len(self._queue) >= self._queue_max:
                        raise QueueFullError(
                            "Too many requests are waiting for a model to "
                            "finish.",
                            retry_after=_RETRY_AFTER,
                        )
                    self._queue.append(ticket)
                await self._wait_for_change(deadline)
        finally:
            if ticket in self._queue:
                self._queue.remove(ticket)
                await self._notify()

    def release(self, instance: Instance) -> None:
        """Ends one request on `instance`."""
        instance.busy -= 1
        instance.last_used = self._clock()
        if instance.busy == 0:
            self._notify_soon()

    async def unload(self, key: str) -> None:
        """Unloads an idle instance now.

        Raises:
            NotLoadedError: No instance has this id.
            BusyError: It is loading or serving requests.
        """
        instance = self._instances.get(key)
        if instance is None:
            raise NotLoadedError(f"No loaded instance {key!r}.")
        if instance.state is not State.READY or instance.busy:
            doing = "loading" if instance.state is State.LOADING else "busy"
            raise BusyError(f"{key!r} is {doing}; try again when it is idle.")
        await self._stop(instance)

    def pin(self, key: str, pinned: bool) -> Instance:
        """Pins (or unpins) an instance so it is never unloaded automatically.

        Raises:
            NotLoadedError: No instance has this id.
        """
        instance = self._instances.get(key)
        if instance is None:
            raise NotLoadedError(f"No loaded instance {key!r}.")
        instance.pinned = pinned
        if not pinned:
            self._notify_soon()
        return instance

    async def reap(self) -> None:
        """Keeps the ledger true; the caller runs it every few seconds.

        Asks engines that did not stop to stop again, drops instances whose
        process exited, unloads idle unpinned ones whose keep-alive has
        passed, then relieves every device other programs have grown into.
        """
        await self._stop_strays()
        for key in list(self._instances):
            await self._live(key)
        now = self._clock()
        await self._stop_all(
            [
                instance
                for instance in self._instances.values()
                if _idle(instance)
                and not instance.pinned
                and now - instance.last_used >= instance.keep_alive
            ]
        )
        devices = {
            device
            for instance in self._instances.values()
            for device in _needs(instance.placement, instance.reserved_mb)
        }
        for device in sorted(devices):
            await self._relieve(device)

    async def _stop_strays(self) -> None:
        for stray in list(self._strays):
            if not stray.handle.exited:
                with contextlib.suppress(Exception):
                    await self._engines[stray.spec.engine].stop(stray.handle)
            if stray.handle.exited:
                self._strays.remove(stray)
                await self._notify()
            else:
                _LOG.warning("%s still does not stop", stray.key)

    async def _relieve(self, device: str) -> None:
        """Unloads idle instances until the ledger fits a device.

        Least recently used first, against what other programs surely
        leave of it. Not while a load or a stop is under way there: until
        it ends the ledger holds both what goes and what comes, and the
        load starts only once its memory is there.
        """
        if self._stopping[device] or any(
            instance.state is not State.READY and _held(instance, device)
            for instance in self._instances.values()
        ):
            return
        reading = self._read(device)
        if reading is None:
            return
        room = reading.ever - self.used_mb(device)
        victims = _victims(
            {device: 0},
            lambda going: {device: room + sum(_held(i, device) for i in going)},
            sorted(
                (
                    i
                    for i in self._instances.values()
                    if _idle(i) and not i.pinned
                ),
                key=lambda i: i.last_used,
            ),
        )
        if victims is None:
            _LOG.warning(
                "%s holds %s MiB of models but has room for %s MiB, and "
                "nothing idle can be unloaded",
                device,
                self.used_mb(device),
                reading.ever,
            )
            return
        for victim in victims:
            _LOG.warning(
                "Unloading %s: other programs need the memory of %s",
                victim.key,
                device,
            )
        await self._stop_all(victims)

    async def shutdown(self) -> None:
        """Stops every instance, busy or not."""
        await asyncio.gather(
            *(
                self._stop(instance)
                for instance in list(self._instances.values())
                if instance.state is not State.STOPPING
            )
        )
        await self._stop_strays()

    async def _reuse(
        self, instance: Instance, spec: LoadSpec, deadline: float
    ) -> Instance | None:
        """Starts a request on an existing instance, or on its restart.

        Returns:
            The instance serving the request; None after waiting for a
            loading or stopping one, or after a restart whose memory did
            not come back, to be looked up again.

        Raises:
            SchedulerError: Its load failed, or the wait timed out.
        """
        if instance.state is not State.READY:
            await self._settle(instance, deadline)
            return None
        decided = self._plan(spec)
        if decided.step is Step.RESTART:
            _LOG.info("Restarting %s: %s", instance.key, decided.reason)
            # With its own spec, which the restart was planned with.
            restarted = await self._place(instance.spec, decided)
            if restarted is None:
                return None
            restarted.keep_alive = max(
                restarted.keep_alive, instance.keep_alive, spec.keep_alive
            )
            return restarted
        self._start(instance)
        instance.keep_alive = max(instance.keep_alive, spec.keep_alive)
        return instance

    async def _place(self, spec: LoadSpec, decided: Plan) -> Instance | None:
        """Loads as planned, with a request started on the result.

        Returns:
            The ready instance; None if its memory did not come back.
        """
        placed = self._reserve(spec, decided)
        # Shielded: a caller that disconnects mid-load must not leave a
        # half-loaded instance behind, nor one busy for ever.
        load = asyncio.ensure_future(
            self._load(placed, decided.victims, decided.fallback_mb)
        )
        load.add_done_callback(_retrieve)
        try:
            return await asyncio.shield(load)
        except asyncio.CancelledError:
            load.add_done_callback(self._release_unclaimed)
            raise

    def _release_unclaimed(self, load: asyncio.Future) -> None:
        if (
            not load.cancelled()
            and load.exception() is None
            and load.result() is not None
        ):
            self.release(load.result())

    def _start(self, instance: Instance) -> None:
        """Begins one request on a ready instance."""
        instance.busy += 1
        self._activity[instance.placement.device] += 1

    async def _settle(self, instance: Instance, deadline: float) -> None:
        """Waits until a loading or stopping instance is neither.

        Raises:
            SchedulerError: Its load failed, or the wait timed out.
        """
        if instance.state is State.STOPPING:
            # Its memory is free only once it has stopped.
            await self._wait_for_change(deadline)
            return
        if not instance.settled.is_set():
            try:
                await asyncio.wait_for(
                    instance.settled.wait(), max(0, deadline - self._clock())
                )
            except TimeoutError:
                raise self._timed_out() from None
        if instance.error is not None:
            raise instance.error

    async def _live(self, key: str) -> Instance | None:
        """Returns the instance with this id, dropping it if it exited."""
        instance = self._instances.get(key)
        if instance is None or not (
            instance.state is State.READY and instance.handle.exited
        ):
            return instance
        _LOG.warning("%s exited unexpectedly; freeing its memory", key)
        await self._stop(instance)
        return None

    def _reserve(self, spec: LoadSpec, decided: Plan) -> Instance:
        """Puts a planned load in the ledger and marks its victims.

        Runs without awaiting, right after `plan()`, so decisions and
        reservations are atomic.
        """
        for victim in decided.victims:
            victim.state = State.STOPPING
        instance = Instance(
            spec=spec,
            placement=decided.placement,
            reserved_mb=decided.grant_mb,
            notes=decided.notes,
            keep_alive=spec.keep_alive,
            last_used=self._clock(),
        )
        self._instances[spec.key] = instance
        self._on_event("loading", instance)
        return instance

    async def _load(
        self,
        instance: Instance,
        victims: Sequence[Instance],
        fallback_mb: int = 0,
    ) -> Instance | None:
        """Evicts the victims, spawns the engine and waits for its health.

        If the engine fails, a restart in place starts again in the grant
        it had (`fallback_mb`), and anything else on the next candidate
        device; when none is left, the instance is dropped and every
        waiter gets the error.

        Returns:
            The ready instance, busy with one request: `instance`, or its
            replacement; None if its memory did not come back, and it was
            dropped.

        Raises:
            LoadFailedError: The engine failed wherever it was tried.
        """
        await asyncio.gather(*(self._stop(victim) for victim in victims))
        try:
            spawned = await self._spawn_in_room(instance)
        except Exception as error:  # Engines fail in many ways.
            return await self._load_instead(instance, error, fallback_mb)
        if not spawned:
            self._drop(instance)
            instance.settled.set()
            self._on_event("unloaded", instance)
            await self._notify()
            return None
        # Busy before anyone sees it ready, so that no load evicts it
        # before its own request starts.
        self._start(instance)
        instance.state = State.READY
        instance.loaded_at = self._clock()
        instance.last_used = instance.loaded_at
        instance.settled.set()
        self._on_event("loaded", instance)
        await self._notify()
        return instance

    async def _load_instead(
        self, instance: Instance, error: Exception, fallback_mb: int
    ) -> Instance | None:
        """Loads a failed instance in its old grant, or on a later device.

        Returns:
            As `_load`.

        Raises:
            LoadFailedError: It failed there too, or nothing was left to
                try.
        """
        spec, device = instance.spec, instance.placement.device
        message = f"{instance.key!r} failed to start on {device}: {error}"
        self._drop(instance)
        if fallback_mb:
            # It ran in that grant a moment ago: likelier to start again
            # there than anywhere else.
            decided = Plan(Step.SHRINK, instance.placement, fallback_mb)
        else:
            devices = [placement.device for placement in spec.placements]
            later = spec.placements[devices.index(device) + 1 :]
            spec = dataclasses.replace(spec, placements=later)
            decided = self._plan(spec) if later else None
        if decided is not None and decided.placement is not None:
            if decided.placement.device == "cpu":
                note = Note(
                    "cpu",
                    f"Runs on the CPU, slowly: it failed on {device}. "
                    "Unload it to try the GPU again.",
                )
                decided = dataclasses.replace(
                    decided, notes=(*decided.notes, note)
                )
            placed = self._reserve(spec, decided)
            _LOG.warning("%s; trying %s", message, placed.placement.device)
            try:
                return await self._load(placed, decided.victims)
            finally:
                instance.settled.set()
        await self._fail(instance, LoadFailedError(message))
        raise instance.error from error

    def _drop(self, instance: Instance) -> None:
        if self._instances.get(instance.key) is instance:
            del self._instances[instance.key]

    async def _fail(self, instance: Instance, error: SchedulerError) -> None:
        """Drops a failed load and hands its error to every waiter."""
        self._drop(instance)
        instance.error = error
        instance.settled.set()
        self._on_event("failed", instance)
        await self._notify()

    def _room(self, instance: Instance) -> bool:
        """Reads whether the ledger fits every device the instance needs.

        A device that cannot be read does not: `plan()` would not have
        used it either.
        """
        for device in _needs(instance.placement, instance.reserved_mb):
            reading = self._read(device)
            if reading is None or self.used_mb(device) > reading.now:
                return False
        return True

    async def _spawn_in_room(self, instance: Instance) -> bool:
        """Spawns the instance once the ledger fits its devices.

        It waits outside its device's lock, so loads elsewhere go on;
        under the lock its devices are read once more and the engine
        spawns with nothing in between.

        Returns:
            Whether it spawned; not if the memory did not come back within
            `_ROOM_TIMEOUT`.
        """
        deadline = self._clock() + _ROOM_TIMEOUT
        while True:
            if self._room(instance):
                async with self._spawning[instance.placement.device]:
                    if self._room(instance):
                        await self._spawn(instance)
                        return True
            if self._clock() >= deadline:
                _LOG.warning(
                    "The memory reserved for %s on %s did not come back; "
                    "planning it again",
                    instance.key,
                    instance.placement.device,
                )
                return False
            await asyncio.sleep(_ROOM_POLL)

    async def _spawn(self, instance: Instance) -> None:
        """Starts the engine, waits for its health and measures it.

        Where the driver cannot attribute memory to the engine, the load is
        measured by its device's growth meanwhile.
        """
        engine = self._engines[instance.spec.engine]
        device = instance.placement.device
        before = self._read_usage(device, [])
        activity = self._activity[device]
        alone = not any(
            other.busy or other.state is State.STOPPING
            for other in self._instances.values()
            if other.placement.device == device
        )
        handle = await engine.spawn(instance.spec, device, instance.reserved_mb)
        instance.handle = handle
        try:
            async with asyncio.timeout(self._load_timeout):
                while not await engine.health(handle):
                    await asyncio.sleep(_HEALTH_INTERVAL)
        except BaseException:
            await engine.stop(handle)
            raise
        after = self._read_usage(device, [handle.pid])
        if after is None:
            return
        if after.held_mb is not None:
            instance.measured_mb = after.held_mb.get(handle.pid, 0)
            instance.measured_exactly = True
        elif (
            before is not None and alone and activity == self._activity[device]
        ):
            # Another program allocating meanwhile would be counted too;
            # nothing can tell, so a load is assumed to take seconds.
            instance.measured_mb = max(0, after.used_mb - before.used_mb)

    async def _stop_all(self, instances: list[Instance]) -> None:
        # Marked first, so that no load picks them as victims meanwhile.
        for instance in instances:
            instance.state = State.STOPPING
        await asyncio.gather(*(self._stop(instance) for instance in instances))

    async def _stop(self, instance: Instance) -> None:
        """Stops an instance and drops it from the ledger, whatever happens.

        If the engine fails to stop and its process still runs, it is
        asked again at every reaper tick; meanwhile its memory counts
        against capacity, named as an engine Bloom could not stop.
        """
        # A victim may have been replaced in the ledger by its own restart.
        replaced = self._instances.get(instance.key) is not instance
        instance.state = State.STOPPING
        devices = _needs(instance.placement, instance.reserved_mb)
        self._stopping.update(devices.keys())
        if replaced:
            self._leaving.append(instance)
        try:
            if instance.handle is not None:
                await self._engines[instance.spec.engine].stop(instance.handle)
        except Exception:  # Engines fail in many ways.
            _LOG.exception("Stopping %s failed", instance.key)
            if not instance.handle.exited:
                self._strays.append(instance)
        finally:
            self._stopping.subtract(devices.keys())
            if replaced:
                self._leaving.remove(instance)
            self._drop(instance)
            self._activity.update(devices.keys())
            # A restart's `loading` stands for both: its key never left.
            if not replaced:
                self._on_event("unloaded", instance)
            await self._notify()

    async def _wait_for_change(self, deadline: float) -> None:
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise self._timed_out()
        async with self._changed:
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except TimeoutError:
                raise self._timed_out() from None

    def _timed_out(self) -> QueueFullError:
        return QueueFullError(
            f"Waited {self._queue_timeout:g} s for a model to finish or load.",
            retry_after=_RETRY_AFTER,
        )

    async def _notify(self) -> None:
        async with self._changed:
            self._changed.notify_all()

    def _notify_soon(self) -> None:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self._notify())


def _needs(placement: Placement, grant: int) -> dict[str, int]:
    """Returns the MiB a placement holds per device, granted `grant`.

    Away from the CPU, its engine also holds RAM, and keeps there whatever
    of its want the grant leaves out.
    """
    if placement.device == "cpu":
        return {"cpu": grant}
    need = placement.need
    ram = need.ram_mb
    if grant < need.want_mb:
        base = need.ram_mb if need.short_ram_mb is None else need.short_ram_mb
        spilt = math.ceil(need.spill * (need.want_mb - grant))
        ram = max(ram, base + spilt)
    if ram:
        return {placement.device: grant, "cpu": ram}
    return {placement.device: grant}


def _held(instance: Instance, device: str) -> int:
    """Returns the MiB the ledger holds for an instance on a device."""
    return _needs(instance.placement, instance.reserved_mb).get(device, 0)


def _idle(instance: Instance) -> bool:
    """Whether an instance is loaded and serving no request."""
    return instance.state is State.READY and not instance.busy


def _retrieve(task: asyncio.Future) -> None:
    """Marks a shielded load's error as seen; its waiters re-raise it."""
    if not task.cancelled():
        task.exception()


def _gb(mb: int) -> str:
    return f"{mb / 1024:.1f} GB"
