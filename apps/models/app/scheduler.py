"""Loads, shares and unloads model instances as `plan()` decides.

The scheduler keeps the memory ledger (`ledger`) and loads instances on
demand:

- An instance is one loaded variant; every role bound to that variant shares
  it. Loads are single-flight: concurrent requests wait for the same load.
- Capacity is read before every decision (`ledger.reading()`), and
  `plan.plan()` decides what to do with it.
- Waiting requests form a bounded FIFO queue; past its length or its timeout
  the caller gets `QueueFullError`. A request that waits for its loaded
  instance to be idle, to restart it with more memory, waits in a line of
  that instance's own, counted in the queue's length: later requests for
  it wait behind it, or they would keep it busy for ever.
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
  when other programs have grown into memory the ledger holds by more than
  half the device's reserve, until the whole reserve is free; never on a
  device where a load or a stop is under way, since until it ends the
  ledger holds both the old and the new by design. An engine that does
  not stop when asked is asked again at every reaper tick; meanwhile its
  memory is named as such, not as other programs'.
- An instance unloaded for another model, or for other programs, says so
  in a `reloaded` note while it loads again, if that is before its
  keep-alive would have unloaded it anyway.
- Events per key: `loading`, then `loaded` or `failed`; `unloaded` when it
  goes. A restart is `loading` then `loaded` (or `failed`) for a key that
  was loaded, with no `unloaded` for the instance it replaces; a load
  whose memory never came back is `unloaded` before it is planned again.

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
    Sequence,
)
import contextlib
import dataclasses
import logging
import time

from app import hardware
from app import ledger
from app import plan

_LOG = logging.getLogger(__name__)
_HEALTH_INTERVAL = 0.25
# How often and how long a load re-reads its devices before it starts;
# past that, it is planned again with what is there.
_ROOM_POLL = 0.25
_ROOM_TIMEOUT = 30
# How long the last good reading of a device stands in for one that fails:
# a driver that errs once must not send a GPU model to the CPU.
_STALE = 10
# Seconds a caller turned away for a full queue should wait.
_RETRY_AFTER = 5
# Notes that say why an instance loads: said while it does, not after.
_WHILE_LOADING = frozenset({"reloaded", "restarted"})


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
            `plan.Plan.causes`).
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
OnEvent = Callable[[str, ledger.Instance], None]


def _no_event(kind: str, instance: ledger.Instance) -> None:
    del kind, instance  # Unused.


class _Readings(dict):
    """Device readings, each read on first use."""

    def __init__(self, read: Callable[[str], ledger.Reading | None]) -> None:
        super().__init__()
        self._read = read

    def __missing__(self, device: str) -> ledger.Reading | None:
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
        names: What people call each device id (`hardware.called`).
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

    def __init__(  # noqa: PLR0913 (each device's settings, and the clock)
        self,
        engines: dict[str, ledger.Engine],
        read_usage: ReadUsage,
        *,
        reserve_mb: dict[str, int],
        cap_mb: dict[str, int] | None = None,
        names: dict[str, str] | None = None,
        warm_for: float = 300,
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
        self._names = dict(names or {})
        self._warm_for = warm_for
        self._clock = clock
        self._on_event = on_event
        self._queue_max = queue_max
        self._queue_timeout = queue_timeout
        self._load_timeout = load_timeout
        self._instances: dict[str, ledger.Instance] = {}
        self._queue: collections.deque[object] = collections.deque()
        # Per key, requests waiting for their instance (`_reuse`).
        self._lines: dict[str, collections.deque[object]] = {}
        # Pinned instances dropped as their memory did not come back: pinned
        # again at their next load.
        self._repin: set[str] = set()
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
        self._strays: list[ledger.Instance] = []
        self._leaving: list[ledger.Instance] = []
        self._last_usage: dict[str, tuple[float, hardware.Usage]] = {}
        # Instances unloaded for another (by its name; None for other
        # programs), until their keep-alive would have ended.
        self._evicted: dict[str, tuple[str | None, float]] = {}

    def instances(self) -> list[ledger.Instance]:
        """Returns the instances, loaded or loading, oldest first."""
        return list(self._instances.values())

    def get(self, key: str) -> ledger.Instance | None:
        """Returns the instance with this id, if any."""
        return self._instances.get(key)

    def used_mb(self, device: str) -> int:
        """Returns the MiB reserved on a device."""
        return sum(
            ledger.held(instance, device)
            for instance in self._instances.values()
        )

    def capacity_mb(self, device: str) -> int | None:
        """Returns what Bloom may surely reserve on a device now, in all.

        That is its size, minus what other programs use, minus the reserve,
        and at most the admin's cap.

        Returns:
            MiB, or None if the device is not used or cannot be read.
        """
        reading = self._read(device)
        return None if reading is None else reading.sure_mb

    def notes(
        self, instance: ledger.Instance, *, unnamed: bool = False
    ) -> tuple[ledger.Note, ...]:
        """Returns what an instance gives up to run, as things are now.

        Its notes from the load (why it loads, only while it does), and,
        if it was granted less than it wants, what it shares its device
        with now: other models (by name unless `unnamed`), other programs,
        an admin's cap; with none of those, the models it left room for
        that may come back yet (`plan.awaited`); or that it was all the
        device had when it loaded.
        """
        notes = instance.notes
        if instance.state is not ledger.State.LOADING:
            notes = tuple(n for n in notes if n.code not in _WHILE_LOADING)
        if not instance.short:
            return notes
        device = instance.placement.device
        neighbours = [
            other.spec.name or other.key
            for other in self._instances.values()
            if other is not instance
            and other.state is not ledger.State.STOPPING
            and ledger.held(other, device)
        ]
        room_for = [
            i.spec.name or i.key
            for i in plan.awaited(
                instance,
                self._instances.values(),
                self._clock(),
                self._warm_for,
            )
        ]
        if unnamed:
            neighbours = ["other models"] if neighbours else []
            room_for = ["other models"] if room_for else []
        note = plan.shared(
            instance,
            self._called(device),
            neighbours,
            self._read(device),
            self._cap_mb.get(device),
            room_for,
        )
        return (*notes, note)

    def _read(self, device: str) -> ledger.Reading | None:
        """Reads a device and works out what the ledger may hold there.

        In RAM it also raises the most shared memory each engine was seen
        to hold (`_ram_kept`): a side effect of a read, harmless since the
        mark only ever rises and only stands for memory RAM still holds.
        """
        if device not in self._reserve_mb:
            return None
        holders = [
            instance
            for instance in self._instances.values()
            if ledger.held(instance, device)
        ]
        strays = [stray for stray in self._strays if ledger.held(stray, device)]
        leaving = [i for i in self._leaving if ledger.held(i, device)]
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
        if hardware.kind(device) == "cpu" and usage.held_mb is not None:
            usage = self._ram_kept(usage, (*holders, *strays, *leaving))
        return ledger.reading(
            device,
            usage,
            holders,
            leaving=leaving,
            strays=strays,
            reserve_mb=self._reserve_mb[device],
            cap_mb=self._cap_mb.get(device),
        )

    def _ram_kept(
        self, usage: hardware.Usage, engines: Sequence[ledger.Instance]
    ) -> hardware.Usage:
        """Counts engines' shared memory at the most each was seen to hold.

        Measured: while Qwen4 read its weights, the kernel took sd-server's
        6 GB of shared memory out of its RSS, but not out of RAM (the
        system's shared memory and available RAM did not move): read as
        is, it turned into other programs' memory, and the reaper unloaded
        a pair that fitted. Taken out of RSS, shared pages wait in the
        swap cache until written out; then, and when an engine unmaps them
        or exits, they leave RAM. So no more is added back than the shared
        memory RAM holds that no engine has resident; other programs'
        (tmpfs, a browser's) is a few hundred MiB of that at most. Other
        memory counts as read: what an engine frees, or the kernel swaps
        out, is free.
        """
        held = dict(usage.held_mb)
        left = max(0, usage.shmem_mb - sum(usage.shared_mb.values()))
        for i in engines:
            pid = None if i.handle is None else i.handle.pid
            if pid in held and pid in usage.shared_mb and not i.handle.exited:
                shared = usage.shared_mb[pid]
                i.shared_seen_mb = max(i.shared_seen_mb, shared)
                kept = min(i.shared_seen_mb - shared, left)
                held[pid] += kept
                left -= kept
        return dataclasses.replace(usage, held_mb=held)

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

    def refuses(self, spec: ledger.LoadSpec) -> bool:
        """Whether a request for `spec` would be refused as things are now."""
        return self._plan(spec).step is plan.Step.REFUSE

    def _plan(self, spec: ledger.LoadSpec) -> plan.Plan:
        return plan.plan(
            spec,
            list(self._instances.values()),
            _Readings(self._read),
            self._clock(),
            warm_for=self._warm_for,
            names=self._names,
        )

    def _called(self, device: str) -> str:
        """Returns what people call `device`."""
        return self._names.get(device) or hardware.called(device)

    @contextlib.asynccontextmanager
    async def use(
        self, spec: ledger.LoadSpec
    ) -> AsyncIterator[ledger.Instance]:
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

    async def acquire(self, spec: ledger.LoadSpec) -> ledger.Instance:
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
        waited = False
        try:
            while True:
                instance = await self._live(spec.key)
                if instance is not None:
                    waited = True
                    # Waiting on its instance, it must not hold up loads of
                    # other models, nor count twice against the bound.
                    if ticket in self._queue:
                        self._queue.remove(ticket)
                        self._notify_soon()
                    reused = await self._reuse(instance, spec, deadline, ticket)
                    if reused is not None:
                        return reused
                    continue
                self._leave_line(spec.key, ticket)
                if not self._queue or self._queue[0] is ticket:
                    decided = self._plan(spec)
                    if decided.step is plan.Step.REFUSE:
                        raise InsufficientMemoryError(
                            decided.reason, decided.causes
                        )
                    if decided.step is not plan.Step.WAIT:
                        if self._queue and self._queue[0] is ticket:
                            self._queue.popleft()
                        placed = await self._place(spec, decided)
                        if placed is not None:
                            return placed
                        # Its memory did not come back: planned again.
                        continue
                self._join_queue(ticket, waited)
                waited = True
                await self._wait_for_change(deadline)
        finally:
            self._leave_line(spec.key, ticket)
            if ticket in self._queue:
                self._queue.remove(ticket)
                await self._notify()

    def _join_queue(self, ticket: object, waited: bool) -> None:
        """Queues a request, if not yet queued.

        Raises:
            QueueFullError: The queue is full, and it has not `waited` yet:
                let in once, it is never turned away for those after it.
        """
        if ticket in self._queue:
            return
        if not waited:
            self._check_room_to_wait()
        self._queue.append(ticket)

    def _check_room_to_wait(self) -> None:
        """Raises `QueueFullError` if no other request may wait."""
        waiting = len(self._queue) + sum(map(len, self._lines.values()))
        if waiting >= self._queue_max:
            raise QueueFullError(
                "Too many requests are waiting for a model to finish.",
                retry_after=_RETRY_AFTER,
            )

    def _leave_line(self, key: str, ticket: object) -> None:
        """Takes a request out of its instance's line, if it is in it."""
        line = self._lines.get(key)
        if line is None or ticket not in line:
            return
        line.remove(ticket)
        if not line:
            del self._lines[key]
        self._notify_soon()

    def release(self, instance: ledger.Instance) -> None:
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
        if instance.state is not ledger.State.READY or instance.busy:
            doing = (
                "loading" if instance.state is ledger.State.LOADING else "busy"
            )
            raise BusyError(f"{key!r} is {doing}; try again when it is idle.")
        await self._stop(instance, keep=False)

    def pin(self, key: str, pinned: bool) -> ledger.Instance:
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
                if ledger.idle(instance)
                and not instance.pinned
                and now - instance.last_used >= instance.keep_alive
            ]
        )
        devices = {
            device
            for instance in self._instances.values()
            for device in ledger.needs(instance.placement, instance.reserved_mb)
        }
        for device in sorted(devices):
            await self._relieve(device)

    async def _stop_strays(self) -> None:
        for stray in list(self._strays):
            if not stray.handle.exited:
                with contextlib.suppress(Exception):
                    await self._engines[stray.spec.engine].stop(
                        stray.handle, keep=True
                    )
            if stray.handle.exited:
                self._strays.remove(stray)
                await self._notify()
            else:
                _LOG.warning("%s still does not stop", stray.key)

    async def _relieve(self, device: str) -> None:
        """Unloads idle instances until the ledger fits a device.

        Only once other programs have taken more than half of the device's
        reserve, and then until the whole of it is free again, least
        recently used first, against what other programs surely leave of
        it. The reserve is there to absorb such small use (a driver holds
        some MiB per engine it names no process for): unloading a model
        for it would defeat it, and the gap between the two marks keeps
        the reaper from unloading and loading by turns. Not while a load
        or a stop is under way there: until it ends the ledger holds both
        what goes and what comes, and the load starts only once its
        memory is there.
        """
        if self._stopping[device] or any(
            instance.state is not ledger.State.READY
            and ledger.held(instance, device)
            for instance in self._instances.values()
        ):
            return
        reading = self._read(device)
        if reading is None:
            return
        room = reading.settled_mb - self.used_mb(device)
        if room >= -(self._reserve_mb[device] // 2):
            return
        victims = plan.pick_victims(
            {device: 0},
            lambda going: {
                device: room + sum(ledger.held(i, device) for i in going)
            },
            sorted(
                (
                    i
                    for i in self._instances.values()
                    if ledger.idle(i) and not i.pinned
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
                reading.settled_mb,
            )
            return
        for victim in victims:
            _LOG.warning(
                "Unloading %s: other programs need the memory of %s",
                victim.key,
                device,
            )
            self._evict(victim, None)
        await self._stop_all(victims)

    async def shutdown(self) -> None:
        """Stops every instance, busy or not."""
        await asyncio.gather(
            *(
                self._stop(instance)
                for instance in list(self._instances.values())
                if instance.state is not ledger.State.STOPPING
            )
        )
        await self._stop_strays()

    async def _reuse(
        self,
        instance: ledger.Instance,
        spec: ledger.LoadSpec,
        deadline: float,
        ticket: object,
    ) -> ledger.Instance | None:
        """Starts a request on an existing instance, or on its restart.

        It waits in the instance's line while it waits for the instance to
        be idle, or behind one that does.

        Returns:
            The instance serving the request; None after waiting for a
            loading or stopping one, or after a restart whose memory did
            not come back, to be looked up again.

        Raises:
            SchedulerError: Its load failed, or the wait timed out.
        """
        if instance.state is not ledger.State.READY:
            await self._settle(instance, deadline)
            return None
        decided = self._plan(spec)
        if decided.step is plan.Step.REFUSE:
            raise InsufficientMemoryError(decided.reason, decided.causes)
        line = self._lines.get(spec.key)
        if decided.step is plan.Step.WAIT or (line and line[0] is not ticket):
            # It waits for the instance to be idle, or behind one that
            # does: requests it served meanwhile would keep it busy.
            if line is None or ticket not in line:
                self._check_room_to_wait()
                self._lines.setdefault(spec.key, collections.deque()).append(
                    ticket
                )
            await self._wait_for_change(deadline)
            return None
        self._leave_line(spec.key, ticket)
        if decided.step is plan.Step.RESTART:
            _LOG.info("Restarting %s: %s", instance.key, decided.reason)
            restarted = await self._place(decided.spec, decided)
            if restarted is None:
                return None
            restarted.keep_alive = max(
                restarted.keep_alive, instance.keep_alive, spec.keep_alive
            )
            if (
                decided.spec is not instance.spec
                and restarted.spec is instance.spec
            ):
                # Restarted for this request, it failed and started again
                # as it was, short of what the request needs.
                self.release(restarted)
                name = spec.name or spec.key
                if decided.spec.merged != instance.spec.merged:
                    raise LoadFailedError(
                        f"{name} failed to start with these LoRAs merged "
                        "into its weights, and runs again as it was, without "
                        "them. Try again; if it fails again, draw without "
                        "these LoRAs"
                    )
                raise LoadFailedError(
                    f"{name} failed to start with the memory this request "
                    "needs, and runs again as it was. Send fewer reference "
                    "pictures or LoRAs, or try again"
                )
            return restarted
        if decided.spec is not None:
            # It holds more in place for this request.
            instance.spec, instance.placement = decided.spec, decided.placement
            instance.reserved_mb = decided.grant_mb
            instance.room_for = decided.room_for
        if decided.notes:
            instance.notes = (
                *(n for n in instance.notes if n.code != "cpu"),
                *decided.notes,
            )
        self._start(instance)
        instance.keep_alive = max(instance.keep_alive, spec.keep_alive)
        return instance

    async def _place(
        self, spec: ledger.LoadSpec, decided: plan.Plan
    ) -> ledger.Instance | None:
        """Loads as planned, with a request started on the result.

        Returns:
            The ready instance; None if its memory did not come back.
        """
        placed = self._reserve(spec, decided)
        # Shielded: a caller that disconnects mid-load must not leave a
        # half-loaded instance behind, nor one busy for ever.
        load = asyncio.ensure_future(
            self._load(placed, decided.victims, decided.fallback)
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

    def _start(self, instance: ledger.Instance) -> None:
        """Begins one request on a ready instance."""
        instance.busy += 1
        self._activity[instance.placement.device] += 1

    async def _settle(self, instance: ledger.Instance, deadline: float) -> None:
        """Waits until a loading or stopping instance is neither.

        Raises:
            SchedulerError: Its load failed, or the wait timed out.
        """
        if instance.state is ledger.State.STOPPING:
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

    async def _live(self, key: str) -> ledger.Instance | None:
        """Returns the instance with this id, dropping it if it exited."""
        instance = self._instances.get(key)
        if instance is None or not (
            instance.state is ledger.State.READY and instance.handle.exited
        ):
            return instance
        _LOG.warning("%s exited unexpectedly; freeing its memory", key)
        await self._stop(instance)
        return None

    def _reserve(
        self, spec: ledger.LoadSpec, decided: plan.Plan
    ) -> ledger.Instance:
        """Puts a planned load in the ledger and marks its victims.

        Runs without awaiting, right after `plan()`, so decisions and
        reservations are atomic.
        """
        pinned = spec.key in self._repin
        self._repin.discard(spec.key)
        for victim in decided.victims:
            victim.state = ledger.State.STOPPING
            if victim.key != spec.key:
                self._evict(victim, spec.name or spec.key)
            else:
                # A restart stays pinned, and an admin may pin or unpin it
                # while it loads.
                pinned = victim.pinned
                # Out of the ledger from now, its engine still holds its
                # memory: not other programs', until it has stopped.
                self._leaving.append(victim)
        notes = decided.notes
        by, until = self._evicted.pop(spec.key, (None, 0))
        if self._clock() < until:
            notes = (*notes, plan.reloaded(by))
        instance = ledger.Instance(
            spec=spec,
            placement=decided.placement,
            reserved_mb=decided.grant_mb,
            notes=notes,
            room_for=decided.room_for,
            keep_alive=spec.keep_alive,
            last_used=self._clock(),
            pinned=pinned,
        )
        self._instances[spec.key] = instance
        self._on_event("loading", instance)
        return instance

    def _evict(self, victim: ledger.Instance, by: str | None) -> None:
        """Remembers that `victim` goes for `by` (None: other programs)."""
        self._evicted[victim.key] = (by, victim.last_used + victim.keep_alive)
        # It leaves room for no one now; kept, the models it left room for
        # would chain every instance unloaded since start, one per swap.
        victim.room_for = ()

    async def _load(
        self,
        instance: ledger.Instance,
        victims: Sequence[ledger.Instance],
        fallback: ledger.Instance | None = None,
    ) -> ledger.Instance | None:
        """Evicts the victims, spawns the engine and waits for its health.

        If the engine fails, a restart in place starts again as it was
        (`fallback`), as does a restart for a request whose memory does not
        come back; anything else that fails is tried on the next candidate
        device. When none is left, the instance is dropped and every waiter
        gets the error.

        Returns:
            The ready instance, busy with one request: `instance`, or its
            replacement; None if its memory did not come back, and it was
            dropped.

        Raises:
            LoadFailedError: The engine failed wherever it was tried.
            InsufficientMemoryError: A restart for a request, back as it
                was, since its memory did not come back.
        """
        await asyncio.gather(*(self._stop(victim) for victim in victims))
        try:
            spawned = await self._spawn_in_room(instance)
        except Exception as error:  # Engines fail in many ways.
            return await self._load_instead(instance, error, fallback)
        if (
            not spawned
            and fallback is not None
            and instance.spec is not fallback.spec
        ):
            # A restart for a request (pinned perhaps) whose larger grant
            # other programs kept: as it was beats unloaded and unpinned,
            # and the request is refused for what happened, not as if the
            # engine failed. A restart to grow is planned again with what
            # is there (pinned again, if an admin pinned it meanwhile).
            error = TimeoutError("its memory did not come back")
            restored = await self._load_instead(instance, error, fallback)
            if restored is not None:
                self.release(restored)
            raise InsufficientMemoryError(
                "other programs took back the memory it was to restart in, "
                "so it runs as it was",
                frozenset({"others"}),
            )
        if not spawned:
            if instance.pinned:
                self._repin.add(instance.key)
            self._drop(instance)
            instance.settled.set()
            self._on_event("unloaded", instance)
            await self._notify()
            return None
        # Busy before anyone sees it ready, so that no load evicts it
        # before its own request starts.
        self._start(instance)
        instance.state = ledger.State.READY
        instance.loaded_at = self._clock()
        instance.last_used = instance.loaded_at
        instance.settled.set()
        self._on_event("loaded", instance)
        await self._notify()
        return instance

    async def _load_instead(
        self,
        instance: ledger.Instance,
        error: Exception,
        fallback: ledger.Instance | None,
    ) -> ledger.Instance | None:
        """Loads a failed instance as it was, or on a later device.

        Returns:
            As `_load`.

        Raises:
            LoadFailedError: It failed there too, or nothing was left to
                try.
        """
        spec, device = instance.spec, instance.placement.device
        message = f"{instance.key!r} failed to start on {device}: {error}"
        self._drop(instance)
        if fallback is not None:
            # It ran so a moment ago: likelier to start again so than
            # anywhere else.
            spec = fallback.spec
            decided = plan.Plan(
                plan.Step.SHRINK,
                fallback.placement,
                fallback.reserved_mb,
                room_for=fallback.room_for,
            )
        else:
            devices = [placement.device for placement in spec.placements]
            later = spec.placements[devices.index(device) + 1 :]
            spec = dataclasses.replace(spec, placements=later)
            decided = self._plan(spec) if later else None
        if decided is not None and decided.placement is not None:
            # Why it loads again is as true of the second try.
            notes = [n for n in instance.notes if n.code == "reloaded"]
            if decided.placement.device == "cpu":
                notes.append(plan.failed_on(self._called(device)))
            decided = dataclasses.replace(
                decided, notes=(*notes, *decided.notes)
            )
            placed = self._reserve(spec, decided)
            placed.pinned = instance.pinned
            _LOG.warning("%s; trying %s", message, placed.placement.device)
            try:
                return await self._load(placed, decided.victims)
            finally:
                instance.settled.set()
        await self._fail(instance, LoadFailedError(message))
        raise instance.error from error

    def _drop(self, instance: ledger.Instance) -> None:
        if self._instances.get(instance.key) is instance:
            del self._instances[instance.key]

    async def _fail(
        self, instance: ledger.Instance, error: SchedulerError
    ) -> None:
        """Drops a failed load and hands its error to every waiter."""
        self._drop(instance)
        instance.error = error
        instance.settled.set()
        self._on_event("failed", instance)
        await self._notify()

    def _room(self, instance: ledger.Instance) -> bool:
        """Reads whether the ledger fits every device the instance needs.

        A device that cannot be read does not: `plan()` would not have
        used it either.
        """
        for device in ledger.needs(instance.placement, instance.reserved_mb):
            reading = self._read(device)
            if reading is None or self.used_mb(device) > reading.sure_mb:
                return False
        return True

    async def _spawn_in_room(self, instance: ledger.Instance) -> bool:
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

    async def _spawn(self, instance: ledger.Instance) -> None:
        """Starts the engine, waits for its health and measures it.

        Where the driver cannot attribute memory to the engine, the load is
        measured by its device's growth meanwhile.
        """
        engine = self._engines[instance.spec.engine]
        device = instance.placement.device
        before = self._read_usage(device, [])
        activity = self._activity[device]
        alone = not any(
            other.busy or other.state is ledger.State.STOPPING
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
            await engine.stop(handle, keep=True)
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

    async def _stop_all(self, instances: list[ledger.Instance]) -> None:
        # Marked first, so that no load picks them as victims meanwhile.
        for instance in instances:
            instance.state = ledger.State.STOPPING
        await asyncio.gather(*(self._stop(instance) for instance in instances))

    async def _stop(self, instance: ledger.Instance, keep: bool = True) -> None:
        """Stops an instance and drops it from the ledger, whatever happens.

        Only an unload by hand does not `keep` (`ledger.Engine.stop`).

        If the engine fails to stop and its process still runs, it is
        asked again at every reaper tick; meanwhile its memory counts
        against capacity, named as an engine Bloom could not stop.
        """
        # A victim may have been replaced in the ledger by its own restart.
        replaced = self._instances.get(instance.key) is not instance
        instance.state = ledger.State.STOPPING
        devices = ledger.needs(instance.placement, instance.reserved_mb)
        self._stopping.update(devices.keys())
        if replaced and instance not in self._leaving:
            self._leaving.append(instance)
        try:
            if instance.handle is not None:
                await self._engines[instance.spec.engine].stop(
                    instance.handle, keep
                )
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


def _retrieve(task: asyncio.Future) -> None:
    """Marks a shielded load's error as seen; its waiters re-raise it."""
    if not task.cancelled():
        task.exception()
