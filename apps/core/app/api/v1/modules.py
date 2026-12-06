"""Installing, enabling and configuring modules."""

import datetime
import http
import logging
from typing import Annotated, Any
import urllib.parse
import uuid

import fastapi
from fastapi import concurrency
import httpx
import jsonschema
import pydantic
import sqlalchemy
from sqlalchemy import exc
from sqlalchemy import orm

from app import deps
from app import events
from app import launcher
from app import model_manager
from app import models
from app import problems
from app import registry
from app import sandbox
from app import schemas
from app import security
from app import supervisor

_logger = logging.getLogger(__name__)

router = fastapi.APIRouter(prefix="/modules", tags=["modules"])

UI_TOKEN_TTL = datetime.timedelta(minutes=10)

Reader = Annotated[models.User, deps.require("modules:read")]
Manager = Annotated[models.User, deps.require("modules:manage")]


def view(
    module: registry.Installed, module_supervisor: supervisor.Supervisor
) -> schemas.Module:
    """Describes an installed module for the API."""
    status, reason = module_supervisor.status(module.id)
    download = module_supervisor.download(module.id)
    manifest = module.manifest
    if manifest is None:
        return schemas.Module(
            id=module.id,
            name=module.id,
            version="",
            description="",
            icon="box",
            builtin=module.builtin,
            first_party=module.builtin,
            authors=[],
            source=module.source,
            status=status,
            status_reason=reason,
            download=download,
            permissions=[],
            has_ui=False,
            models=[],
            sandbox=None,
            access_changes=[],
            manifest_errors=module.manifest_errors,
        )
    return schemas.Module(
        id=module.id,
        name=manifest.bloom.name,
        version=manifest.version,
        description=manifest.description,
        icon=manifest.bloom.icon,
        builtin=module.builtin,
        first_party=module.builtin,
        authors=manifest.authors,
        source=module.source,
        status=status,
        status_reason=reason,
        download=download,
        permissions=manifest.bloom.permissions,
        has_ui=manifest.bloom.ui is not None,
        advanced=manifest.bloom.ui is not None and manifest.bloom.ui.advanced,
        items=manifest.bloom.ui.items if manifest.bloom.ui else None,
        models=manifest.bloom.models,
        sandbox=sandbox.describe(manifest, module_supervisor.sandbox.info),
        access_changes=module_supervisor.access_changes(module),
        manifest_errors=[],
    )


def _get(
    module_registry: registry.Registry,
    module_id: str,
    user: models.User | None = None,
) -> registry.Installed:
    """Returns an installed module, which the user, if given, may open."""
    module = module_registry.get(module_id)
    if module is None or (user and not deps.can_open(user.role, module_id)):
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "module_not_found",
            f"No module {module_id!r} is installed.",
        )
    return module


def _get_valid(
    module_registry: registry.Registry,
    module_id: str,
    user: models.User | None = None,
) -> registry.Installed:
    module = _get(module_registry, module_id, user)
    if module.manifest is None:
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "invalid_manifest",
            f"The module's manifest is invalid: "
            f"{' '.join(module.manifest_errors)}",
        )
    return module


def _save_state(
    session: orm.Session,
    module_id: str,
    enabled: bool,
    blocked_reason: str | None,
    approved: dict[str, Any] | None = None,
) -> None:
    state = session.get(models.ModuleState, module_id) or models.ModuleState(
        id=module_id, settings={}
    )
    state.enabled = enabled
    state.blocked_reason = blocked_reason
    if approved is not None:
        state.approved_access = approved
    session.add(state)
    session.commit()


def ensure_uid(session: orm.Session, module_id: str) -> int:
    """Returns a module's own user, allocating one the first time.

    Args:
        session: The database session; committed if a user is allocated.
        module_id: The module.

    Returns:
        Its user id, which is also its group id.
    """
    for _ in range(3):
        state = session.get(
            models.ModuleState, module_id
        ) or models.ModuleState(id=module_id, enabled=False, settings={})
        if state.uid is not None:
            return state.uid
        highest = session.scalar(sqlalchemy.func.max(models.ModuleState.uid))
        state.uid = max(highest or 0, launcher.FETCH_UID) + 1
        session.add(state)
        try:
            session.commit()
        except exc.IntegrityError:
            # Another install took the same user at the same time.
            session.rollback()
            continue
        return state.uid
    raise RuntimeError(f"No user could be allocated for {module_id}")


async def _account(
    session: orm.Session,
    module_supervisor: supervisor.Supervisor,
    module_id: str,
    approved: dict[str, Any] | None,
) -> None:
    """Gives the supervisor a module's user and its approved access."""
    uid = await concurrency.run_in_threadpool(ensure_uid, session, module_id)
    module_supervisor.set_account(module_id, uid, approved)


@router.get(
    "", openapi_extra=deps.tool("read", "Looks at the installed modules.")
)
def list_modules(
    user: Reader,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> list[schemas.Module]:
    """Lists the installed modules the caller's role may open."""
    return [
        view(module, module_supervisor)
        for module in module_registry.scan().values()
        if deps.can_open(user.role, module.id)
    ]


@router.get(
    "/{module_id}",
    openapi_extra=deps.tool(
        "read", "Looks at one module: what it does and may reach."
    ),
)
def get_module(
    module_id: str,
    user: Reader,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> schemas.Module:
    """Returns one installed module, if the caller's role may open it."""
    return view(_get(module_registry, module_id, user), module_supervisor)


@router.post(
    "",
    status_code=http.HTTPStatus.ACCEPTED,
    openapi_extra=deps.tool(
        "destructive", "Installs a module from its address."
    ),
)
async def install_module(
    body: schemas.ModuleInstall,
    _: Manager,
    session: deps.DbSession,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
    models_client: deps.ModelsClient,
) -> schemas.InstalledModule:
    """Installs a module from a git URL or a path on the server.

    The code is fetched before this returns; its dependencies are then
    installed in the background, in the module's sandbox, while the
    module's status is `installing`. Watch `GET /events` or poll the
    module. It ends up `disabled`, or `failed` with the reason in its logs.
    The response includes the module's permissions and sandbox, and the
    plan for its model slots, to show before enabling it.
    """
    try:
        module = await module_registry.install(body.source, body.ref)
    except registry.InstallError as e:
        status = {
            "module_exists": http.HTTPStatus.CONFLICT,
            "source_unreachable": http.HTTPStatus.BAD_GATEWAY,
        }.get(e.code, http.HTTPStatus.UNPROCESSABLE_CONTENT)
        raise problems.ApiError(status, e.code, str(e)) from e
    approved = await concurrency.run_in_threadpool(
        _approved, session, module.id
    )
    await _account(session, module_supervisor, module.id, approved)
    module_supervisor.install(module)
    plan = None
    if module.manifest is not None:
        try:
            plan = await model_manager.plan(models_client, module.manifest)
        except problems.ApiError as e:
            _logger.warning("No plan for %s: %s", module.id, e.detail)
    return schemas.InstalledModule(
        module=view(module, module_supervisor), plan=plan
    )


def _approved(session: orm.Session, module_id: str) -> dict[str, Any] | None:
    state = session.get(models.ModuleState, module_id)
    return state.approved_access if state else None


@router.post(
    "/{module_id}/enable",
    openapi_extra=deps.tool("write", "Turns a module on."),
)
async def enable_module(
    module_id: str,
    _: Manager,
    session: deps.DbSession,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
    models_client: deps.ModelsClient,
) -> schemas.Module:
    """Enables a module.

    Resolves its model slots with the model manager, binds them and starts
    the downloads they lack; installs its dependencies; then starts it once,
    which runs its migrations. While its required models download it is
    `downloading`, and becomes `idle` when they are done (or `blocked` if one
    fails). A module whose required slots cannot be served ends up
    `blocked`, with the reason.

    Enabling approves what the module asks for: its `permissions` and
    `sandbox`. A module that later asks for more (`access_changes`) is
    `blocked` until enabled again.
    """
    module = _get_valid(module_registry, module_id)
    assert module.manifest is not None
    access = sandbox.access(module.manifest)
    await _account(session, module_supervisor, module_id, access)
    plan = await model_manager.plan(models_client, module.manifest)
    if not plan.can_enable:
        reason = "; ".join(
            f"{slot.slot}: {slot.reason}"
            for slot in plan.slots
            if slot.required and slot.status == "unsatisfied"
        )
        reason = f"No model can serve some of its model slots ({reason})."
        await concurrency.run_in_threadpool(
            _save_state, session, module_id, False, reason
        )
        module_supervisor.set_enabled(module_id, False, reason)
        await module_supervisor.stop(module_id)
        return view(module, module_supervisor)
    # Enabling again restarts the module with its current code and
    # dependencies.
    await module_supervisor.stop(module_id)
    module_supervisor.set_enabled(module_id, True)
    try:
        await model_manager.fetch(
            models_client, module_supervisor, module, plan
        )
        await module_supervisor.sync(module)
        status, _ = module_supervisor.status(module_id)
        if status not in (
            schemas.ModuleStatus.DOWNLOADING,
            schemas.ModuleStatus.BLOCKED,
        ):
            # Starting once runs its migrations.
            await module_supervisor.acquire(module)
            module_supervisor.release(module_id)
    except problems.ApiError:
        module_supervisor.set_enabled(module_id, False)
        raise
    except supervisor.StartError as e:
        module_supervisor.set_enabled(module_id, False)
        await module_supervisor.stop(module_id)
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT, "module_start_failed", str(e)
        ) from e
    await concurrency.run_in_threadpool(
        _save_state, session, module_id, True, None, access
    )
    return view(module, module_supervisor)


@router.post(
    "/{module_id}/disable",
    openapi_extra=deps.tool(
        "write", "Turns a module off, until someone turns it on again."
    ),
)
async def disable_module(
    module_id: str,
    _: Manager,
    session: deps.DbSession,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> schemas.Module:
    """Disables a module and stops its process."""
    module = _get(module_registry, module_id)
    await concurrency.run_in_threadpool(
        _save_state, session, module_id, False, None
    )
    module_supervisor.set_enabled(module_id, False)
    await module_supervisor.stop(module_id)
    return view(module, module_supervisor)


def _forget(session: orm.Session, module_id: str) -> None:
    state = session.get(models.ModuleState, module_id)
    if state is not None:
        session.delete(state)
        session.commit()


@router.delete(
    "/{module_id}",
    status_code=http.HTTPStatus.NO_CONTENT,
    openapi_extra=deps.tool("destructive", "Removes a module and its code."),
)
async def uninstall_module(
    module_id: str,
    _: Manager,
    session: deps.DbSession,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
    models_client: deps.ModelsClient,
    purge: bool = False,
) -> None:
    """Uninstalls a module: stops it, deletes its code and virtualenv.

    Its data, settings and model roles are kept, for a later reinstall,
    unless `purge`. First-party modules cannot be uninstalled; disable them
    instead.
    """
    module = _get(module_registry, module_id)
    if module.builtin:
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "builtin_module",
            "This module ships with Bloom and cannot be uninstalled. Disable "
            "it instead.",
        )
    await concurrency.run_in_threadpool(
        _save_state, session, module_id, False, None
    )
    if purge:
        await concurrency.run_in_threadpool(_forget, session, module_id)
        for slot in module.manifest.bloom.models if module.manifest else []:
            role = model_manager.role(module_id, slot.slot)
            try:
                await model_manager.call(
                    models_client, "DELETE", f"/roles/{role}"
                )
            except problems.ApiError as e:
                # Unbound already, or the manager is down: nothing to undo.
                _logger.info("Role %s not deleted: %s", role, e.detail)
    module_supervisor.set_enabled(module_id, False)
    await module_supervisor.remove(module_id, purge)
    await module_registry.remove(module)


@router.get(
    "/{module_id}/plan",
    openapi_extra=deps.tool(
        "read", "Looks at which models a module would use."
    ),
)
async def get_module_plan(
    module_id: str,
    _: Manager,
    module_registry: deps.Registry,
    models_client: deps.ModelsClient,
) -> schemas.ModulePlan:
    """Says which models would serve a module's slots, as a dry run."""
    module = _get_valid(module_registry, module_id)
    assert module.manifest is not None
    return await model_manager.plan(models_client, module.manifest)


async def _settings_schema(
    module_supervisor: supervisor.Supervisor, module: registry.Installed
) -> dict[str, Any]:
    """Returns the JSON Schema of a module's settings.

    It is read at every start of the module, so this starts the module only
    if it has not run since its code was installed or updated.
    """
    schema = module_supervisor.settings_schema(module.id)
    if schema is not None:
        return schema
    try:
        client = await module_supervisor.acquire(module)
    except supervisor.StartError as e:
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "module_unavailable",
            f"The module must be running to edit its settings. {e}",
        ) from e
    try:
        response = await client.get("/_bloom/settings-schema")
        response.raise_for_status()
        return response.json()
    except httpx.HTTPError as e:
        raise problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY,
            "module_error",
            "The module did not return its settings schema. See its logs.",
        ) from e
    finally:
        module_supervisor.release(module.id)


def stored_settings(session: orm.Session, module_id: str) -> dict[str, Any]:
    """Returns a module's stored settings; empty if it has none."""
    state = session.get(models.ModuleState, module_id)
    return dict(state.settings) if state else {}


@router.get(
    "/{module_id}/settings",
    openapi_extra=deps.tool("read", "Looks at a module's settings."),
)
async def get_module_settings(
    module_id: str,
    _: Manager,
    session: deps.DbSession,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> schemas.ModuleSettings:
    """Returns a module's settings and the schema of their form."""
    module = _get_valid(module_registry, module_id)
    schema = await _settings_schema(module_supervisor, module)
    values = await concurrency.run_in_threadpool(
        stored_settings, session, module_id
    )
    return schemas.ModuleSettings(schema=schema, values=values)


def store_settings(
    session: orm.Session, module_id: str, values: dict[str, Any]
) -> None:
    """Replaces a module's stored settings."""
    state = session.get(models.ModuleState, module_id) or models.ModuleState(
        id=module_id, enabled=False
    )
    state.settings = values
    session.add(state)
    session.commit()


@router.put(
    "/{module_id}/settings",
    openapi_extra=deps.tool("write", "Changes a module's settings."),
)
async def update_module_settings(
    module_id: str,
    values: Annotated[dict[str, Any], fastapi.Body()],
    _: Manager,
    session: deps.DbSession,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> schemas.ModuleSettings:
    """Replaces a module's settings, after checking them against its schema."""
    module = _get_valid(module_registry, module_id)
    schema = await _settings_schema(module_supervisor, module)
    validator = jsonschema.Draft202012Validator(schema)
    errors = [
        problems.FieldError(
            loc=["body", *error.absolute_path], message=error.message
        )
        for error in validator.iter_errors(values)
    ]
    if errors:
        raise problems.ApiError(
            http.HTTPStatus.UNPROCESSABLE_CONTENT,
            "validation_failed",
            "Some settings are invalid. Correct them and try again.",
            errors=errors,
        )
    await concurrency.run_in_threadpool(
        store_settings, session, module_id, values
    )
    return schemas.ModuleSettings(schema=schema, values=values)


@router.get(
    "/{module_id}/logs",
    openapi_extra=deps.tool("read", "Reads a module's logs."),
)
def get_module_logs(
    module_id: str,
    _: Manager,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
    limit: Annotated[int, fastapi.Query(ge=1, le=5000)] = 500,
) -> schemas.ModuleLogs:
    """Returns the last lines a module printed, and what core did to it."""
    _get(module_registry, module_id)
    return schemas.ModuleLogs(lines=module_supervisor.logs(module_id, limit))


@router.post("/{module_id}/ui-token")
def create_ui_token(
    module_id: str,
    user_session: deps.CurrentSession,
    _: Annotated[models.User, deps.require("modules:use")],
    settings: deps.Settings,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> schemas.UiToken:
    """Mints a token for a module's UI to call that module's API.

    The UI runs in a sandboxed iframe without cookies, so the dashboard
    passes it this token. It is valid for ten minutes, for this user and
    `/api/modules/{module_id}/` only, and ends with the session that
    minted it.
    """
    _get_valid(module_registry, module_id, user_session.user)
    status, _ = module_supervisor.status(module_id)
    if status in (
        schemas.ModuleStatus.DISABLED,
        schemas.ModuleStatus.BLOCKED,
        schemas.ModuleStatus.INSTALLING,
    ):
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "module_not_enabled",
            "This module is not enabled. Ask an admin to enable it.",
        )
    token, expires = security.sign_ui_token(
        settings.secret_key,
        module_id,
        str(user_session.id),
        int(UI_TOKEN_TTL.total_seconds()),
    )
    return schemas.UiToken(
        token=token,
        expires_at=datetime.datetime.fromtimestamp(expires, datetime.UTC),
    )


User = Annotated[models.User, deps.require("modules:use")]

# A module's refusals core passes on as its own; any other status is the
# module's failure, never core's (a 401 would sign the person out).
_ITEM_REFUSALS = frozenset(
    {
        http.HTTPStatus.NOT_FOUND,
        http.HTTPStatus.METHOD_NOT_ALLOWED,
        http.HTTPStatus.CONFLICT,
        http.HTTPStatus.UNPROCESSABLE_CONTENT,
    }
)


async def _items_request(  # noqa: PLR0913 (one request, said whole)
    module_registry: registry.Registry,
    module_supervisor: supervisor.Supervisor,
    module_id: str,
    user: models.User,
    method: str,
    path: str = "",
    **request: Any,
) -> httpx.Response:
    """Asks a module about its items, as the user, starting it if needed.

    Raises:
        problems.ApiError: The module lists no items, cannot run, or
            answered with an error: a refusal's problem is passed on, any
            other is `module_error`.
    """
    module = _get_valid(module_registry, module_id, user)
    assert module.manifest is not None
    ui = module.manifest.bloom.ui
    if ui is None or ui.items is None:
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "no_items",
            "This module lists no items. It declares them with items "
            "under [tool.bloom.ui].",
        )
    try:
        client = await module_supervisor.acquire(module)
    except supervisor.StartError as e:
        raise problems.ApiError(
            http.HTTPStatus.SERVICE_UNAVAILABLE, "module_unavailable", str(e)
        ) from e
    try:
        response = await client.request(
            method,
            f"/_bloom/items{path}",
            headers=deps.identity_headers(user),
            **request,
        )
    except httpx.HTTPError as e:
        raise problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY,
            "module_error",
            "The module stopped while listing its items. See its logs.",
        ) from e
    finally:
        module_supervisor.release(module_id)
    if response.status_code in _ITEM_REFUSALS:
        try:
            problem = response.json()
        except ValueError:
            problem = {}
        raise problems.ApiError(
            response.status_code,
            problem.get("code", "module_error"),
            problem.get("detail", "The module failed. See its logs."),
        )
    if response.is_error:
        raise problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY,
            "module_error",
            f"The module failed with status {response.status_code}. See its "
            "logs.",
        )
    return response


def _items_changed(
    broker: events.Broker, module_id: str, user_id: uuid.UUID
) -> None:
    broker.publish(
        schemas.Event(type="module.items_changed", data={"module": module_id}),
        user_id=user_id,
    )


@router.get("/{module_id}/items")
async def list_module_items(  # noqa: PLR0913 (the query, as asked)
    module_id: str,
    user: User,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
    q: str = "",
    limit: Annotated[int, fastapi.Query(ge=1, le=100)] = 20,
    cursor: str | None = None,
) -> schemas.ModuleItems:
    """Lists a module's items for the signed-in user, e.g. their chats.

    `q` searches their titles and content. The dashboard shows items in
    its sidebar, its search and an "All …" dialog, also when the module's
    UI is not open; `module.items_changed` says when to list them again.
    """
    params = {"q": q, "limit": limit}
    if cursor is not None:
        params["cursor"] = cursor
    response = await _items_request(
        module_registry,
        module_supervisor,
        module_id,
        user,
        "GET",
        params=params,
    )
    try:
        return schemas.ModuleItems.model_validate_json(response.content)
    except pydantic.ValidationError as e:
        raise problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY,
            "module_error",
            "The module listed its items in a shape Bloom does not know.",
        ) from e


@router.patch(
    "/{module_id}/items/{item_id}", status_code=http.HTTPStatus.NO_CONTENT
)
async def rename_module_item(  # noqa: PLR0913 (the item, and who renames it)
    module_id: str,
    item_id: str,
    body: schemas.ModuleItemIn,
    user: User,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
    broker: deps.Broker,
) -> None:
    """Renames one of a module's items, if the module allows it."""
    await _items_request(
        module_registry,
        module_supervisor,
        module_id,
        user,
        "PATCH",
        f"/{urllib.parse.quote(item_id, safe='')}",
        json=body.model_dump(),
    )
    _items_changed(broker, module_id, user.id)


@router.delete(
    "/{module_id}/items/{item_id}", status_code=http.HTTPStatus.NO_CONTENT
)
async def delete_module_item(  # noqa: PLR0913 (the item, and who deletes it)
    module_id: str,
    item_id: str,
    user: User,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
    broker: deps.Broker,
) -> None:
    """Deletes one of a module's items, if the module allows it."""
    await _items_request(
        module_registry,
        module_supervisor,
        module_id,
        user,
        "DELETE",
        f"/{urllib.parse.quote(item_id, safe='')}",
    )
    _items_changed(broker, module_id, user.id)
