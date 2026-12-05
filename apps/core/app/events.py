"""In-process fan-out of events to the dashboards listening on `/events`."""

import asyncio
from collections.abc import Iterator
import contextlib
import dataclasses
import logging
import uuid

from app import schemas

_logger = logging.getLogger(__name__)

# A listener this far behind is dropped; its browser reconnects.
_QUEUE_SIZE = 256


@dataclasses.dataclass(frozen=True)
class _Delivery:
    event: schemas.Event
    user_id: uuid.UUID | None


class Broker:
    """Delivers events to every listener, from any thread."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        """Creates a broker.

        Args:
            loop: The event loop the listeners run on.
        """
        self._loop = loop
        self._listeners: dict[asyncio.Queue[schemas.Event], uuid.UUID] = {}

    def publish(
        self, event: schemas.Event, user_id: uuid.UUID | None = None
    ) -> None:
        """Sends an event to the listeners.

        Args:
            event: The event.
            user_id: Send it to this user's listeners only.
        """
        delivery = _Delivery(event, user_id)
        self._loop.call_soon_threadsafe(self._deliver, delivery)

    def _deliver(self, delivery: _Delivery) -> None:
        for queue, listener in list(self._listeners.items()):
            if delivery.user_id not in (None, listener):
                continue
            try:
                queue.put_nowait(delivery.event)
            except asyncio.QueueFull:
                _logger.warning("Dropping an events listener that fell behind")
                queue.shutdown(immediate=True)
                del self._listeners[queue]

    @contextlib.contextmanager
    def listen(
        self, user_id: uuid.UUID
    ) -> Iterator[asyncio.Queue[schemas.Event]]:
        """Registers a listener for as long as the context is open.

        Args:
            user_id: The user listening.

        Yields:
            The queue the events arrive on. It is shut down if the listener
            falls too far behind.
        """
        queue: asyncio.Queue[schemas.Event] = asyncio.Queue(_QUEUE_SIZE)
        self._listeners[queue] = user_id
        try:
            yield queue
        finally:
            self._listeners.pop(queue, None)
