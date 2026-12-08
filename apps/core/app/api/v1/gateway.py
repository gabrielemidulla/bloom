"""Gateways to the model manager: its management API and inference.

The management endpoints mirror the model manager's own (operation id
`models_<its operation id>`, schemas from `manager_schemas`): anyone signed
in may read, admins may change. Its events (`download.*`, `instance.*`,
`role.*`) reach dashboards through `GET /events` unchanged.

Inference is OpenAI-compatible and passes through unchanged, streaming:
use an OpenAI client with base URL `/api/v1/inference/v1`. Which model
needed the memory another loads again for is named only to callers who may
see the models: a user with `models:read`, or a module serving one with
their delegation.
"""

import http
import json
from typing import Annotated, Any
from urllib import parse

import fastapi
from fastapi import concurrency
import pydantic
from sqlalchemy import orm

from app import delegations
from app import deps
from app import forwarding
from app import manager_schemas as ms
from app import model_manager
from app import models
from app import problems
from app import registry
from app import schemas
from app import tools
from app.api.v1 import module_api

router = fastapi.APIRouter()
models_router = fastapi.APIRouter(prefix="/models", tags=["models"])

Reader = Annotated[models.User, deps.require("models:read")]
Manager = Annotated[models.User, deps.require("models:manage")]
# Picking the model behind a role chooses it for everyone: that needs
# `models:choose` on top of `models:manage`. Unbinding needs only
# `models:manage`, so a choice can always be undone.
Chooser = Annotated[models.User, deps.require("models:choose")]


@models_router.get(
    "/catalog",
    openapi_extra=deps.tool(
        "read",
        "Looks through the models Bloom offers, and which are downloaded.",
    ),
)
async def models_get_catalog(
    _: Reader, client: deps.ModelsClient
) -> ms.CatalogOut:
    """Returns the model catalog and which variants are downloaded."""
    return await model_manager.call(client, "GET", "/catalog")


@models_router.get(
    "/hardware",
    openapi_extra=deps.tool(
        "read", "Looks at this machine's processor, memory and graphics card."
    ),
)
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


@models_router.get(
    "/downloads",
    openapi_extra=deps.tool(
        "read", "Looks at the models being downloaded, and those done."
    ),
)
async def models_list_downloads(
    _: Reader, client: deps.ModelsClient
) -> list[ms.Download]:
    """Lists downloads, running and finished."""
    return await model_manager.call(client, "GET", "/downloads")


@models_router.post(
    "/downloads",
    status_code=http.HTTPStatus.ACCEPTED,
    openapi_extra=deps.tool("write", "Downloads a model to this machine."),
)
async def models_create_download(
    body: ms.DownloadIn, _: Manager, client: deps.ModelsClient
) -> ms.Download:
    """Starts downloading a variant; progress arrives as events."""
    return await model_manager.call(client, "POST", "/downloads", body)


@models_router.delete(
    "/downloads/{download_id}",
    openapi_extra=deps.tool("write", "Stops a model's download."),
)
async def models_cancel_download(
    download_id: str, _: Manager, client: deps.ModelsClient
) -> ms.Download:
    """Cancels a download."""
    return await model_manager.call(
        client, "DELETE", f"/downloads/{download_id}"
    )


@models_router.get(
    "/roles",
    openapi_extra=deps.tool("read", "Looks at which model does each job."),
)
async def models_list_roles(
    _: Reader, client: deps.ModelsClient
) -> list[ms.RoleOut]:
    """Lists bound roles and every system role, bound or not."""
    return await model_manager.call(client, "GET", "/roles")


@models_router.put(
    "/roles/{role}",
    openapi_extra=deps.tool("write", "Chooses the model that does a job."),
)
async def models_put_role(  # noqa: PLR0913 (two permissions to check)
    role: str,
    body: ms.RoleIn,
    _: Manager,
    # Last, so that it is the permission documented and named for the tool.
    __: Chooser,
    client: deps.ModelsClient,
    module_registry: deps.Registry,
    request: fastapi.Request,
    user_session: deps.CurrentSession,
) -> ms.RoleOut:
    """Binds a role to a model, a variant or a cloud provider's model.

    Needs `models:choose` as well as `models:manage`. A module slot that
    is `local_only` is never bound to a cloud provider's model. Binding a
    cloud model for someone, as a tool, always asks them first; an access
    token can do it only that way.
    """
    if body.variant and ":" in body.variant:
        if (
            user_session.kind == "token"
            and deps.ACTING_SESSION not in request.scope
        ):
            raise problems.ApiError(
                http.HTTPStatus.FORBIDDEN,
                "token_not_allowed",
                "An access token binds a cloud model only through the tool "
                "core.models_put_role, which asks you first: what the role "
                "is sent would leave this machine. Or choose it in Bloom.",
            )
        name = _local_only(module_registry, role)
        if name is not None:
            raise problems.ApiError(
                http.HTTPStatus.CONFLICT,
                "slot_local_only",
                f"{name} keeps what it sends this model on this machine "
                "(its slot is local_only), so it cannot use a cloud model. "
                "Choose a downloaded model.",
            )
    return await model_manager.call(client, "PUT", f"/roles/{role}", body)


async def _cloud_risk(
    app: fastapi.FastAPI, args: dict[str, Any]
) -> tuple[str, str] | None:
    """Makes binding a role to a cloud model always ask the person first.

    What the role is sent then leaves this machine and is paid for by the
    provider's account, which is the person's to agree to, whatever their
    grant to the assistant.
    """
    variant = args.get("variant")
    if not isinstance(variant, str) or ":" not in variant:
        return None
    provider_id, _colon, model = variant.partition(":")
    where = "a cloud provider"
    try:
        found = ms.ProviderOut.model_validate(
            await model_manager.call(
                app.state.models_client, "GET", f"/providers/{provider_id}"
            )
        )
        where = f"{found.name} ({found.host})"
    except (problems.ApiError, pydantic.ValidationError):
        pass
    return (
        "destructive",
        f"It binds {args.get('role')} to {model}, a cloud model: what "
        f"{args.get('role')} is sent then goes to {where}, outside this "
        "machine, and is paid for by that account.",
    )


tools.CALL_RISKS["core.models_put_role"] = _cloud_risk


def _local_only(module_registry: registry.Registry, role: str) -> str | None:
    """Returns the module's name if a role is one of its `local_only` slots."""
    module_id, _dot, slot = role.partition(".")
    module = module_registry.get(module_id)
    if module is None or module.manifest is None:
        return None
    declared = module.manifest.bloom.models
    if any(s.slot == slot and s.local_only for s in declared):
        return module.manifest.bloom.name
    return None


@models_router.delete(
    "/roles/{role}",
    status_code=http.HTTPStatus.NO_CONTENT,
    openapi_extra=deps.tool(
        "write", "Lets Bloom choose the model for a job again."
    ),
)
async def models_delete_role(
    role: str, _: Manager, client: deps.ModelsClient
) -> None:
    """Unbinds a role, so Bloom chooses its model again."""
    await model_manager.call(client, "DELETE", f"/roles/{role}")


@models_router.get(
    "/loaded",
    openapi_extra=deps.tool("read", "Looks at which models are in memory."),
)
async def models_list_loaded(
    _: Reader, client: deps.ModelsClient
) -> list[ms.Loaded]:
    """Lists loaded and loading instances."""
    return await model_manager.call(client, "GET", "/loaded")


@models_router.post(
    "/loaded/{instance_id}/unload",
    status_code=http.HTTPStatus.NO_CONTENT,
    openapi_extra=deps.tool("write", "Takes a model out of memory."),
)
async def models_unload_instance(
    instance_id: str, _: Manager, client: deps.ModelsClient
) -> None:
    """Unloads an instance now."""
    await model_manager.call(client, "POST", f"/loaded/{instance_id}/unload")


@models_router.post(
    "/loaded/{instance_id}/pin",
    openapi_extra=deps.tool(
        "write", "Keeps a model in memory, or lets it go when idle again."
    ),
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


@models_router.get(
    "/storage",
    openapi_extra=deps.tool(
        "read", "Looks at how much disk space models take."
    ),
)
async def models_get_storage(
    _: Reader, client: deps.ModelsClient
) -> ms.StorageOut:
    """Returns the disk usage of the model store."""
    return await model_manager.call(client, "GET", "/storage")


@models_router.post(
    "/storage/reclaim",
    openapi_extra=deps.tool(
        "destructive", "Deletes the downloaded models no job uses."
    ),
)
async def models_reclaim_storage(
    _: Manager, client: deps.ModelsClient
) -> ms.ReclaimOut:
    """Deletes variants no role uses, and partial downloads."""
    return await model_manager.call(client, "POST", "/storage/reclaim")


@models_router.delete(
    "/storage/{variant_id}",
    openapi_extra=deps.tool("destructive", "Deletes a downloaded model."),
)
async def models_delete_stored_variant(
    variant_id: str, _: Manager, client: deps.ModelsClient
) -> ms.ReclaimOut:
    """Deletes one downloaded or partial model, unless a role uses it."""
    return await model_manager.call(client, "DELETE", f"/storage/{variant_id}")


@models_router.get(
    "/providers",
    openapi_extra=deps.tool(
        "read", "Looks at the cloud model providers set up."
    ),
)
async def models_list_providers(
    _: Reader, client: deps.ModelsClient
) -> list[ms.ProviderOut]:
    """Lists cloud providers and the models they offer, without keys."""
    return await model_manager.call(client, "GET", "/providers")


@models_router.post("/providers", status_code=http.HTTPStatus.CREATED)
async def models_create_provider(
    body: ms.ProviderIn, _: Manager, client: deps.ModelsClient
) -> ms.ProviderCheck:
    """Adds a cloud provider once it answers with its models.

    Nothing is saved if it cannot be reached or refuses the key. It offers
    no model until some are chosen.
    """
    return await model_manager.call(client, "POST", "/providers", body)


@models_router.get("/providers/{provider_id}")
async def models_get_provider(
    provider_id: str, _: Reader, client: deps.ModelsClient
) -> ms.ProviderOut:
    """Returns a cloud provider and the models it offers."""
    return await model_manager.call(client, "GET", f"/providers/{provider_id}")


@models_router.patch("/providers/{provider_id}")
async def models_update_provider(
    provider_id: str,
    body: ms.ProviderUpdate,
    _: Manager,
    client: deps.ModelsClient,
) -> ms.ProviderOut:
    """Renames a provider, or changes its URL or key once they work."""
    return await model_manager.call(
        client, "PATCH", f"/providers/{provider_id}", body
    )


@models_router.delete(
    "/providers/{provider_id}",
    status_code=http.HTTPStatus.NO_CONTENT,
    openapi_extra=deps.tool(
        "destructive", "Removes a cloud model provider and its key."
    ),
)
async def models_delete_provider(
    provider_id: str,
    _: Manager,
    client: deps.ModelsClient,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> None:
    """Removes a cloud provider and its key.

    Roles bound to its models go back at once to Bloom's choice of a local
    model: an enabled module's slots as when it was enabled, downloading
    what they lack; a system role only if its model is downloaded.
    """
    roles = pydantic.TypeAdapter(list[ms.RoleOut]).validate_python(
        await model_manager.call(client, "GET", "/roles")
    )
    await model_manager.call(client, "DELETE", f"/providers/{provider_id}")
    owners = {
        found.role.partition(".")[0]
        for found in roles
        if not found.system
        and found.binding
        and found.binding.remote
        and found.binding.remote.provider == provider_id
    }
    for module_id in sorted(owners):
        module = module_registry.get(module_id)
        status, _reason = module_supervisor.status(module_id)
        if (
            module is None
            or module.manifest is None
            or status
            in (
                schemas.ModuleStatus.DISABLED,
                schemas.ModuleStatus.BLOCKED,
            )
        ):
            continue
        plan = await model_manager.plan(client, module.manifest)
        if plan.can_enable:
            await model_manager.fetch(client, module_supervisor, module, plan)


@models_router.post("/providers/{provider_id}/test")
async def models_test_provider(
    provider_id: str, _: Manager, client: deps.ModelsClient
) -> ms.ProviderCheck:
    """Asks a provider for its models, which also tests its key."""
    return await model_manager.call(
        client, "POST", f"/providers/{provider_id}/test"
    )


@models_router.put(
    "/providers/{provider_id}/models",
    openapi_extra=deps.tool(
        "write", "Chooses which of a provider's models Bloom may use."
    ),
)
async def models_set_provider_models(
    provider_id: str,
    body: ms.ProviderModelsIn,
    _: Manager,
    client: deps.ModelsClient,
) -> ms.ProviderOut:
    """Chooses which of a provider's models roles may be bound to."""
    return await model_manager.call(
        client, "PUT", f"/providers/{provider_id}/models", body
    )


@models_router.get("/library/search")
async def models_search_library(
    _: Reader,
    client: deps.ModelsClient,
    search: Annotated[ms.LibrarySearch, fastapi.Query()],
) -> ms.LibraryPage:
    """Searches Civitai or Hugging Face for LoRAs or checkpoints to add.

    What the admin's settings leave out is never listed: filters only
    narrow it. Checkpoints are on Civitai only. An order or filter the
    source lacks is refused (`filter_unsupported`), and a `rating` past the
    admin's ceiling (`rating_above_ceiling`).
    """
    given = {
        "source": search.source,
        **search.model_dump(exclude_defaults=True, exclude={"source"}),
    }
    return await model_manager.call(
        client, "GET", f"/library/search?{parse.urlencode(given, doseq=True)}"
    )


@models_router.get("/library/sources/{source}/versions/{version_id}")
async def models_get_library_version(
    source: ms.LibrarySource,
    version_id: Annotated[str, fastapi.Path(max_length=200)],
    _: Reader,
    client: deps.ModelsClient,
) -> ms.LibraryOffer:
    """Says what a file is before it downloads, and if Bloom can add it."""
    return await model_manager.call(
        client,
        "GET",
        f"/library/sources/{source}/versions/{parse.quote(version_id, '')}",
    )


@models_router.post("/library/imports", status_code=http.HTTPStatus.ACCEPTED)
async def models_create_library_import(
    body: ms.LibraryImportIn, _: Manager, client: deps.ModelsClient
) -> ms.LibraryImport:
    """Starts adding a file to the library, once it passes every check.

    A checkpoint becomes a catalog model, which roles can be assigned to.
    """
    return await model_manager.call(client, "POST", "/library/imports", body)


@models_router.get("/library/imports")
async def models_list_library_imports(
    _: Reader, client: deps.ModelsClient
) -> list[ms.LibraryImport]:
    """Lists the imports since the model manager started, newest first."""
    return await model_manager.call(client, "GET", "/library/imports")


@models_router.get("/library/entries")
async def models_list_library_entries(
    _: Reader, client: deps.ModelsClient
) -> list[ms.LibraryEntryOut]:
    """Lists the LoRAs and checkpoints in the library, newest first."""
    return await model_manager.call(client, "GET", "/library/entries")


@models_router.delete(
    "/library/entries/{entry_id}", status_code=http.HTTPStatus.NO_CONTENT
)
async def models_delete_library_entry(
    entry_id: Annotated[str, fastapi.Path(pattern=r"^[a-z0-9][a-z0-9-]*$")],
    _: Manager,
    client: deps.ModelsClient,
) -> None:
    """Deletes a LoRA or checkpoint and its file, unless it is in use.

    In use: a picture is being drawn with it, or, for a checkpoint, a role
    is assigned to it or it is loaded.
    """
    await model_manager.call(client, "DELETE", f"/library/entries/{entry_id}")


@models_router.get("/library/settings")
async def models_get_library_settings(
    _: Reader, client: deps.ModelsClient
) -> ms.LibrarySettingsOut:
    """The library's settings and families; keys are never shown."""
    return await model_manager.call(client, "GET", "/library/settings")


@models_router.patch("/library/settings")
async def models_update_library_settings(
    body: ms.LibrarySettingsIn, _: Manager, client: deps.ModelsClient
) -> ms.LibrarySettingsOut:
    """Changes what the library shows and allows, and its keys."""
    return await model_manager.call(client, "PATCH", "/library/settings", body)


@models_router.get(
    "/library/thumbnails/{thumbnail_id}",
    response_class=fastapi.Response,
    responses={http.HTTPStatus.OK: {"content": {"image/webp": {}}}},
)
async def models_get_library_thumbnail(
    thumbnail_id: Annotated[str, fastapi.Path(pattern=r"^[0-9a-f]{32}$")],
    _: Reader,
    client: deps.ModelsClient,
    reveal: bool = False,
) -> fastapi.Response:
    """A search result's picture, re-encoded by the model manager.

    Past PG it comes blurred unless `reveal` is set, as when a person
    clicks to see it.
    """
    query = "?reveal=true" if reveal else ""
    data = await model_manager.picture(
        client, f"/library/thumbnails/{thumbnail_id}{query}"
    )
    return fastapi.Response(
        data,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=86400"},
    )


router.include_router(models_router)


# The most a request to a model may send: far past any prompt, graph or
# upload a person makes, and read whole before it is parsed.
MAX_BODY = 100 * 1024 * 1024


def _too_large() -> problems.ApiError:
    return problems.ApiError(
        http.HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
        "payload_too_large",
        f"The request is larger than {MAX_BODY // 2**20} MB, the most a "
        "model is sent. Send smaller pictures or audio, or fewer of them.",
    )


def _refuse_declared(request: fastapi.Request) -> None:
    """Refuses a request whose `Content-Length` is past `MAX_BODY`."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY:
        raise _too_large()


async def _body(request: fastapi.Request) -> bytes:
    """Reads a request's body, refusing it once past `MAX_BODY`.

    Counted as it arrives, as a body need not say its length.
    """
    read = bytearray()
    async for chunk in request.stream():
        read += chunk
        if len(read) > MAX_BODY:
            raise _too_large()
    return bytes(read)


async def _user_body(
    request: fastapi.Request,
) -> tuple[dict[str, object], str]:
    """Reads a person's request, which names its role as `model`.

    Returns:
        Keyword arguments for `httpx.AsyncClient.build_request`, and the
        role, or "" for an upload: only chat, sent as JSON, reaches a
        cloud model.
    """
    if request.headers.get("content-type", "").startswith("multipart/"):
        return {"content": request.stream()}, ""
    content = await _body(request)
    try:
        payload = json.loads(content)
    except ValueError:
        payload = None
    role = payload.get("model") if isinstance(payload, dict) else None
    return {"content": content}, role if isinstance(role, str) else ""


async def _module_body(
    request: fastapi.Request, module_id: str, slots: set[str]
) -> tuple[dict[str, object], str]:
    """Rewrites a module's request so that `model` names its role.

    A module names its slots, e.g. `"writer"`; the model manager knows the
    role, `"<module>.writer"`.

    Returns:
        Keyword arguments for `httpx.AsyncClient.build_request` (the new
        body, as JSON or multipart), and the role.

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
            payload = json.loads(await _body(request))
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
    return body, fields["model"]


def _served(
    request: fastapi.Request, session: orm.Session, module_id: str | None
) -> models.Session | None:
    """Finds the user session an inference request is made for, if any.

    A user's own, or the one a module's delegation stands for.
    """
    if module_id is None:
        return deps.find_session(request, session)
    token = request.headers.get("x-bloom-delegation", "")
    delegation = delegations.find(session, token, module_id) if token else None
    if delegation is None:
        return None
    return session.get(models.Session, delegation.session_id)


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
    _refuse_declared(request)
    module_id = deps.calling_module(request, module_supervisor)
    headers = forwarding.request_headers(request, body_rewritten=True)
    user_session = await concurrency.run_in_threadpool(
        _served, request, session, module_id
    )
    if module_id is None:
        if user_session is None:
            raise deps.not_signed_in()
        headers = forwarding.request_headers(request)
        body, role = await _user_body(request)
    else:
        module_api.require_permission(module_registry, module_id, "models")
        module = module_registry.get(module_id)
        assert module is not None and module.manifest is not None
        slots = {slot.slot for slot in module.manifest.bloom.models}
        body, role = await _module_body(request, module_id, slots)
    # The model manager refuses a cloud model for the roles named here.
    if role and _local_only(module_registry, role) is not None:
        headers["x-bloom-local-only"] = role
    if user_session is None or "models:read" not in deps.permissions_of(
        user_session.user.role
    ):
        headers["x-bloom-unnamed"] = "true"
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
