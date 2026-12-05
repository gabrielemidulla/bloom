"""Tests of the event bus and its server-sent events endpoint."""

import asyncio
import dataclasses
import json

import pydantic
import pytest

from app import events
from app.api import events as events_api


class _Role(pydantic.BaseModel):
    role: str


@dataclasses.dataclass
class _Request:
    disconnected: bool = False

    async def is_disconnected(self) -> bool:
        return self.disconnected


@dataclasses.dataclass
class _Runtime:
    bus: events.Bus


async def test_bus_fans_out_to_every_subscriber() -> None:
    bus = events.Bus()

    async with bus.subscribe() as first, bus.subscribe() as second:
        bus.publish("role.updated", _Role(role="a.b"))
        got = [first.get_nowait(), second.get_nowait()]
    bus.publish("role.deleted", _Role(role="a.b"))

    assert [e.data for e in got] == [{"role": "a.b"}] * 2
    assert first.empty()


async def test_slow_subscriber_loses_events_without_blocking() -> None:
    bus = events.Bus(backlog=1)

    async with bus.subscribe() as queue:
        bus.publish("role.updated", _Role(role="a.one"))
        bus.publish("role.updated", _Role(role="a.two"))

        assert queue.qsize() == 1


async def test_stream_sends_events_and_keepalives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(events_api, "_KEEPALIVE", 0.01)
    bus = events.Bus()
    request = _Request()
    response = await events_api.stream_events(request, _Runtime(bus))
    body = response.body_iterator

    connected = await anext(body)
    bus.publish("role.updated", _Role(role="a.b"))
    event = await anext(body)
    keepalive = await anext(body)
    request.disconnected = True
    rest = [chunk async for chunk in body]

    assert response.media_type == "text/event-stream"
    assert connected == ": connected\n\n"
    kind, data = event.strip().split("\n")
    assert kind == "event: role.updated"
    assert json.loads(data.removeprefix("data: "))["data"] == {"role": "a.b"}
    assert keepalive == ": keepalive\n\n"
    assert rest in ([], [": keepalive\n\n"])
    await asyncio.sleep(0)
