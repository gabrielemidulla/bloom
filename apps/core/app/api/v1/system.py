"""About the instance, and the stream of events dashboards listen to."""

import asyncio
from collections.abc import AsyncIterable
from typing import Annotated

import fastapi
from fastapi import sse
import httpx

from app import deps
from app import models
from app import schemas

router = fastapi.APIRouter(tags=["system"])


@router.get(
    "/system/info",
    openapi_extra=deps.tool(
        "read", "Looks at this Bloom's version and how it keeps modules apart."
    ),
)
async def get_system_info(
    request: fastapi.Request,
    _: Annotated[models.User, deps.require("settings:read")],
    settings: deps.Settings,
    models_client: deps.ModelsClient,
    module_supervisor: deps.Supervisor,
) -> schemas.SystemInfo:
    """Describes this Bloom instance, and how it sandboxes modules."""
    try:
        await models_client.get("/hardware", timeout=2.0)
        models_reachable = True
    except httpx.TransportError:
        models_reachable = False
    return schemas.SystemInfo(
        name=settings.instance_name,
        version=request.app.version,
        public_url=settings.public_url or None,
        models_reachable=models_reachable,
        sandbox=module_supervisor.sandbox.info,
    )


@router.get("/events", response_class=sse.EventSourceResponse)
async def stream_events(
    user: deps.CurrentUser, broker: deps.Broker
) -> AsyncIterable[schemas.Event]:
    """Streams events as Server-Sent Events, named by their `type`.

    The stream ends if the listener falls too far behind; reconnect, and
    refetch what you show.
    """
    with broker.listen(user.id) as queue:
        while True:
            try:
                event = await queue.get()
            except asyncio.QueueShutDown:
                return
            yield sse.ServerSentEvent(event=event.type, data=event)
