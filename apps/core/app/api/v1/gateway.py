"""Gateways to the model manager: its management API and inference.

The management endpoints mirror the model manager's own (operation id
`models_<its operation id>`, schemas from `manager_schemas`): anyone signed
in may read, admins may change. Its events (`download.*`, `instance.*`,
`role.*`) reach dashboards through `GET /events` unchanged.

Inference is OpenAI-compatible and passes through unchanged, streaming:
use an OpenAI client with base URL `/api/v1/inference/v1`.
"""

import http
import json
from typing import Annotated

import fastapi
from fastapi import concurrency

from app import deps
from app import forwarding
from app import manager_schemas as ms
from app import model_manager
from app import models
from app import problems
from app.api.v1 import module_api

router = fastapi.APIRouter()
models_router = fastapi.APIRouter(prefix="/models", tags=["models"])

Reader = Annotated[models.User, deps.require("models:read")]
Manager = Annotated[models.User, deps.require("models:manage")]
# Picking the model behind a role chooses it for everyone: that needs
# `models:choose` on top of `models:manage`. Unbinding needs only
# `models:manage`, so a choice can always be undone.
Chooser = Annotated[models.User, deps.require("models:choose")]


@models_router.get("/catalog", openapi_extra=deps.tool("read"))
async def models_get_catalog(
    _: Reader, client: deps.ModelsClient
) -> ms.CatalogOut:
    """Returns the model catalog and which variants are downloaded."""
    return await model_manager.call(client, "GET", "/catalog")


@models_router.get("/hardware", openapi_extra=deps.tool("read"))
async def models_get_hardware(
    _: Reader, client: deps.ModelsClient
) -> ms.Hardware:
    """Returns what this machine offers to models."""
    return await model_manager.call(client, "GET", "/hardware")


@models_router.post("/plan")
async def models_plan_slots(
    body: ms.PlanIn, _: Reader, client: deps.ModelsClient
) -> ms.PlanOut:
    """Says how slots would resolve on this machine, as a dry run."""
    return await model_manager.call(client, "POST", "/plan", body)


@models_router.get("/downloads", openapi_extra=deps.tool("read"))
async def models_list_downloads(
    _: Reader, client: deps.ModelsClient
) -> list[ms.Download]:
    """Lists downloads, running and finished."""
    return await model_manager.call(client, "GET", "/downloads")


@models_router.post(
    "/downloads",
    status_code=http.HTTPStatus.ACCEPTED,
    openapi_extra=deps.tool("write"),
)
async def models_create_download(
    body: ms.DownloadIn, _: Manager, client: deps.ModelsClient
) -> ms.Download:
    """Starts downloading a variant; progress arrives as events."""
    return await model_manager.call(client, "POST", "/downloads", body)


@models_router.delete(
    "/downloads/{download_id}", openapi_extra=deps.tool("write")
)
async def models_cancel_download(
    download_id: str, _: Manager, client: deps.ModelsClient
) -> ms.Download:
    """Cancels a download."""
    return await model_manager.call(
        client, "DELETE", f"/downloads/{download_id}"
    )


@models_router.get("/roles", openapi_extra=deps.tool("read"))
async def models_list_roles(
    _: Reader, client: deps.ModelsClient
) -> list[ms.RoleOut]:
    """Lists bound roles and every system role, bound or not."""
    return await model_manager.call(client, "GET", "/roles")


@models_router.put("/roles/{role}", openapi_extra=deps.tool("write"))
async def models_put_role(
    role: str,
    body: ms.RoleIn,
    _: Manager,
    # Last, so that it is the permission documented and named for the tool.
    __: Chooser,
    client: deps.ModelsClient,
) -> ms.RoleOut:
    """Binds a role to a model, a variant or an external server.

    Needs `models:choose` as well as `models:manage`.
    """
    return await model_manager.call(client, "PUT", f"/roles/{role}", body)


@models_router.delete(
    "/roles/{role}",
    status_code=http.HTTPStatus.NO_CONTENT,
    openapi_extra=deps.tool("write"),
)
async def models_delete_role(
    role: str, _: Manager, client: deps.ModelsClient
) -> None:
    """Unbinds a role, so Bloom chooses its model again."""
    await model_manager.call(client, "DELETE", f"/roles/{role}")


@models_router.get("/loaded", openapi_extra=deps.tool("read"))
async def models_list_loaded(
    _: Reader, client: deps.ModelsClient
) -> list[ms.Loaded]:
    """Lists loaded and loading instances."""
    return await model_manager.call(client, "GET", "/loaded")


@models_router.post(
    "/loaded/{instance_id}/unload",
    status_code=http.HTTPStatus.NO_CONTENT,
    openapi_extra=deps.tool("write"),
)
async def models_unload_instance(
    instance_id: str, _: Manager, client: deps.ModelsClient
) -> None:
    """Unloads an instance now."""
    await model_manager.call(client, "POST", f"/loaded/{instance_id}/unload")


@models_router.post(
    "/loaded/{instance_id}/pin", openapi_extra=deps.tool("write")
)
async def models_pin_instance(
    instance_id: str,
    body: ms.PinIn,
    _: Manager,
    client: deps.ModelsClient,
) -> ms.Loaded:
    """Pins an instance, which is then never unloaded on its own."""
    return await model_manager.call(
        client, "POST", f"/loaded/{instance_id}/pin", body
    )


@models_router.get("/storage", openapi_extra=deps.tool("read"))
async def models_get_storage(
    _: Reader, client: deps.ModelsClient
) -> ms.StorageOut:
    """Returns the disk usage of the model store."""
    return await model_manager.call(client, "GET", "/storage")


@models_router.post("/storage/reclaim", openapi_extra=deps.tool("destructive"))
async def models_reclaim_storage(
    _: Manager, client: deps.ModelsClient
) -> ms.ReclaimOut:
    """Deletes variants no role uses, and partial downloads."""
    return await model_manager.call(client, "POST", "/storage/reclaim")


@models_router.delete(
    "/storage/{variant_id}", openapi_extra=deps.tool("destructive")
)
async def models_delete_stored_variant(
    variant_id: str, _: Manager, client: deps.ModelsClient
) -> ms.ReclaimOut:
    """Deletes one downloaded or partial model, unless a role uses it."""
    return await model_manager.call(client, "DELETE", f"/storage/{variant_id}")


router.include_router(models_router)


async def _module_body(
    request: fastapi.Request, module_id: str, slots: set[str]
) -> dict[str, object]:
    """Rewrites a module's request so that `model` names its role.

    A module names its slots, e.g. `"writer"`; the model manager knows the
    role, `"<module>.writer"`.

    Returns:
        Keyword arguments for `httpx.AsyncClient.build_request`: the new
        body, as JSON or multipart.

    Raises:
        problems.ApiError: The body names no slot the module declared.
    """
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        fields: dict[str, str] = {}
        files = []
        for key, value in form.multi_items():
            if isinstance(value, str):
                fields[key] = value
            else:
                files.append(
                    (
                        key,
                        (
                            value.filename,
                            await value.read(),
                            value.content_type,
                        ),
                    )
                )
        slot = fields.get("model", "")
        body: dict[str, object] = {"data": fields, "files": files}
    else:
        try:
            payload = json.loads(await request.body())
        except ValueError as e:
            raise problems.ApiError(
                http.HTTPStatus.BAD_REQUEST,
                "invalid_json",
                "The request body must be JSON or multipart form data.",
            ) from e
        if not isinstance(payload, dict):
            payload = {}
        slot = str(payload.get("model", ""))
        body = {"json": payload}
        fields = payload
    if slot not in slots:
        raise problems.ApiError(
            http.HTTPStatus.BAD_REQUEST,
            "unknown_slot",
            f"model must be one of the module's slots "
            f"({', '.join(sorted(slots))}), not {slot!r}. Declare slots in "
            "[[tool.bloom.models]].",
        )
    fields["model"] = model_manager.role(module_id, slot)
    return body


@router.api_route(
    "/inference/v1/{path:path}",
    methods=["GET", "POST"],
    include_in_schema=False,
)
async def inference_gateway(
    path: str,
    request: fastapi.Request,
    session: deps.DbSession,
    module_supervisor: deps.Supervisor,
    module_registry: deps.Registry,
    models_client: deps.ModelsClient,
) -> fastapi.Response:
    """Forwards OpenAI-compatible requests to the model manager.

    Callers are signed-in users, who name roles as `model`, or modules, by
    their token, who name their slots.
    """
    module_id = deps.calling_module(request, module_supervisor)
    headers = forwarding.request_headers(request, body_rewritten=True)
    if module_id is None:
        user_session = await concurrency.run_in_threadpool(
            deps.find_session, request, session
        )
        if user_session is None:
            raise deps.not_signed_in()
        headers = forwarding.request_headers(request)
        body: dict[str, object] = {"content": request.stream()}
    else:
        module_api.require_permission(module_registry, module_id, "models")
        module = module_registry.get(module_id)
        assert module is not None and module.manifest is not None
        slots = {slot.slot for slot in module.manifest.bloom.models}
        body = await _module_body(request, module_id, slots)
    upstream = models_client.build_request(
        request.method,
        f"/v1/{path}",
        params=request.query_params.multi_items(),
        headers=headers,
        **body,
    )
    return await forwarding.send(
        models_client, upstream, model_manager.UNREACHABLE
    )
