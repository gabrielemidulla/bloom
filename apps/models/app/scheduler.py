"""Decides which model instances are loaded, where, and for how long.

The scheduler keeps a memory ledger per device and loads instances on demand:

- An instance is one loaded variant; every role bound to that variant shares
  it. Loads are single-flight: concurrent requests wait for the same load.
- A placement fits a device when its estimate fits the device's capacity
  next to what is reserved there. Capacity is read before every placement:
  the device's size, minus what other programs use now, minus a fixed
  reserve, and at most an admin's cap. A placement on a GPU also reserves
  the RAM its engine holds, on `cpu`.
- If it does not fit, idle unpinned instances holding memory there are
  evicted, least recently used first.
- If busy or loading instances stand in the way, the request waits in a
  bounded FIFO queue; past its length or its timeout the caller gets
  `QueueFullError`. Placements are tried in order, and a later one (the CPU)
  is used only when an earlier device can never hold the variant next to
  pinned instances and other programs, or the engine failed to start there:
  a model on the CPU runs many times slower than a short wait for the GPU.
  An idle instance put on a later device for want of memory is unloaded at
  its next request once the earlier device could hold it again.
- Just before an engine starts, its devices are read again, and it starts
  only once the ledger fits them: an evicted engine's memory, or another
  program's, may take a moment to come back.
- Idle instances unload after their keep-alive; pinned ones stay. The
  reaper also drops instances whose process exited, and unloads idle ones
  when other programs have grown into memory the ledger holds.

What other programs use is the device's use minus our engines'. Where the
driver attributes memory to processes, our engines' share is exact, each
counted at most at its reservation (more than that is not ours to plan
with). Where it cannot, each engine is taken to hold what it held after its
load, a figure kept only if nothing else on the device changed meanwhile;
that gives two bounds: the least our engines hold (for what is free now)
and the most (for what could ever be free, and for the reaper).

The scheduler starts no tasks and owns no processes: engines spawn them, and
the caller drives `reap()` periodically. That keeps it testable with fake
engines and a fake clock.
"""

import asyncio
import collections
from collections.abc import AsyncIterator, Callable, Collection
import contextlib
import dataclasses
import enum
import logging
import time
from typing import Any, Protocol

from app import catalog
from app import hardware

_LOG = logging.getLogger(__name__)
_HEALTH_INTERVAL = 0.25
# How often and how long a load re-reads its devices before it starts.
_ROOM_POLL = 0.25
_ROOM_TIMEOUT = 30
# Less than this used by other programs is a desktop's own use of a GPU:
# not worth naming as the reason a model does not fit.
_NOTABLE_MB = 512


@dataclasses.dataclass(frozen=True)
class Placement:
    """A device an instance may load on, with its memory estimate there.

    Attributes:
        device: Device id, e.g. `cuda:0` or `cpu`.
        estimate_mb: Expected memory use on that device.
        ram_mb: System RAM the engine also holds when `device` is not
            `cpu`, reserved on `cpu`; ignored on `cpu`.
    """

    device: str
    estimate_mb: int
    ram_mb: int = 0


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


class Engine(Protocol):
    """Starts and stops one kind of inference server.

    Attributes:
        host_ram_mb: System RAM an instance on a GPU also holds.
    """

    host_ram_mb: int

    def estimate(
        self, variant: catalog.Variant, kind: str, context: int
    ) -> int:
        """Returns the MiB `variant` needs on a device of `kind`."""
        ...

    async def spawn(self, spec: LoadSpec, placement: Placement) -> Handle:
        """Starts serving `spec` on `placement.device`."""
        ...

    async def health(self, handle: Handle) -> bool:
        """Returns whether the server answers; raises if it died."""
        ...

    async def stop(self, handle: Handle) -> None:
        """Stops the server and frees its memory."""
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
        reserved_mb: Memory held in the ledger on its device: the estimate.
        measured_mb: Memory it held right after the load, if measurable.
        measured_exactly: Whether the driver attributed `measured_mb` to
            its process, rather than it being the device's growth.
        pinned: Never unloaded automatically.
        busy: Requests in flight.
        keep_alive: Seconds it stays loaded when idle.
        last_used: Clock time of the last request's end.
        loaded_at: Clock time the load finished.
        handle: The engine's handle once spawned.
    """

    spec: LoadSpec
    placement: Placement
    state: State = State.LOADING
    reserved_mb: int = 0
    measured_mb: int | None = None
    measured_exactly: bool = False
    pinned: bool = False
    busy: int = 0
    keep_alive: float = 0
    last_used: float = 0
    loaded_at: float | None = None
    handle: Handle | None = None
    error: Exception | None = None
    settled: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)
    victims: list["Instance"] = dataclasses.field(default_factory=list)

    @property
    def key(self) -> str:
        """The instance id."""
        return self.spec.key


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
        pinned: Pinned instances stand in the way.
        others: Other programs stand in the way.
    """

    def __init__(
        self, message: str, *, pinned: bool = False, others: bool = False
    ) -> None:
        super().__init__(message)
        self.pinned = pinned
        self.others = others


class LoadFailedError(SchedulerError):
    """The engine failed to start or never became healthy."""


class BusyError(SchedulerError):
    """The instance is serving requests or still loading."""


class NotLoadedError(SchedulerError):
    """No instance has this id."""


ReadUsage = Callable[[str, Collection[int]], hardware.Usage | None]
OnEvent = Callable[[str, Instance], None]


@dataclasses.dataclass(frozen=True)
class _Reading:
    """What Bloom may reserve on a device, in all, as read just now.

    Attributes:
        now: Capacity with our engines counted at the least they may hold:
            what fits now, for sure.
        ever: Capacity with our engines counted at the most they may hold:
            what could fit once they are done, and what the reaper defends.
        others_mb: The least other programs use.
        used_mb: The device's whole use.
        unsure_mb: For each idle instance whose holding is not known, by
            key, how much more it may hold than `now` counts.
    """

    now: int
    ever: int
    others_mb: int
    used_mb: int
    unsure_mb: dict[str, int]


def _no_event(kind: str, instance: Instance) -> None:
    del kind, instance  # Unused.


class Scheduler:
    """Places, loads, shares and unloads instances.

    Args:
        engines: Engines by name.
        read_usage: Reads what a device holds now, and what each of the
            given processes holds there; None if it cannot be read.
        reserve_mb: Memory kept free per device id; the devices to use.
        cap_mb: Admin caps on what Bloom may use, per device id.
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
        self._clock = clock
        self._on_event = on_event
        self._queue_max = queue_max
        self._queue_timeout = queue_timeout
        self._load_timeout = load_timeout
        self._instances: dict[str, Instance] = {}
        self._queue: collections.deque[object] = collections.deque()
        self._changed = asyncio.Condition()
        # Spawns run one at a time, so a device's growth during a load is
        # that load's when nothing else there started, ended or stopped
        # (which bumps its count here) meanwhile.
        self._spawn_lock = asyncio.Lock()
        self._activity: collections.Counter[str] = collections.Counter()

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

    def _read(self, device: str) -> _Reading | None:
        """Reads a device and works out the capacity bounds."""
        if device not in self._reserve_mb:
            return None
        holders = [
            instance
            for instance in self._instances.values()
            if _held(instance, device)
        ]
        usage = self._read_usage(
            device,
            [i.handle.pid for i in holders if i.handle is not None],
        )
        if usage is None:
            return None
        least = most = 0
        unsure = {}
        for instance in holders:
            held = _held(instance, device)
            if usage.held_mb is not None:
                mine = (
                    0
                    if instance.handle is None
                    else min(usage.held_mb.get(instance.handle.pid, 0), held)
                )
                least += mine
                most += mine
            elif instance.handle is None or not instance.handle.exited:
                measured = (
                    instance.measured_mb
                    if instance.placement.device == device
                    else None
                )
                known = 0 if measured is None else min(measured, held)
                # Idle, it holds what it held after its load; working or
                # loading, as much as its reservation.
                quiet = measured is not None and _idle(instance)
                least += known
                most += known if quiet else held
                if _idle(instance) and not quiet:
                    unsure[instance.key] = held - known

        def capacity(ours: int) -> int:
            others = max(0, usage.used_mb - ours)
            room = usage.total_mb - others - self._reserve_mb[device]
            return max(0, min(room, self._cap_mb.get(device, room)))

        return _Reading(
            now=capacity(least),
            ever=capacity(most),
            others_mb=max(0, usage.used_mb - most),
            used_mb=usage.used_mb,
            unsure_mb=unsure,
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
                    if await self._reuse(instance, deadline):
                        instance.keep_alive = max(
                            instance.keep_alive, spec.keep_alive
                        )
                        return instance
                    continue
                if not self._queue or self._queue[0] is ticket:
                    placed = self._place(spec)
                    if isinstance(placed, Instance):
                        if self._queue and self._queue[0] is ticket:
                            self._queue.popleft()
                        # Shielded: a caller that disconnects mid-load must
                        # not leave a half-loaded instance behind.
                        load = asyncio.ensure_future(self._load(placed, spec))
                        load.add_done_callback(_retrieve)
                        loaded = await asyncio.shield(load)
                        self._start(loaded)
                        return loaded
                    if placed is not None:
                        raise placed
                if ticket not in self._queue:
                    if len(self._queue) >= self._queue_max:
                        raise QueueFullError(
                            "Every model slot is busy and the queue is full.",
                            retry_after=5,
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
        self._activity[instance.placement.device] += 1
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

        Drops instances whose process exited, unloads idle unpinned ones
        whose keep-alive has passed, then relieves every device other
        programs have grown into.
        """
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

    async def _relieve(self, device: str) -> None:
        """Unloads idle instances until the ledger fits a device.

        Least recently used first, against what other programs surely
        leave of it.
        """
        reading = self._read(device)
        if reading is None:
            return
        victims = self._victims(
            {device: 0}, {device: reading.ever - self.used_mb(device)}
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

    async def _reuse(self, instance: Instance, deadline: float) -> bool:
        """Starts a request on an existing instance, if it should serve it.

        Otherwise waits for it to load or stop, or unloads it from a device
        it should no longer be on, and returns False.

        Raises:
            SchedulerError: Its load failed, or the wait timed out.
        """
        if instance.state is not State.READY:
            await self._settle(instance, deadline)
            return False
        if self._misplaced(instance):
            _LOG.info(
                "Unloading %s from %s: a preferred device can hold it again",
                instance.key,
                instance.placement.device,
            )
            await self._stop(instance)
            return False
        self._start(instance)
        return True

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
                raise _timed_out() from None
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

    def _misplaced(self, instance: Instance) -> bool:
        """Whether an idle instance could now go on an earlier device.

        That is one put on a later device for want of memory, where an
        earlier one could now hold it, after a wait at most.
        """
        if instance.busy or instance.pinned:
            return False
        placements = instance.spec.placements
        for placement in placements[: placements.index(instance.placement)]:
            needs = _needs(placement, placement.estimate_mb)
            readings = {device: self._read(device) for device in needs}
            if all(readings.values()) and not self._short(needs, readings)[0]:
                return True
        return False

    def _place(
        self, spec: LoadSpec
    ) -> Instance | InsufficientMemoryError | None:
        """Reserves memory for `spec` on the first device that can take it.

        Runs without awaiting, so decisions and reservations are atomic.

        Returns:
            The new, reserved instance (its victims marked for eviction);
            None if it must wait for busy or loading instances; or why no
            device can hold it.
        """
        reasons = []
        pinned = others = False
        for placement in spec.placements:
            needs = _needs(placement, placement.estimate_mb)
            readings = {device: self._read(device) for device in needs}
            unknown = [d for d, reading in readings.items() if reading is None]
            if unknown:
                reasons.append(f"{unknown[0]} is not available")
                continue
            victims = self._victims(
                needs,
                {d: r.now - self.used_mb(d) for d, r in readings.items()},
                # An evicted instance's memory counted as other programs'
                # comes back too.
                {d: r.unsure_mb for d, r in readings.items()},
            )
            if victims is not None:
                for victim in victims:
                    victim.state = State.STOPPING
                instance = Instance(
                    spec=spec,
                    placement=placement,
                    reserved_mb=placement.estimate_mb,
                    keep_alive=spec.keep_alive,
                    last_used=self._clock(),
                    victims=victims,
                )
                self._instances[spec.key] = instance
                self._on_event("loading", instance)
                return instance
            short, by_pinned, by_others = self._short(needs, readings)
            if not short:
                return None
            reasons.extend(short)
            pinned |= by_pinned
            others |= by_others
        return InsufficientMemoryError(
            "; ".join(reasons) or "no device to run it on",
            pinned=pinned,
            others=others,
        )

    def _short(
        self, needs: dict[str, int], readings: dict[str, _Reading]
    ) -> tuple[list[str], bool, bool]:
        """Says where `needs` can never fit, whatever finishes or unloads.

        Returns:
            One sentence per device too small next to pinned instances and
            other programs, and whether each of those stands in the way.
        """
        sentences = []
        by_pinned = by_others = False
        for device, need in needs.items():
            reading = readings[device]
            pinned = sum(
                _held(instance, device) + reading.unsure_mb.get(instance.key, 0)
                for instance in self._instances.values()
                if instance.pinned
            )
            room = reading.ever - pinned
            if need <= room:
                continue
            causes = []
            others = (
                reading.others_mb if reading.others_mb >= _NOTABLE_MB else 0
            )
            if need <= room + pinned + others:
                if others:
                    causes.append(f"other programs use {_gb(others)}")
                    by_others = True
                if pinned:
                    causes.append(f"pinned models hold {_gb(pinned)}")
                    by_pinned = True
            if causes:
                sentences.append(
                    f"it needs {_gb(need)} on {device}, where "
                    f"{' and '.join(causes)}, leaving {_gb(room)}"
                )
            else:
                sentences.append(
                    f"it needs {_gb(need)} on {device}, which has "
                    f"{_gb(room)} for models"
                )
        return sentences, by_pinned, by_others

    def _victims(
        self,
        needs: dict[str, int],
        free: dict[str, int],
        unsure: dict[str, dict[str, int]] | None = None,
    ) -> list[Instance] | None:
        """Picks idle instances to evict so `needs` fit.

        Args:
            needs: MiB to find free, per device.
            free: MiB free in the ledger now, per device.
            unsure: Per device, what evicting an instance may free beyond
                its reservation there, by key.

        Returns:
            The instances to evict (possibly none), or None if it cannot fit
            without touching busy, loading or pinned instances.
        """
        free = dict(free)
        if all(needs[d] <= free[d] for d in needs):
            return []
        idle = sorted(
            (
                instance
                for instance in self._instances.values()
                if _idle(instance) and not instance.pinned
            ),
            key=lambda instance: instance.last_used,
        )
        victims = []
        for instance in idle:
            if not any(
                needs[d] > free[d] and _held(instance, d) for d in needs
            ):
                continue
            victims.append(instance)
            for device in needs:
                free[device] += _held(instance, device) + (unsure or {}).get(
                    device, {}
                ).get(instance.key, 0)
            if all(needs[d] <= free[d] for d in needs):
                return victims
        return None

    async def _load(self, instance: Instance, spec: LoadSpec) -> Instance:
        """Evicts the victims, spawns the engine and waits for its health.

        If the engine fails, the next candidate device is tried; when none is
        left, the instance is dropped and every waiter gets the error.

        Returns:
            The ready instance: `instance`, or its replacement on a fallback
            device.
        """
        victims, instance.victims = instance.victims, []
        await asyncio.gather(*(self._stop(victim) for victim in victims))
        try:
            async with self._spawn_lock:
                before = await self._room(instance)
                await self._spawn(instance, before)
        except InsufficientMemoryError as error:
            await self._fail(instance, error)
            raise
        except Exception as error:  # Engines fail in many ways.
            message = (
                f"{instance.key!r} failed to start on "
                f"{instance.placement.device}: {error}"
            )
            del self._instances[instance.key]
            position = spec.placements.index(instance.placement)
            fallback = dataclasses.replace(
                spec, placements=spec.placements[position + 1 :]
            )
            placed = self._place(fallback) if fallback.placements else None
            if isinstance(placed, Instance):
                _LOG.warning("%s; trying %s", message, placed.placement.device)
                try:
                    return await self._load(placed, fallback)
                finally:
                    instance.settled.set()
            await self._fail(instance, LoadFailedError(message))
            raise instance.error from error
        instance.state = State.READY
        instance.loaded_at = self._clock()
        instance.last_used = instance.loaded_at
        instance.settled.set()
        self._on_event("loaded", instance)
        await self._notify()
        return instance

    async def _fail(self, instance: Instance, error: SchedulerError) -> None:
        """Drops a failed load and hands its error to every waiter."""
        if self._instances.get(instance.key) is instance:
            del self._instances[instance.key]
        instance.error = error
        instance.settled.set()
        self._on_event("failed", instance)
        await self._notify()

    async def _room(self, instance: Instance) -> int | None:
        """Waits until the ledger fits every device the instance needs.

        Returns:
            The use of its own device then, None if unreadable.

        Raises:
            InsufficientMemoryError: Other programs kept the memory.
        """
        needs = _needs(instance.placement, instance.reserved_mb)
        deadline = self._clock() + _ROOM_TIMEOUT
        while True:
            readings = {device: self._read(device) for device in needs}
            short = [
                device
                for device, reading in readings.items()
                if reading is not None and self.used_mb(device) > reading.now
            ]
            if not short:
                reading = readings[instance.placement.device]
                return None if reading is None else reading.used_mb
            if self._clock() >= deadline:
                raise InsufficientMemoryError(
                    f"other programs took the memory reserved for it on "
                    f"{short[0]}; try again",
                    others=True,
                )
            await asyncio.sleep(_ROOM_POLL)

    async def _spawn(self, instance: Instance, before: int | None) -> None:
        """Starts the engine, waits for its health and measures it.

        Args:
            instance: What to start.
            before: Its device's use just before, to measure the load by
                where the driver cannot attribute memory to it.
        """
        engine = self._engines[instance.spec.engine]
        device = instance.placement.device
        activity = self._activity[device]
        alone = not any(
            other.busy or other.state is State.STOPPING
            for other in self._instances.values()
            if other.placement.device == device
        )
        handle = await engine.spawn(instance.spec, instance.placement)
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
            instance.measured_mb = max(0, after.used_mb - before)

    async def _stop_all(self, instances: list[Instance]) -> None:
        # Marked first, so that no load picks them as victims meanwhile.
        for instance in instances:
            instance.state = State.STOPPING
        await asyncio.gather(*(self._stop(instance) for instance in instances))

    async def _stop(self, instance: Instance) -> None:
        """Stops an instance and drops it from the ledger, whatever happens.

        If the engine fails to stop, its process may still hold memory; the
        next reading counts that as another program's.
        """
        if self._instances.get(instance.key) is not instance:
            return
        instance.state = State.STOPPING
        try:
            if instance.handle is not None:
                await self._engines[instance.spec.engine].stop(instance.handle)
        except Exception:  # Engines fail in many ways.
            _LOG.exception("Stopping %s failed", instance.key)
        finally:
            if self._instances.get(instance.key) is instance:
                del self._instances[instance.key]
            for device in _needs(instance.placement, instance.reserved_mb):
                self._activity[device] += 1
            self._on_event("unloaded", instance)
            await self._notify()

    async def _wait_for_change(self, deadline: float) -> None:
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise _timed_out()
        async with self._changed:
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except TimeoutError:
                raise _timed_out() from None

    async def _notify(self) -> None:
        async with self._changed:
            self._changed.notify_all()

    def _notify_soon(self) -> None:
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self._notify())


def _needs(placement: Placement, mb: int) -> dict[str, int]:
    """Returns the MiB a placement reserves per device, `mb` on its own."""
    if placement.ram_mb and placement.device != "cpu":
        return {placement.device: mb, "cpu": placement.ram_mb}
    return {placement.device: mb}


def _held(instance: Instance, device: str) -> int:
    """Returns the MiB the ledger holds for an instance on a device."""
    return _needs(instance.placement, instance.reserved_mb).get(device, 0)


def _idle(instance: Instance) -> bool:
    """Whether an instance is loaded and serving no request."""
    return instance.state is State.READY and not instance.busy


def _timed_out() -> QueueFullError:
    return QueueFullError(
        "Timed out waiting for a busy model to finish.", retry_after=5
    )


def _retrieve(task: asyncio.Future) -> None:
    """Marks a shielded load's error as seen; its waiters re-raise it."""
    if not task.cancelled():
        task.exception()


def _gb(mb: int) -> str:
    return f"{mb / 1024:.1f} GB"
