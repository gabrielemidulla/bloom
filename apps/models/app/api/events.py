"""The event stream."""

import asyncio
from collections.abc import AsyncIterator

import fastapi
from fastapi import responses

from app import events
from app.api import deps

router = fastapi.APIRouter(tags=["events"])
# A comment line now and then keeps proxies from closing an idle stream.
_KEEPALIVE = 15


@router.get(
    "/events",
    response_class=responses.StreamingResponse,
    responses={
        200: {
            "description": "Server-sent events, one `Event` per message.",
            "content": {
                "text/event-stream": {
                    "schema": events.Event.model_json_schema()
                }
            },
        }
    },
)
async def stream_events(
    request: fastapi.Request, rt: deps.Runtime
) -> responses.StreamingResponse:
    """Streams download progress, loads and unloads, and role changes."""

    async def stream() -> AsyncIterator[str]:
        async with rt.bus.subscribe() as queue:
            yield ": connected\n\n"
            while not await request.is_disconnected():
                try:
                    event = await asyncio.wait_for(queue.get(), _KEEPALIVE)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                data = event.model_dump_json()
                yield f"event: {event.type}\ndata: {data}\n\n"

    return responses.StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
