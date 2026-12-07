"""What a running module may call with its token, besides inference."""

import asyncio
import http
from typing import Annotated, Any

import fastapi
from fastapi import concurrency
import pydantic

from app import deps
from app import manager_schemas as ms
from app import model_manager
from app import problems
from app import registry
from app import schemas
from app.api.v1 import modules

router = fastapi.APIRouter(prefix="/module", tags=["module"])

# How often a held `stay_busy` call checks that the module still holds it.
_BUSY_CHECK_SECONDS = 1.0


def require_permission(
    module_registry: registry.Registry, module_id: str, permission: str
) -> None:
    """Checks that a module's manifest asks for a permission.

    Raises:
        problems.ApiError: It does not.
    """
    module = module_registry.get(module_id)
    if module is None or module.manifest is None:
        granted = []
    else:
        granted = module.manifest.bloom.permissions
    if permission not in granted:
        raise problems.ApiError(
            http.HTTPStatus.FORBIDDEN,
            "permission_missing",
            f"The module needs the {permission!r} permission for this. Add "
            f"it to permissions in [tool.bloom].",
        )


@router.get("/settings")
async def get_own_settings(
    module_id: deps.CallingModule, session: deps.DbSession
) -> dict[str, Any]:
    """Returns the calling module's stored settings."""
    return await concurrency.run_in_threadpool(
        modules.stored_settings, session, module_id
    )


@router.put("/settings")
async def update_own_settings(
    module_id: deps.CallingModule,
    values: Annotated[dict[str, Any], fastapi.Body()],
    session: deps.DbSession,
) -> dict[str, Any]:
    """Replaces the calling module's settings; the module validates them."""
    await concurrency.run_in_threadpool(
        modules.store_settings, session, module_id, values
    )
    return values


@router.post("/busy", status_code=http.HTTPStatus.NO_CONTENT)
async def stay_busy(
    request: fastapi.Request, module_id: deps.CallingModule
) -> None:
    """Keeps the calling module running while it holds this call open.

    For work in the background (`app.busy()` in the SDK): the module's open
    calls to core count as use, so it is not stopped as idle. Answers only
    once the module hangs up. Core still stops a module an hour past its
    idle timeout after a person last used it.
    """
    del module_id  # Only a module may hold it; the middleware counts it.
    while not await request.is_disconnected():
        await asyncio.sleep(_BUSY_CHECK_SECONDS)


@router.get("/models")
async def get_own_model_plan(
    module_id: deps.CallingModule,
    module_registry: deps.Registry,
    models_client: deps.ModelsClient,
) -> schemas.ModulePlan:
    """Says which model serves each of the calling module's slots.

    With each slot's context window, so that the module can size what it
    sends to the model.
    """
    require_permission(module_registry, module_id, "models")
    module = module_registry.get(module_id)
    assert module is not None and module.manifest is not None
    return await model_manager.plan(models_client, module.manifest)


@router.get("/models/{slot}/loras")
async def list_own_slot_loras(
    slot: Annotated[str, fastapi.Path(max_length=64)],
    module_id: deps.CallingModule,
    module_registry: deps.Registry,
    models_client: deps.ModelsClient,
) -> schemas.ModuleLoras:
    """Lists the library's LoRAs that the model of a slot can draw with.

    The library is the admin's to fill, in Models › Find; a module only
    offers what is there, so a person picks a LoRA by name and never
    types a path. A slot bound to a worker's model draws with the
    worker's library, which the worker's admin fills.
    """
    require_permission(module_registry, module_id, "models")
    module = module_registry.get(module_id)
    assert module is not None and module.manifest is not None
    plan, catalog, settings = await asyncio.gather(
        model_manager.plan(models_client, module.manifest),
        model_manager.call(models_client, "GET", "/catalog"),
        model_manager.call(models_client, "GET", "/library/settings"),
    )
    served = next((s for s in plan.slots if s.slot == slot), None)
    remote = served.remote if served else None
    family = remote.family if remote else None
    if remote is None:
        family = next(
            (
                model.family
                for model in ms.CatalogOut.model_validate(catalog).models
                if served and model.id == served.model
            ),
            None,
        )
    found = next(
        (
            each
            for each in ms.LibrarySettingsOut.model_validate(settings).families
            if each.id == family
        ),
        None,
    )
    if found is None:
        return schemas.ModuleLoras(
            family=None,
            family_name=None,
            supported=False,
            why_not="No image model with a known family serves this slot.",
            loras=[],
        )
    entries = await model_manager.call(
        models_client,
        "GET",
        f"/providers/{remote.provider}/library/entries"
        if remote
        else "/library/entries",
    )
    return schemas.ModuleLoras(
        family=found.id,
        family_name=found.name,
        supported=found.loras,
        why_not=found.why_not,
        loras=[
            schemas.ModuleLora(
                id=entry.id,
                name=entry.name,
                trained_words=entry.trained_words,
                covers=list(entry.covers),
            )
            for entry in pydantic.TypeAdapter(
                list[ms.LibraryEntryOut]
            ).validate_python(entries)
            if found.loras and entry.family == found.id
        ],
    )


@router.post("/events", status_code=http.HTTPStatus.NO_CONTENT)
def publish_event(
    body: schemas.ModuleEvent,
    module_id: deps.CallingModule,
    module_registry: deps.Registry,
    broker: deps.Broker,
) -> None:
    """Pushes an event from the calling module to dashboards."""
    require_permission(module_registry, module_id, "events")
    broker.publish(
        schemas.Event(
            type="module.event",
            data={"module": module_id, "name": body.name, "data": body.data},
        ),
        user_id=body.user_id,
    )


@router.post("/items/changed", status_code=http.HTTPStatus.NO_CONTENT)
def announce_items_changed(
    body: schemas.ItemsChanged,
    module_id: deps.CallingModule,
    module_registry: deps.Registry,
    broker: deps.Broker,
) -> None:
    """Tells dashboards that the calling module's items changed."""
    module = module_registry.get(module_id)
    ui = module.manifest.bloom.ui if module and module.manifest else None
    if ui is None or ui.items is None:
        raise problems.ApiError(
            http.HTTPStatus.FORBIDDEN,
            "no_items",
            "The module lists no items. Declare them with items under "
            "[tool.bloom.ui].",
        )
    broker.publish(
        schemas.Event(type="module.items_changed", data={"module": module_id}),
        user_id=body.user_id,
    )
