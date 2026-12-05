"""Decides which model instances are loaded, where, and for how long.

The scheduler keeps a memory ledger per device and loads instances on demand:

- An instance is one loaded variant; every role bound to that variant shares
  it. Loads are single-flight: concurrent requests wait for the same load.
- A placement fits a device when its estimate fits the device's budget (which
  already excludes the 10% headroom) next to what is reserved there.
- If it does not fit, idle unpinned instances on that device are evicted,
  least recently used first. Placements are tried in order, so a variant that
  also runs on the CPU falls back to it when its GPU is full of busy or pinned
  instances, or when the engine fails to start there.
- If only busy instances stand in the way, the request waits in a bounded
  FIFO queue; past its length or its timeout the caller gets `QueueFullError`.
- After a load, the engine's real usage is measured and replaces the
  estimate in the ledger.
- Idle instances unload after their keep-alive; pinned ones stay.

The scheduler starts no tasks and owns no processes: engines spawn them, and
the caller drives `reap()` periodically. That keeps it testable with fake
engines and a fake clock.
"""

import asyncio
import collections
from collections.abc import AsyncIterator, Awaitable, Callable
import contextlib
import dataclasses
import enum
import logging
import time
from typing import Any, Protocol

_LOG = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Placement:
    """A device an instance may load on, with its memory estimate there.

    Attributes:
        device: Device id, e.g. `cuda:0` or `cpu`.
        estimate_mb: Expected memory use on that device.
    """

    device: str
    estimate_mb: int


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
    """A running engine process (or remote endpoint)."""

    base_url: str


class Engine(Protocol):
    """Starts and stops one kind of inference server."""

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
        reserved_mb: Memory held in the ledger: the estimate until measured.
        measured_mb: Memory measured after the load, if measurable.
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
    """No device can ever hold the instance next to the pinned ones."""


class LoadFailedError(SchedulerError):
    """The engine failed to start or never became healthy."""


class BusyError(SchedulerError):
    """The instance is serving requests or still loading."""


class NotLoadedError(SchedulerError):
    """No instance has this id."""


Measure = Callable[[Instance], Awaitable[int | None]]
OnEvent = Callable[[str, Instance], None]


async def _no_measure(instance: Instance) -> None:
    del instance  # Unused.


def _no_event(kind: str, instance: Instance) -> None:
    del kind, instance  # Unused.


class Scheduler:
    """Places, loads, shares and unloads instances.

    Args:
        budgets: MiB Bloom may use per device id.
        engines: Engines by name.
        clock: Monotonic clock in seconds; injectable for tests.
        measure: Measures an instance's memory after it became healthy.
        on_event: Called with `loading`, `loaded`, `unloaded` or `failed`.
        queue_max: Requests that may wait for memory at once.
        queue_timeout: Seconds a request may wait for memory.
        load_timeout: Seconds an engine may take to become healthy.
        health_interval: Seconds between health probes during a load.
    """

    def __init__(
        self,
        budgets: dict[str, int],
        engines: dict[str, Engine],
        *,
        clock: Callable[[], float] = time.monotonic,
        measure: Measure = _no_measure,
        on_event: OnEvent = _no_event,
        queue_max: int = 8,
        queue_timeout: float = 300,
        load_timeout: float = 300,
        health_interval: float = 0.25,
    ) -> None:
        self.budgets = dict(budgets)
        self._engines = engines
        self._clock = clock
        self._measure = measure
        self._on_event = on_event
        self._queue_max = queue_max
        self._queue_timeout = queue_timeout
        self._load_timeout = load_timeout
        self._health_interval = health_interval
        self._instances: dict[str, Instance] = {}
        self._queue: collections.deque[object] = collections.deque()
        self._changed = asyncio.Condition()
        # Spawns run one at a time, so measuring a device's memory before and
        # after a load attributes the difference to that load alone.
        self._spawn_lock = asyncio.Lock()

    def instances(self) -> list[Instance]:
        """Returns the instances, loaded or loading, oldest first."""
        return list(self._instances.values())

    def get(self, key: str) -> Instance | None:
        """Returns the instance with this id, if any."""
        return self._instances.get(key)

    def used_mb(self, device: str) -> int:
        """Returns the MiB reserved on a device."""
        return sum(
            instance.reserved_mb
            for instance in self._instances.values()
            if instance.placement.device == device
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
            InsufficientMemoryError: No candidate device can ever hold it.
            LoadFailedError: The engine failed on every candidate device.
        """
        deadline = self._clock() + self._queue_timeout
        ticket = object()
        try:
            while True:
                instance = self._instances.get(spec.key)
                if instance is not None:
                    if instance.state is State.READY:
                        instance.busy += 1
                        instance.keep_alive = max(
                            instance.keep_alive, spec.keep_alive
                        )
                        return instance
                    await instance.settled.wait()
                    if instance.error is not None:
                        raise instance.error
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
                        loaded.busy += 1
                        return loaded
                    if placed is not None:
                        raise InsufficientMemoryError(placed)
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
        """Unloads idle, unpinned instances whose keep-alive has passed."""
        now = self._clock()
        expired = [
            instance
            for instance in self._instances.values()
            if instance.state is State.READY
            and not instance.busy
            and not instance.pinned
            and now - instance.last_used >= instance.keep_alive
        ]
        for instance in expired:
            await self._stop(instance)

    async def shutdown(self) -> None:
        """Stops every instance, busy or not."""
        await asyncio.gather(
            *(
                self._stop(instance)
                for instance in list(self._instances.values())
                if instance.state is not State.STOPPING
            ),
            return_exceptions=True,
        )

    def _place(self, spec: LoadSpec) -> Instance | str | None:
        """Reserves memory for `spec` on the first device that can take it.

        Runs without awaiting, so decisions and reservations are atomic.

        Returns:
            The new, reserved instance (its victims marked for eviction);
            None if busy instances block every device for now; or the reason
            no device can ever hold it.
        """
        for placement in spec.placements:
            if placement.device not in self.budgets:
                continue
            victims = self._victims(placement)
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
                return instance
        reasons = []
        for placement in spec.placements:
            budget = self.budgets.get(placement.device)
            if budget is None:
                reasons.append(f"{placement.device} is not available")
                continue
            pinned = sum(
                instance.reserved_mb
                for instance in self._instances.values()
                if instance.placement.device == placement.device
                and instance.pinned
            )
            if placement.estimate_mb <= budget - pinned:
                return None
            reasons.append(
                f"it needs {_gb(placement.estimate_mb)} on "
                f"{placement.device}, which has {_gb(budget - pinned)}"
                + (" next to pinned models" if pinned else "")
            )
        return "; ".join(reasons) or "no device to run it on"

    def _victims(self, placement: Placement) -> list[Instance] | None:
        """Picks idle instances to evict so `placement` fits.

        Returns:
            The instances to evict (possibly none), or None if it cannot fit
            without touching busy, loading or pinned instances.
        """
        device = placement.device
        free = self.budgets[device] - self.used_mb(device)
        if placement.estimate_mb <= free:
            return []
        idle = sorted(
            (
                instance
                for instance in self._instances.values()
                if instance.placement.device == device
                and instance.state is State.READY
                and not instance.busy
                and not instance.pinned
            ),
            key=lambda instance: instance.last_used,
        )
        victims = []
        for instance in idle:
            victims.append(instance)
            free += instance.reserved_mb
            if placement.estimate_mb <= free:
                return victims
        return None

    async def _load(self, instance: Instance, spec: LoadSpec) -> Instance:
        """Evicts the victims, spawns the engine and waits for its health.

        If the engine fails, the next candidate device is tried; when none is
        left, the instance is dropped and every waiter gets `LoadFailedError`.

        Returns:
            The ready instance: `instance`, or its replacement on a fallback
            device.
        """
        victims, instance.victims = instance.victims, []
        await asyncio.gather(*(self._stop(victim) for victim in victims))
        self._on_event("loading", instance)
        try:
            async with self._spawn_lock:
                await self._spawn(instance)
        except Exception as error:  # Engines fail in many ways.
            del self._instances[instance.key]
            message = (
                f"{instance.key!r} failed to start on "
                f"{instance.placement.device}: {error}"
            )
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
            instance.error = LoadFailedError(message)
            instance.settled.set()
            self._on_event("failed", instance)
            await self._notify()
            raise instance.error from error
        instance.state = State.READY
        instance.loaded_at = self._clock()
        instance.last_used = instance.loaded_at
        instance.settled.set()
        self._on_event("loaded", instance)
        await self._notify()
        return instance

    async def _spawn(self, instance: Instance) -> None:
        engine = self._engines[instance.spec.engine]
        handle = await engine.spawn(instance.spec, instance.placement)
        instance.handle = handle
        try:
            async with asyncio.timeout(self._load_timeout):
                while not await engine.health(handle):
                    await asyncio.sleep(self._health_interval)
            measured = await self._measure(instance)
        except BaseException:
            await engine.stop(handle)
            raise
        if measured is not None:
            instance.measured_mb = measured
            instance.reserved_mb = measured

    async def _stop(self, instance: Instance) -> None:
        if self._instances.get(instance.key) is not instance:
            return
        instance.state = State.STOPPING
        try:
            if instance.handle is not None:
                await self._engines[instance.spec.engine].stop(instance.handle)
        finally:
            if self._instances.get(instance.key) is instance:
                del self._instances[instance.key]
            self._on_event("unloaded", instance)
            await self._notify()

    async def _wait_for_change(self, deadline: float) -> None:
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise QueueFullError(
                "Timed out waiting for a busy model to finish.", retry_after=5
            )
        async with self._changed:
            try:
                await asyncio.wait_for(self._changed.wait(), remaining)
            except TimeoutError:
                raise QueueFullError(
                    "Timed out waiting for a busy model to finish.",
                    retry_after=5,
                ) from None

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


def _gb(mb: int) -> str:
    return f"{mb / 1024:.1f} GB"
