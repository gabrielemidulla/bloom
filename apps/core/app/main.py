"""Entry point of core: `uvicorn app.main:app`.

Run one process: module processes are supervised in memory.
"""

import asyncio
from collections.abc import AsyncIterator, Collection
import contextlib
import json
import logging

import fastapi
from fastapi import concurrency
import httpx
import pydantic
import sqlalchemy
from sqlalchemy import orm
from starlette import routing
from starlette import types

from app import config
from app import cors
from app import db
from app import deps
from app import events
from app import manager_schemas
from app import manifest
from app import model_manager
from app import models
from app import problems
from app import registry
from app import sandbox
from app import schemas
from app import supervisor
from app import tools
from app import web
from app.api import mcp_server
from app.api import module_proxy
from app.api.v1 import connectors
from app.api.v1 import gateway
from app.api.v1 import identity
from app.api.v1 import module_api
from app.api.v1 import modules
from app.api.v1 import people
from app.api.v1 import roles
from app.api.v1 import system
from app.api.v1 import tools as tools_api

_logger = logging.getLogger(__name__)

# First-party modules Bloom no longer ships. On an instance that had one,
# core leaves it as uninstalled when it starts: disabled, approving nothing
# (a module installed later under its id asks afresh), and with its model
# roles unbound, which would otherwise hold their model and show in
# Models › Assignments with no module. Its settings and data are kept.
RETIRED_MODULES = frozenset({"hello"})

_IDLE_CHECK_SECONDS = 5.0
_RECONNECT_SECONDS = 5.0
# Events after which a download no longer runs.
_DOWNLOAD_ENDED = frozenset(
    {"download.completed", "download.failed", "download.cancelled"}
)


def _load_module_states(
    found: dict[str, registry.Installed],
) -> list[models.ModuleState]:
    """Reads what core remembers about modules, completing it if needed.

    An enabled module without a user of its own gets one, and one enabled
    before its access was recorded is taken to be approved for its
    permissions and the default sandbox: anything more it asks for awaits
    an admin. A retired first-party module is left disabled, approving
    nothing.
    """
    with orm.Session(db.get_engine(), expire_on_commit=False) as session:
        states = list(session.scalars(sqlalchemy.select(models.ModuleState)))
        for state in states:
            module = found.get(state.id)
            if state.id in RETIRED_MODULES and module is None:
                state.enabled, state.blocked_reason = False, None
                state.approved_access = None
            if not state.enabled or module is None or not module.manifest:
                continue
            if state.uid is None:
                state.uid = modules.ensure_uid(session, state.id)
            if state.approved_access is None:
                state.approved_access = sandbox.access(module.manifest) | {
                    "network": [],
                    **manifest.Sandbox().model_dump(exclude={"network"}),
                }
        session.commit()
        return states


async def _stop_idle_modules(module_supervisor: supervisor.Supervisor) -> None:
    while True:
        await asyncio.sleep(_IDLE_CHECK_SECONDS)
        await module_supervisor.stop_idle()


async def _forward_model_events(
    client: httpx.AsyncClient,
    broker: events.Broker,
    module_supervisor: supervisor.Supervisor,
) -> None:
    """Relays the model manager's events to dashboards, under their names.

    Downloads also update the progress of the modules waiting for them,
    and finished ones let those modules start.
    """
    while True:
        with contextlib.suppress(httpx.HTTPError):
            async with client.stream("GET", "/events") as response:
                name, data = "message", []
                async for line in response.aiter_lines():
                    field, _, value = line.partition(":")
                    value = value.removeprefix(" ")
                    if field == "event":
                        name = value
                    elif field == "data":
                        data.append(value)
                    elif not line and data:
                        with contextlib.suppress(
                            ValueError, TypeError, pydantic.ValidationError
                        ):
                            # `{type, at, data}`: data is the download,
                            # instance or role, as its endpoint returns it.
                            payload = json.loads("\n".join(data))["data"]
                            broker.publish(
                                schemas.Event(type=name, data=payload)
                            )
                            if name in _DOWNLOAD_ENDED:
                                module_supervisor.download_finished(
                                    manager_schemas.Download.model_validate(
                                        payload
                                    )
                                )
                            elif name == "download.progress":
                                module_supervisor.download_progressed(
                                    manager_schemas.Download.model_validate(
                                        payload
                                    )
                                )
                        name, data = "message", []
        await asyncio.sleep(_RECONNECT_SECONDS)


async def _deny_waiting(broker: events.Broker, module_id: str) -> None:
    """Denies the calls a module that stopped left waiting for approval."""

    def deny() -> list[models.ToolCall]:
        with orm.Session(db.get_engine(), expire_on_commit=False) as session:
            return tools.deny_waiting(session, module_id)

    for call in await concurrency.run_in_threadpool(deny):
        if call.user_id is None:  # Only people's calls wait for approval.
            continue
        broker.publish(
            schemas.Event(
                type="tool.approval_resolved",
                data=tools.view(call, None).model_dump(mode="json"),
            ),
            user_id=call.user_id,
        )


@contextlib.asynccontextmanager
async def _lifespan(app: fastapi.FastAPI) -> AsyncIterator[None]:
    """Starts the services of core and stops them, and modules, at the end.

    Args:
        app: The application being started.

    Yields:
        Nothing: control returns to the server while it runs.
    """
    settings = config.get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # Module processes run in their own directories: paths must be absolute.
    data_dir = settings.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    broker = events.Broker(asyncio.get_running_loop())

    def on_change(
        module_id: str,
        status: schemas.ModuleStatus,
        reason: str | None,
        download: schemas.ModuleDownload | None,
    ) -> None:
        if status not in (
            schemas.ModuleStatus.RUNNING,
            schemas.ModuleStatus.STARTING,
        ):
            module_supervisor.spawn(_deny_waiting(broker, module_id))
        broker.publish(
            schemas.Event(
                type="module.state",
                data={
                    "id": module_id,
                    "status": status,
                    "status_reason": reason,
                    "download": download and download.model_dump(),
                },
            )
        )

    module_sandbox = await sandbox.start(
        settings.launcher_socket, settings.allow_unconfined_network
    )
    for warning in module_sandbox.info.warnings:
        _logger.warning("Sandbox (%s): %s", module_sandbox.info.tier, warning)
    modules_dir = settings.modules_dir.resolve()
    module_supervisor = supervisor.Supervisor(
        data_dir,
        settings.core_url,
        on_change,
        module_sandbox,
        # First-party modules install the Python SDK from its source.
        readable=(modules_dir.parent / "packages" / "sdk-py",),
    )
    module_registry = registry.Registry(
        modules_dir, data_dir / "modules", module_sandbox
    )
    models_client = httpx.AsyncClient(
        base_url=settings.models_url,
        headers={"Authorization": f"Bearer {settings.models_token}"},
        timeout=httpx.Timeout(30.0, read=None),
    )
    app.state.broker = broker
    app.state.supervisor = module_supervisor
    app.state.registry = module_registry
    app.state.models_client = models_client

    found = module_registry.scan()
    for state in await concurrency.run_in_threadpool(
        _load_module_states, found
    ):
        if state.uid is not None:
            module_supervisor.set_account(
                state.id, state.uid, state.approved_access
            )
        module_supervisor.set_enabled(
            state.id, state.enabled, state.blocked_reason
        )
    module_supervisor.spawn(unbind_retired(models_client, found))
    for module in found.values():
        if module.manifest and module_supervisor.status(module.id)[0] not in (
            schemas.ModuleStatus.DISABLED,
            schemas.ModuleStatus.BLOCKED,
        ):
            module_supervisor.spawn(
                _resume(models_client, module_supervisor, module)
            )
    tasks = [
        asyncio.create_task(_stop_idle_modules(module_supervisor)),
        asyncio.create_task(
            _forward_model_events(models_client, broker, module_supervisor)
        ),
    ]
    try:
        async with app.state.mcp.run():
            yield
    finally:
        for task in tasks:
            task.cancel()
        await module_supervisor.close()
        await models_client.aclose()


async def _resume(
    models_client: httpx.AsyncClient,
    module_supervisor: supervisor.Supervisor,
    module: registry.Installed,
) -> None:
    """Gets an enabled module going again after core restarts.

    Downloads its required models lacked, e.g. because one failed or core
    stopped meanwhile, start again; always-on modules start, now or when
    those downloads finish.
    """
    assert module.manifest is not None
    try:
        plan = await model_manager.plan(models_client, module.manifest)
        if plan.can_enable:
            await model_manager.fetch(
                models_client, module_supervisor, module, plan
            )
    except problems.ApiError as e:
        _logger.warning("Models of %s not checked: %s", module.id, e.detail)
    await module_supervisor.start_if_always_on(module)


async def unbind_retired(
    models_client: httpx.AsyncClient, installed: Collection[str]
) -> None:
    """Unbinds the model roles of retired first-party modules.

    A module installed under a retired id keeps its roles. If the model
    manager cannot be reached, the next start tries again.

    Args:
        models_client: A client for the model manager.
        installed: The ids of the modules installed now.
    """
    retired = RETIRED_MODULES - set(installed)
    try:
        bound = pydantic.TypeAdapter(
            list[manager_schemas.RoleOut]
        ).validate_python(
            await model_manager.call(models_client, "GET", "/roles")
        )
        for found in bound:
            if not found.system and found.role.partition(".")[0] in retired:
                await model_manager.call(
                    models_client, "DELETE", f"/roles/{found.role}"
                )
    except problems.ApiError as e:
        _logger.warning("Roles of retired modules kept: %s", e.detail)


class _ModuleCalls:
    """ASGI middleware: a module's calls to core keep it from idling.

    Counted until the response ends, so a call that waits, e.g. for a
    model's answer or a person's approval, keeps the module up.
    """

    def __init__(self, app: types.ASGIApp) -> None:
        """Wraps an app."""
        self._app = app

    async def __call__(
        self, scope: types.Scope, receive: types.Receive, send: types.Send
    ) -> None:
        """Serves a request, counting it if a module makes it."""
        module_supervisor = getattr(scope["app"].state, "supervisor", None)
        module_id = (
            deps.calling_module(fastapi.Request(scope), module_supervisor)
            if scope["type"] == "http" and module_supervisor is not None
            else None
        )
        if module_id is None:
            await self._app(scope, receive, send)
            return
        with module_supervisor.calling(module_id):
            await self._app(scope, receive, send)


def create_app() -> fastapi.FastAPI:
    """Builds the FastAPI application.

    Reads no settings and opens no connections, so it stays cheap: the
    OpenAPI schema is exported by importing the app. Startup work belongs in
    `_lifespan`.

    Returns:
        The configured application.
    """
    app = fastapi.FastAPI(
        lifespan=_lifespan,
        title="Bloom core",
        version="0.1.0",
        responses=problems.RESPONSES,
        # Operation ids are the endpoint function names, so the generated
        # TypeScript client exposes them as e.g. `listModules`.
        generate_unique_id_function=lambda route: route.name,
    )
    problems.install(app)
    app.add_middleware(cors.ModuleCors)
    app.add_middleware(_ModuleCalls)
    for router in (
        identity.router,
        people.router,
        roles.router,
        modules.router,
        module_api.router,
        gateway.router,
        tools_api.router,
        connectors.router,
        system.router,
    ):
        tools.annotate(router)
        app.include_router(router, prefix="/api/v1")
    app.include_router(module_proxy.router)
    app.state.mcp = mcp_server.McpServer(app)
    app.router.routes.append(routing.Route("/mcp", app.state.mcp))

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    web.install(app)
    return app


app = create_app()
