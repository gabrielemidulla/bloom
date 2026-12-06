"""Tools: what the assistant (or a person) may call, and who may call what.

Every tool has a descriptor: `name`, `title`, `description` (for the
model), `about` (for people), `input_schema`, `permission`, `risk` and
`source`. Tools come from three places:

- core's own routes that opt in with `deps.tool(risk)`, named
  `core.<operation id>`. Their schema is the operation's and their
  permission is the one the route requires; calling one runs the route
  itself, in process, as the user.
- modules, which serve `GET /_bloom/tools`, named `<module>.<tool>`; core
  keeps the list from the module's last start. They need `modules:use` on
  that module.
- connectors (MCP servers), named `mcp.<connector>.<tool>`. They need
  `connectors:use` and are `write` unless the connector's owner marked them
  as only reading.

A call is decided at the time it is made: the user's permissions, then, if
a module (with a delegation) or an access token (as an MCP client) calls for
the user, the user's agent grant for the tool's permission, the tool's risk
(or the call's, when its arguments make it riskier: `CALL_RISKS`) and
whether the run has read anything from a connector. A read-only token
never calls more than reading tools.
"""

from collections.abc import Awaitable, Callable, Iterable
import contextlib
import dataclasses
import http
import re
import time
from typing import Any
import unicodedata
import urllib.parse
import uuid

import fastapi
from fastapi import routing
import httpx
import sqlalchemy
from sqlalchemy import orm

from app import config
from app import connectors
from app import deps
from app import manager_schemas
from app import model_manager
from app import models
from app import problems
from app import registry
from app import schemas
from app import supervisor

RISKS = ("read", "write", "destructive")
MODES = ("deny", "ask", "allow")
# A call can be riskier than its tool: these look at a call's arguments and
# return the risk it has and a note for the person approving, or None.
CallRisk = Callable[
    [fastapi.FastAPI, dict[str, Any]], Awaitable[tuple[str, str] | None]
]
CALL_RISKS: dict[str, CallRisk] = {}
_MODULE_TOOL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
# Argument names whose values the audit log never keeps.
_SECRET = re.compile(
    r"pass|secret|token|key|auth|credential|cookie|session", re.IGNORECASE
)
_MAX_REF_DEPTH = 8
_SEARCH_WORD = re.compile(r"[a-z0-9]+")
# The arguments that name what a call acts on, best first: they arrive
# sorted by key, so the first one is rarely the object.
_NAMING_ARGS = ("title", "name", "path", "query", "repo", "source", "url", "id")
_MAX_TARGET = 48
_MAX_ABOUT = 160
# Characters that would hide, reorder or break text shown as Bloom's:
# controls, bidi and other format marks, line and paragraph breaks.
_HIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp"})
_PARAGRAPH = re.compile(r"\n[ \t\r]*\n")
_UNAVAILABLE = frozenset(
    {
        schemas.ModuleStatus.INSTALLING,
        schemas.ModuleStatus.DISABLED,
        schemas.ModuleStatus.BLOCKED,
        schemas.ModuleStatus.DOWNLOADING,
        schemas.ModuleStatus.FAILED,
    }
)


@dataclasses.dataclass(frozen=True)
class Tool:
    """A tool's descriptor, and where its calls go.

    Attributes:
        name: `core.<operation id>`, `<module>.<tool>` or
            `mcp.<connector>.<tool>`.
        title: A short label, for people.
        description: What it does and how to call it, for the model.
        about: What it lets the assistant do, in one sentence, for people.
        input_schema: JSON Schema of its arguments, an object.
        permission: The permission it needs.
        risk: `read`, `write` or `destructive`.
        source: `core`, `module` or `connector`.
        target: Its name where it runs: the operation id, the module's
            tool name or the MCP server's tool name.
        module_id: The module it belongs to, for module tools.
        connector_id: The connector it belongs to, for connector tools.
    """

    name: str
    title: str
    description: str
    about: str
    input_schema: dict[str, Any]
    permission: str
    risk: str
    source: str
    target: str
    module_id: str | None = None
    connector_id: uuid.UUID | None = None

    def view(self) -> schemas.Tool:
        """Describes the tool for the API."""
        return schemas.Tool(
            name=self.name,
            title=self.title,
            description=self.description,
            about=self.about,
            input_schema=self.input_schema,
            permission=self.permission,
            risk=self.risk,
            source=self.source,
        )


@dataclasses.dataclass(frozen=True)
class _Operation:
    """How to call a core route with a tool's flat arguments."""

    method: str
    path: str
    # Where each argument goes: `path`, `query`, `body` (a field of the
    # body) or `whole` (the body itself).
    locations: dict[str, str]


def _dependencies(
    route: routing.APIRoute | routing.RouteContext,
) -> Iterable[Any]:
    """Yields what a route depends on, directly or not."""
    stack = list(route.dependant.dependencies)
    while stack:
        dependency = stack.pop()
        yield dependency.call
        stack.extend(dependency.dependencies)


def route_permission(
    route: routing.APIRoute | routing.RouteContext,
) -> str | None:
    """Returns the permission a route requires with `deps.require`."""
    return next(
        (
            call.permission
            for call in _dependencies(route)
            if isinstance(call, deps.Require)
        ),
        None,
    )


def annotate(router: fastapi.APIRouter) -> None:
    """Writes who may call each route into its OpenAPI operation.

    `x-bloom-permission`, the permission it needs, and
    `x-bloom-session-only`, if a personal access token may not call it, so
    that documentation and clients can say who may. Run it on a router
    before it is included anywhere.
    """
    for route in router.routes:
        if isinstance(route, routing.APIRoute):
            permission = route_permission(route)
            if permission is not None:
                route.openapi_extra = {
                    **(route.openapi_extra or {}),
                    "x-bloom-permission": permission,
                }
            if deps.get_signed_in_session in _dependencies(route):
                route.openapi_extra = {
                    **(route.openapi_extra or {}),
                    "x-bloom-session-only": True,
                }
            if (route.openapi_extra or {}).get("x-bloom-tool"):
                assert permission, f"{route.name} offers a tool without one"
        elif hasattr(route, "original_router"):
            annotate(route.original_router)


def _inline(schema: Any, components: dict[str, Any], depth: int = 0) -> Any:
    """Replaces `$ref`s with what they point to.

    Small models read flat schemas better than references.
    """
    if isinstance(schema, list):
        return [_inline(item, components, depth) for item in schema]
    if not isinstance(schema, dict):
        return schema
    ref = schema.get("$ref", "")
    if ref.startswith("#/components/schemas/") and depth < _MAX_REF_DEPTH:
        target = components[ref.rsplit("/", 1)[1]]
        rest = {key: value for key, value in schema.items() if key != "$ref"}
        return _inline({**target, **rest}, components, depth + 1)
    return {
        key: _inline(value, components, depth) for key, value in schema.items()
    }


def _core_tools(
    app: fastapi.FastAPI,
) -> tuple[dict[str, Tool], dict[str, _Operation]]:
    """Builds the descriptors of core's routes that offer a tool."""
    document = app.openapi()
    components = document.get("components", {}).get("schemas", {})
    tools, operations = {}, {}
    for route in routing.iter_route_contexts(app.routes):
        if not isinstance(route.original_route, routing.APIRoute):
            continue
        extra = (route.openapi_extra or {}).get("x-bloom-tool")
        if not extra:
            continue
        method = sorted(route.methods)[0]
        operation = document["paths"][route.path_format][method.lower()]
        properties: dict[str, Any] = {}
        required: list[str] = []
        locations: dict[str, str] = {}
        for parameter in operation.get("parameters", []):
            if parameter["in"] not in ("path", "query"):
                continue
            prop = dict(parameter["schema"])
            if parameter.get("description"):
                prop["description"] = parameter["description"]
            properties[parameter["name"]] = prop
            locations[parameter["name"]] = parameter["in"]
            if parameter.get("required"):
                required.append(parameter["name"])
        request_body = operation.get("requestBody", {})
        body = request_body.get("content", {}).get("application/json", {})
        if "schema" in body:
            resolved = _inline(body["schema"], components)
            if resolved.get("properties"):
                for field, prop in resolved["properties"].items():
                    properties[field] = prop
                    locations[field] = "body"
                required += resolved.get("required", [])
            else:
                assert route.body_field is not None
                field = route.body_field.alias
                properties[field] = resolved
                locations[field] = "whole"
                if request_body.get("required"):
                    required.append(field)
        name = f"core.{route.name}"
        tools[name] = Tool(
            name=name,
            title=operation.get("summary", route.name),
            description=operation.get("description", ""),
            about=extra["about"],
            input_schema=_inline(
                {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
                components,
            ),
            permission=route_permission(route) or "",
            risk=extra["risk"],
            source="core",
            target=route.name,
        )
        operations[name] = _Operation(method, route.path_format, locations)
    return tools, operations


def _core(
    app: fastapi.FastAPI,
) -> tuple[dict[str, Tool], dict[str, _Operation]]:
    if not hasattr(app.state, "core_tools"):
        app.state.core_tools = _core_tools(app)
    return app.state.core_tools


def available(
    app: fastapi.FastAPI, session: orm.Session, user: models.User
) -> list[Tool]:
    """Lists the tools a user's permissions let them call now.

    Args:
        app: Core, whose state holds the module registry and supervisor.
        session: The database session.
        user: The user.

    Returns:
        The tools, by source, then name.
    """
    granted = deps.permissions_of(user.role)
    tools = [
        tool for tool in _core(app)[0].values() if tool.permission in granted
    ]
    module_registry: registry.Registry = app.state.registry
    module_supervisor: supervisor.Supervisor = app.state.supervisor
    for module in module_registry.scan().values():
        if (
            module.manifest is None
            or module_supervisor.status(module.id)[0] in _UNAVAILABLE
            or not deps.can_open(user.role, module.id)
        ):
            continue
        for spec in module_supervisor.tools(module.id):
            try:
                tool_name, risk = spec["name"], spec["risk"]
            except (KeyError, TypeError):
                continue
            if not _MODULE_TOOL.match(str(tool_name)) or risk not in RISKS:
                continue
            description = str(spec.get("description") or "")
            tools.append(
                Tool(
                    name=f"{module.id}.{tool_name}",
                    title=str(spec.get("title") or tool_name),
                    description=description,
                    about=_first_paragraph(description),
                    input_schema=spec.get("input_schema")
                    or {"type": "object", "properties": {}},
                    permission="modules:use",
                    risk=risk,
                    source="module",
                    target=tool_name,
                    module_id=module.id,
                )
            )
    if "connectors:use" in granted:
        for connector in session.scalars(
            sqlalchemy.select(models.Connector).where(
                models.Connector.enabled,
                sqlalchemy.or_(
                    models.Connector.owner_user_id.is_(None),
                    models.Connector.owner_user_id == user.id,
                ),
            )
        ):
            for spec in connector.tools:
                description = spec.get("description") or ""
                tools.append(
                    Tool(
                        name=f"mcp.{connector.name}.{spec['name']}",
                        title=spec.get("title") or spec["name"],
                        description=description,
                        about=_first_paragraph(description),
                        input_schema=spec.get("input_schema")
                        or {"type": "object", "properties": {}},
                        permission="connectors:use",
                        risk="read"
                        if spec["name"] in connector.read_tools
                        else "write",
                        source="connector",
                        target=spec["name"],
                        connector_id=connector.id,
                    )
                )
    return tools


def plain(text: str, limit: int) -> str:
    """Returns text from outside Bloom as one line people can trust.

    Whitespace becomes single spaces; control, bidi and other invisible
    characters go; longer than `limit`, it ends in "…".
    """
    text = " ".join(
        "".join(
            " " if c.isspace() else c
            for c in text
            if c.isspace() or unicodedata.category(c) not in _HIDDEN
        ).split()
    )
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _first_paragraph(description: str) -> str:
    """Returns what a tool does: its description's opening paragraph."""
    return plain(
        _PARAGRAPH.split(description.replace("\r\n", "\n").strip(), 1)[0],
        _MAX_ABOUT,
    )


def search(tools: Iterable[Tool], query: str, limit: int) -> list[Tool]:
    """Ranks tools by how well their name, title and description match.

    Args:
        tools: The tools to rank.
        query: Words to look for; empty lists every tool by name.
        limit: The most tools to return.

    Returns:
        The best matches first; tools matching no word are left out.
    """
    words = _SEARCH_WORD.findall(query.lower())
    if not words:
        return sorted(tools, key=lambda tool: tool.name)[:limit]
    scored = []
    for tool in tools:
        name, title = tool.name.lower(), tool.title.lower()
        description = tool.description.lower()
        score = sum(
            3 * (word in name) + 2 * (word in title) + (word in description)
            for word in words
        )
        if score:
            scored.append((-score, tool.name, tool))
    return [tool for _, _, tool in sorted(scored)[:limit]]


def grants(session: orm.Session, user_id: uuid.UUID) -> dict[str, str]:
    """Returns a user's agent grants: permission to mode."""
    return {
        grant.permission: grant.mode
        for grant in session.scalars(
            sqlalchemy.select(models.AgentGrant).where(
                models.AgentGrant.user_id == user_id
            )
        )
    }


def tainted(session: orm.Session, user_id: uuid.UUID, run_id: str) -> bool:
    """Says whether a connector's result has entered a run of a user's."""
    return bool(
        session.scalar(
            sqlalchemy.select(
                sqlalchemy.exists().where(
                    models.ToolCall.user_id == user_id,
                    models.ToolCall.run_id == run_id,
                    models.ToolCall.tool.startswith("mcp."),
                    models.ToolCall.outcome == "ok",
                )
            )
        )
    )


def decide(  # noqa: PLR0913 (each is one input of the decision)
    granted: frozenset[str],
    tool: Tool,
    agent: bool,
    grant: str | None,
    is_tainted: bool,
    *,
    read_only: bool = False,
) -> tuple[str, str | None]:
    """Decides whether a call runs, asks the user first, or is refused.

    Args:
        granted: The permissions of the user's role.
        tool: The tool.
        agent: Whether a module or an access token calls for the user,
            rather than the user themself.
        grant: The user's agent grant for the tool's permission, if set.
        is_tainted: Whether the run has read anything from a connector.
        read_only: Whether the caller is an access token that only reads.

    Returns:
        `allow`, `ask` or `deny`, and for `deny` the code of the refusal.
    """
    if tool.permission not in granted:
        return "deny", "permission_denied"
    if read_only and tool.risk != "read":
        return "deny", "token_read_only"
    if not agent:
        return "allow", None
    if "agent:use" not in granted:
        return "deny", "agent_not_allowed"
    mode = grant or ("allow" if tool.risk == "read" else "ask")
    if mode == "deny":
        return "deny", "agent_denied"
    if tool.risk == "destructive" or (is_tainted and tool.risk != "read"):
        mode = "ask"
    return mode, None


def redact(value: Any) -> Any:
    """Returns arguments with the values of secret-looking fields hidden.

    An address keeps its place but not the user and password it carries.
    """
    if isinstance(value, dict):
        return {
            key: "[redacted]" if _SECRET.search(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str) and "@" in value and "://" in value:
        with contextlib.suppress(ValueError):
            return registry.public_url(value)
    return value


async def _call_core(
    app: fastapi.FastAPI,
    operation: _Operation,
    args: dict[str, Any],
    session_id: uuid.UUID,
) -> tuple[bool, Any]:
    """Runs a core route in process, as the user of a session."""
    path, query = operation.path, {}
    body: Any = None
    for name, value in args.items():
        where = operation.locations.get(name)
        if where == "path":
            segment = urllib.parse.quote(str(value), safe="")
            path = path.replace(f"{{{name}}}", segment)
        elif where == "query":
            query[name] = (
                str(value).lower() if isinstance(value, bool) else value
            )
        elif where == "body":
            body = {**(body or {}), name: value}
        elif where == "whole":
            body = value
    if body is None and "body" in operation.locations.values():
        body = {}

    async def acting(scope: dict, receive: Any, send: Any) -> None:
        await app({**scope, deps.ACTING_SESSION: session_id}, receive, send)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=acting), base_url="http://core"
    ) as client:
        response = await client.request(
            operation.method,
            path,
            params=query,
            json=body if body is not None else None,
        )
    return _outcome(response)


def _outcome(response: httpx.Response) -> tuple[bool, Any]:
    """Reads a tool's HTTP answer: its JSON, or its problem's detail."""
    try:
        content = response.json() if response.content else None
    except ValueError:
        content = response.text
    if response.is_success:
        return True, content
    if isinstance(content, dict) and "detail" in content:
        return False, f"{content['detail']} ({content.get('code', 'error')})"
    return False, f"The tool failed with HTTP {response.status_code}."


async def _call_module(
    app: fastapi.FastAPI, tool: Tool, args: dict[str, Any], user: models.User
) -> tuple[bool, Any]:
    """Runs a module's tool, starting the module if it is idle."""
    module_registry: registry.Registry = app.state.registry
    module_supervisor: supervisor.Supervisor = app.state.supervisor
    module = module_registry.get(tool.module_id or "")
    if module is None or module.manifest is None:
        return False, "The module of this tool is no longer installed."
    # Not a person's request: a module calling tools, its own or another's,
    # must not keep itself up past `UNATTENDED`.
    try:
        client = await module_supervisor.acquire(module, attended=False)
    except supervisor.StartError as e:
        return False, str(e)
    try:
        response = await client.post(
            f"/_bloom/tools/{tool.target}",
            json=args,
            headers=deps.identity_headers(user),
        )
    except httpx.HTTPError:
        return False, "The module stopped while running the tool. See its logs."
    finally:
        module_supervisor.release(module.id, attended=False)
    return _outcome(response)


def connector_access(
    session: orm.Session, connector_id: uuid.UUID
) -> tuple[str, str | None, bool] | None:
    """Returns how to reach a connector: URL, secret, private access.

    It may be on a private network if its owner manages connectors, or it
    is shared, which only they can do.

    Raises:
        connectors.ConnectorError: Its secret cannot be read.
    """
    connector = session.get(models.Connector, connector_id)
    if connector is None or not connector.enabled:
        return None
    secret = None
    if connector.secret_encrypted is not None:
        secret = connectors.decrypt(
            config.get_settings().secret_key, connector.secret_encrypted
        )
    owner = (
        session.get(models.User, connector.owner_user_id)
        if connector.owner_user_id
        else None
    )
    private = owner is None or "connectors:manage" in deps.permissions_of(
        owner.role
    )
    return connector.url, secret, private


async def run(
    app: fastapi.FastAPI,
    tool: Tool,
    args: dict[str, Any],
    user_session: models.Session,
    access: tuple[str, str | None, bool] | None = None,
) -> tuple[bool, Any, int]:
    """Runs a tool as the user of a session.

    Args:
        app: Core.
        tool: The tool.
        args: Its arguments, already checked against its schema.
        user_session: The session to act in.
        access: For a connector tool, from `connector_access`.

    Returns:
        Whether it succeeded, its result (or what went wrong, for people),
        and how long it took in milliseconds.
    """
    started = time.monotonic()
    if tool.source == "core":
        ok, result = await _call_core(
            app, _core(app)[1][tool.name], args, user_session.id
        )
    elif tool.source == "module":
        ok, result = await _call_module(app, tool, args, user_session.user)
    elif access is None:
        ok, result = False, "The connector was removed or turned off."
    else:
        try:
            ok, result = await connectors.call_tool(*access, tool.target, args)
        except connectors.ConnectorError as e:
            ok, result = False, str(e)
    return ok, result, int((time.monotonic() - started) * 1000)


def deny_waiting(session: orm.Session, module_id: str) -> list[models.ToolCall]:
    """Denies a module's calls that wait for approval: its process stopped.

    Nothing of it waits for them any more; approved, they would run for a
    run that has ended.

    Args:
        session: The database session; this commits.
        module_id: The module.

    Returns:
        The calls denied.
    """
    calls = list(
        session.scalars(
            sqlalchemy.select(models.ToolCall)
            .where(
                models.ToolCall.actor == module_id,
                models.ToolCall.outcome == "awaiting_approval",
            )
            .with_for_update()
        )
    )
    for call in calls:
        call.outcome, call.args = "denied", None
        call.error = "The module stopped before you answered."
    session.commit()
    return calls


def view(call: models.ToolCall, tool: Tool | None) -> schemas.ToolCall:
    """Describes a tool call; title, description and risk are core's."""
    description, about = (tool.description, tool.about) if tool else ("", "")
    if call.note:
        description = f"{description}\n\n{call.note}"
        about = f"{about} {call.note}".strip()
    return schemas.ToolCall(
        id=call.id,
        tool=call.tool,
        title=tool.title if tool else call.tool,
        description=description,
        about=about,
        target=call.target,
        risk=call.risk,
        args=call.args_redacted,
        status=call.outcome,
        result=call.result if call.outcome == "ok" else None,
        error=call.error,
        run_id=call.run_id,
        actor=call.actor,
        at=call.at,
        expires_at=call.expires_at,
    )


def find(
    app: fastapi.FastAPI, session: orm.Session, user: models.User, name: str
) -> Tool | None:
    """Returns a tool the user's permissions let them call, by name."""
    return next(
        (tool for tool in available(app, session, user) if tool.name == name),
        None,
    )


def not_found(name: str) -> problems.ApiError:
    """Returns the error for a tool the caller cannot see."""
    return problems.ApiError(
        http.HTTPStatus.NOT_FOUND,
        "tool_not_found",
        f"There is no tool {name!r} you may call. List them with GET /tools.",
    )


async def _model_name(app: fastapi.FastAPI, **find: str) -> str | None:
    """Returns a model's name, found by `variant`, `instance` or `download`.

    A cloud model (`<provider>:<model>`) is named by its id at the
    provider; None if the model manager does not know it.
    """
    client = app.state.models_client
    variant = find.get("variant")
    if variant and ":" in variant:
        return variant.partition(":")[2]
    if "instance" in find:
        loaded = await model_manager.call(client, "GET", "/loaded")
        found = next((i for i in loaded if i["id"] == find["instance"]), {})
        variant = found.get("variant") or found.get("model")
    elif "download" in find:
        downloads = await model_manager.call(client, "GET", "/downloads")
        found = next((d for d in downloads if d["id"] == find["download"]), {})
        variant = found.get("variant")
    if not variant:
        return None
    catalog = manager_schemas.CatalogOut.model_validate(
        await model_manager.call(client, "GET", "/catalog")
    )
    return next(
        (
            model.name
            for model in catalog.models
            if model.id == variant
            or any(v.id == variant for v in model.variants)
        ),
        None,
    )


async def _named(app: fastapi.FastAPI, args: dict[str, Any]) -> str | None:
    """Names what a call of a core tool acts on, from the ids it is given."""
    module_id = args.get("module_id")
    if isinstance(module_id, str):
        module = app.state.registry.get(module_id)
        return (
            module.manifest.bloom.name if module and module.manifest else None
        )
    finders = {
        "variant": "variant",
        "variant_id": "variant",
        "instance_id": "instance",
        "download_id": "download",
    }
    for arg, finder in finders.items():
        if isinstance(args.get(arg), str):
            return await _model_name(app, **{finder: args[arg]})
    provider_id = args.get("provider_id")
    if isinstance(provider_id, str):
        provider = await model_manager.call(
            app.state.models_client,
            "GET",
            f"/providers/{urllib.parse.quote(provider_id, safe='')}",
        )
        name = provider.get("name") if isinstance(provider, dict) else None
        return name if isinstance(name, str) else None
    source = args.get("source")
    if isinstance(source, str):
        return _place(registry.public_url(source))
    return None


def _place(source: str) -> str:
    """Names a module's source by where it points: host and path's end.

    A long address keeps its host and last segment, so a cut never hides
    where it points.
    """
    parts = urllib.parse.urlsplit(source)
    if not parts.hostname:
        return source if len(source) <= _MAX_TARGET else f"…{source[-47:]}"
    path = parts.path.strip("/").removesuffix(".git")
    place = f"{parts.hostname}/{path}".rstrip("/")
    if len(place) > _MAX_TARGET:
        place = f"{parts.hostname}/…/{path.rsplit('/', 1)[-1]}"
    return place


def naming_arg(args: dict[str, Any]) -> str | None:
    """Returns the argument that names what a call acts on, if one does.

    What a call is refused or found invalid with is named by this alone:
    core looks nothing up for a call it does not run.
    """
    for key in [key for key in _NAMING_ARGS if key in args] + list(args):
        value = args[key]
        if _SECRET.search(key) or isinstance(value, bool):
            continue
        if (isinstance(value, str) and value) or isinstance(value, int):
            return str(value)
    return None


def as_target(text: str | None) -> str | None:
    """Returns what names a call as the approval dialog quotes it.

    Args:
        text: The name, often from outside Bloom.

    Returns:
        One line of at most `_MAX_TARGET` characters, or None if empty.
    """
    # The dialog quotes it with “ ”: its own would end the quote early.
    text = (text or "").replace("“", '"').replace("”", '"')
    return plain(text, _MAX_TARGET) or None


async def target_of(
    app: fastapi.FastAPI, name: str, args: dict[str, Any]
) -> str | None:
    """Names what a call acts on, in people's words.

    Core's tools name a module, a model or a provider by its name, looked
    up from the id they are given; any other call by its naming argument
    (a title, name, path, …), else its first short one. Only for a call
    whose tool was found and permitted: the lookups use core's access.

    Args:
        app: Core, whose state holds the registry and the model manager.
        name: The tool's name.
        args: The call's arguments.

    Returns:
        The name, as `as_target` gives it.
    """
    found = None
    if name.startswith("core."):
        # A label never fails a call: if the lookup does, the call is named
        # by its arguments below.
        with contextlib.suppress(Exception):
            found = await _named(app, args)
    return as_target(found or naming_arg(args))
