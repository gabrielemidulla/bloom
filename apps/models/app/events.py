"""In-process event bus behind `GET /events` (server-sent events)."""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import datetime
from typing import Any, Literal

import pydantic

EventType = Literal[
    "download.progress",
    "download.completed",
    "download.failed",
    "download.cancelled",
    "instance.loading",
    "instance.loaded",
    "instance.failed",
    "instance.unloaded",
    "instance.pinned",
    "role.updated",
    "role.deleted",
]


class Event(pydantic.BaseModel):
    """One event, sent as `event: <type>` with this object as `data`.

    Attributes:
        type: What happened.
        at: When it happened.
        data: The download, instance or role it is about, as returned by the
            matching endpoint.
    """

    type: EventType
    at: datetime.datetime
    data: dict[str, Any]


class Bus:
    """Fans events out to every subscriber.

    A subscriber that falls behind loses events rather than slowing the
    publisher down; clients re-read state when they reconnect anyway.
    """

    def __init__(self, backlog: int = 256) -> None:
        self._backlog = backlog
        self._queues: set[asyncio.Queue[Event]] = set()

    def publish(self, kind: EventType, data: pydantic.BaseModel) -> None:
        """Sends an event to every subscriber."""
        event = Event(
            type=kind,
            at=datetime.datetime.now(datetime.UTC),
            data=data.model_dump(mode="json"),
        )
        for queue in self._queues:
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[Event]]:
        """Yields a queue receiving every event until the block exits."""
        queue: asyncio.Queue[Event] = asyncio.Queue(self._backlog)
        self._queues.add(queue)
        try:
            yield queue
        finally:
            self._queues.discard(queue)
