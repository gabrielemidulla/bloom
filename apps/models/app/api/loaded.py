"""Runtime endpoints: what is loaded, unloading and pinning."""

import fastapi

from app import problems
from app import scheduler
from app import schemas
from app.api import deps

router = fastapi.APIRouter(prefix="/loaded", tags=["loaded"])


@router.get("")
def list_loaded(rt: deps.Runtime) -> list[schemas.Loaded]:
    """Lists loaded and loading instances with their memory."""
    return [rt.view(instance) for instance in rt.scheduler.instances()]


@router.post(
    "/{instance_id}/unload",
    status_code=fastapi.status.HTTP_204_NO_CONTENT,
    responses=problems.responses(404, 409),
)
async def unload_instance(instance_id: str, rt: deps.Runtime) -> None:
    """Unloads an idle instance now; it loads again on the next request.

    A chat model that saves its conversation when it stops does not, and
    deletes its last save: the next load starts afresh.
    """
    try:
        await rt.scheduler.unload(instance_id)
    except scheduler.NotLoadedError as error:
        raise _not_loaded(error) from None
    except scheduler.BusyError as error:
        raise problems.ProblemError(
            409, "instance_busy", "Instance busy", str(error)
        ) from None


@router.post("/{instance_id}/pin", responses=problems.responses(404))
async def pin_instance(
    instance_id: str, body: schemas.PinIn, rt: deps.Runtime
) -> schemas.Loaded:
    """Pins (or, with `{"pinned": false}`, unpins) an instance.

    A pinned instance is never unloaded automatically. Pins last until the
    instance is unloaded.
    """
    try:
        instance = rt.scheduler.pin(instance_id, body.pinned)
    except scheduler.NotLoadedError as error:
        raise _not_loaded(error) from None
    out = rt.view(instance)
    rt.bus.publish("instance.pinned", out)
    return out


def _not_loaded(error: Exception) -> problems.ProblemError:
    return problems.ProblemError(
        404, "instance_not_found", "Not loaded", f"{error} See GET /loaded."
    )
