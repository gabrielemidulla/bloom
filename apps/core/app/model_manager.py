"""Calls to the model manager: its API for the dashboard, and module plans."""

import asyncio
import http
from typing import Any

import httpx
import pydantic

from app import manager_schemas
from app import manifest
from app import problems
from app import registry
from app import schemas
from app import supervisor

UNREACHABLE = (
    "The model manager is not reachable. Check that the models service is "
    "running and that BLOOM_MODELS_URL points to it."
)


def role(module_id: str, slot: str) -> str:
    """Returns the model manager role of a module's slot."""
    return f"{module_id}.{slot}"


def _problem(response: httpx.Response, method: str, path: str) -> Exception:
    """Turns a refusal of the model manager into core's problem.

    Its problems reach the caller with their status and code unchanged;
    only a refused token, which is core's configuration rather than the
    caller's fault, becomes a 502.
    """
    if response.status_code == http.HTTPStatus.UNAUTHORIZED:
        return problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY,
            "models_unauthorized",
            "The model manager refused core's token. Set the same "
            "BLOOM_MODELS_TOKEN for core and the models service.",
        )
    try:
        body = response.json()
        errors = [
            problems.FieldError.model_validate(error)
            for error in body.get("errors") or []
        ]
        headers = {
            key: response.headers[key]
            for key in ("retry-after",)
            if key in response.headers
        }
        return problems.ApiError(
            response.status_code,
            body["code"],
            body["detail"],
            headers=headers or None,
            errors=errors or None,
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY,
            "models_error",
            f"The model manager failed {method} {path} with status "
            f"{response.status_code}.",
        )


async def call(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    body: pydantic.BaseModel | None = None,
) -> Any:
    """Calls the model manager's API.

    Args:
        client: A client for the model manager, which sends core's token.
        method: HTTP method.
        path: Path on the model manager, e.g. `/roles/chat.default`.
        body: The request body, if any; only fields set are sent.

    Returns:
        The decoded JSON response, or None if it has no body.

    Raises:
        problems.ApiError: The model manager is unreachable or refused the
            request; its own problems keep their status and code.
    """
    json = None if body is None else manager_schemas.body(body)
    try:
        response = await client.request(method, path, json=json)
    except httpx.TransportError as e:
        raise problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY, "models_unreachable", UNREACHABLE
        ) from e
    if not response.is_success:
        raise _problem(response, method, path)
    return response.json() if response.content else None


async def picture(client: httpx.AsyncClient, path: str) -> bytes:
    """Gets a picture the model manager serves, as `call` gets JSON.

    Raises:
        problems.ApiError: As `call` does.
    """
    try:
        response = await client.get(path)
    except httpx.TransportError as e:
        raise problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY, "models_unreachable", UNREACHABLE
        ) from e
    if not response.is_success:
        raise _problem(response, "GET", path)
    return response.content


def _slot_plan(
    slot: manifest.ModelSlot,
    found: manager_schemas.SlotPlan,
    models: dict[str, manager_schemas.Model],
    bound: dict[str, list[str]],
) -> schemas.ModuleSlotPlan:
    model = models.get(found.model or "")
    # A worker's model is described by the worker, as it was offered.
    remote = found.remote
    if found.status != "ok":
        status = "unsatisfied"
    elif not found.downloaded:
        status = "download"
    else:
        status = "ready"
    return schemas.ModuleSlotPlan(
        slot=slot.slot,
        role=found.role,
        capability=slot.capability,
        required=slot.required,
        status=status,
        source=found.source,
        model=found.model,
        model_name=model.name if model else remote.name if remote else None,
        variant=found.variant,
        remote=found.remote,
        device=found.device,
        memory_mb=found.memory_mb,
        context=found.context,
        download_bytes=found.download_bytes,
        license=found.license,
        shared_with=[
            other
            for other in bound.get(found.variant or "", [])
            if other != found.role
        ],
        image=model.image if model else remote.image if remote else None,
        reason=found.reason,
    )


async def plan(
    client: httpx.AsyncClient, module: manifest.Manifest
) -> schemas.ModulePlan:
    """Asks the model manager how it would serve a module's model slots.

    Args:
        client: A client for the model manager.
        module: The module's manifest.

    Returns:
        The plan, a dry run; enableable if the module declares no slots.

    Raises:
        problems.ApiError: The model manager is unreachable or failed.
    """
    slots = module.bloom.models
    if not slots:
        return schemas.ModulePlan(
            can_enable=True, download_bytes=0, disk_free_bytes=None, slots=[]
        )
    request = manager_schemas.PlanIn(
        slots=[
            manager_schemas.SlotIn(
                role=role(module.id, slot.slot),
                capability=slot.capability,
                features=slot.features,
                required=slot.required,
                local_only=slot.local_only,
                tiers=slot.tiers,
            )
            for slot in slots
        ]
    )
    planned, catalog, roles, storage = await asyncio.gather(
        call(client, "POST", "/plan", request),
        call(client, "GET", "/catalog"),
        call(client, "GET", "/roles"),
        call(client, "GET", "/storage"),
    )
    result = manager_schemas.PlanOut.model_validate(planned)
    models = {
        model.id: model
        for model in manager_schemas.CatalogOut.model_validate(catalog).models
    }
    bound: dict[str, list[str]] = {}
    for found in pydantic.TypeAdapter(
        list[manager_schemas.RoleOut]
    ).validate_python(roles):
        if found.binding is not None and found.binding.variant is not None:
            bound.setdefault(found.binding.variant, []).append(found.role)
    return schemas.ModulePlan(
        can_enable=result.satisfied,
        download_bytes=result.download_bytes,
        disk_free_bytes=manager_schemas.StorageOut.model_validate(
            storage
        ).disk_free_bytes,
        slots=[
            _slot_plan(slot, found, models, bound)
            for slot, found in zip(slots, result.slots, strict=True)
        ],
    )


async def fetch(
    client: httpx.AsyncClient,
    module_supervisor: supervisor.Supervisor,
    module: registry.Installed,
    module_plan: schemas.ModulePlan,
) -> None:
    """Binds the roles a plan chose and downloads what they lack.

    Roles already bound, by an admin or an earlier enable, are left as they
    are; every module role needs a binding of its own, as the model manager
    answers unbound roles with `role_not_bound`. Until the downloads of its
    required slots complete, the module is `downloading` and does not start.

    Args:
        client: A client for the model manager.
        module_supervisor: The supervisor, told what the module waits for.
        module: The module.
        module_plan: A plan from `plan` that can be enabled.

    Raises:
        problems.ApiError: The model manager is unreachable or failed.
    """
    # Registered first: a download may complete before its request returns.
    module_supervisor.wait_for_downloads(
        module,
        {
            slot.variant
            for slot in module_plan.slots
            if slot.required and slot.status == "download" and slot.variant
        },
    )
    await _drop_cloud(client, module, module_plan)
    for slot in module_plan.slots:
        if slot.status == "unsatisfied" or slot.variant is None:
            continue
        if slot.source in ("tier", "default"):
            await call(
                client,
                "PUT",
                f"/roles/{slot.role}",
                manager_schemas.RoleIn(variant=slot.variant, origin="auto"),
            )
        if slot.status == "download":
            download = manager_schemas.Download.model_validate(
                await call(
                    client,
                    "POST",
                    "/downloads",
                    manager_schemas.DownloadIn(variant=slot.variant),
                )
            )
            if download.status == "running":
                module_supervisor.download_progressed(download)
            else:
                module_supervisor.download_finished(download)


async def _drop_cloud(
    client: httpx.AsyncClient,
    module: registry.Installed,
    module_plan: schemas.ModulePlan,
) -> None:
    """Unbinds cloud models from slots that became `local_only`.

    Resolution ignores such a binding: a slot with a local model that fits
    is bound to it like any other; one without stays unbound rather than
    keep a cloud model that the model manager would refuse anyway.
    """
    assert module.manifest is not None
    kept = {
        slot.slot for slot in module.manifest.bloom.models if slot.local_only
    }
    stale = {
        slot.role
        for slot in module_plan.slots
        if slot.slot in kept and slot.status == "unsatisfied"
    }
    if not stale:
        return
    roles = pydantic.TypeAdapter(list[manager_schemas.RoleOut]).validate_python(
        await call(client, "GET", "/roles")
    )
    for found in roles:
        if found.role in stale and found.binding and found.binding.remote:
            await call(client, "DELETE", f"/roles/{found.role}")
