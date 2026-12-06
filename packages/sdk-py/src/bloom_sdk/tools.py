"""Tools: offer your own with `@app.tool`, call any with `app.tools`.

A module offers tools that the assistant (or a person) can call:

    @app.tool(risk="read")
    async def count_notes(user: bloom_sdk.User, tag: str = "") -> int:
        \"\"\"Counts the user's notes, optionally with a tag.\"\"\"
        ...

Core lists them as `<module>.<function name>` once the module has started,
starts the module when one is called, and checks every call against the
user's permissions; the module needs nothing in its manifest for this.

A module with `permissions = ["tools"]` may also call tools, for the user
whose request it is serving:

    found = await app.tools.search(user, "disk space")
    call = await app.tools.call(user, "core.models_get_storage", {})
"""

from collections.abc import Awaitable, Callable
import dataclasses
import datetime
import http
import inspect
import re
import typing
from typing import Any, Literal

import fastapi
from fastapi import encoders
import pydantic

from bloom_sdk import core as core_lib
from bloom_sdk import users

Risk = Literal["read", "write", "destructive"]
Status = Literal[
    "awaiting_approval",
    "running",
    "ok",
    "error",
    "denied",
    "expired",
    "invalid",
]
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
# How long one `wait` asks core to hold its answer; core allows up to 60.
_WAIT_SECONDS = 30


class Tool(pydantic.BaseModel):
    """A tool, as core describes it.

    Attributes:
        name: `core.<operation id>`, `<module>.<tool>` or
            `mcp.<connector>.<tool>`.
        title: A short label, for people.
        description: What it does.
        input_schema: JSON Schema of its arguments, an object.
        permission: The permission it needs.
        risk: `read`, `write` or `destructive`.
        source: `core`, `module` or `connector`.
    """

    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    permission: str
    risk: Risk
    source: str


class ToolList(list[Tool]):
    """Tools found by `Tools.search`."""

    def as_openai(self) -> list[dict[str, Any]]:
        """Returns the tools in the OpenAI `tools` format.

        OpenAI function names allow only letters, digits, `_` and `-`, so
        each name is `openai_name(tool.name)`; map them back with that.
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": openai_name(tool.name),
                    "description": tool.description or tool.title,
                    "parameters": tool.input_schema,
                },
            }
            for tool in self
        ]


def openai_name(name: str) -> str:
    """Returns a tool's name as OpenAI function names allow it."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:64]


class Call(pydantic.BaseModel):
    """A call of a tool, as core recorded it.

    Attributes:
        id: Its id: approve or deny it with this.
        tool: The tool's name.
        title: The tool's title, from core.
        description: The tool's description, from core.
        about: What the tool does, one sentence for people, from core.
        target: What the call acts on, in people's words, from core.
        risk: The tool's risk.
        args: The arguments, with secret-looking values redacted.
        status: `awaiting_approval`, `running`, `ok`, `error`, `denied`,
            `expired` or `invalid`.
        result: What the tool returned, when `ok`.
        error: What went wrong, for people.
        run_id: The run it belongs to.
        expires_at: Until when it may be approved, while it waits.
    """

    id: str
    tool: str
    title: str
    description: str
    about: str = ""
    target: str | None = None
    risk: Risk
    args: dict[str, Any]
    status: Status
    result: Any = None
    error: str | None = None
    run_id: str | None = None
    expires_at: datetime.datetime | None = None


@dataclasses.dataclass(frozen=True)
class _Offered:
    """A tool the module offers."""

    name: str
    title: str
    description: str
    risk: Risk
    arguments: type[pydantic.BaseModel]
    function: Callable[..., Awaitable[Any]]
    # The parameter that takes the arguments model whole, if there is one.
    model_parameter: str | None
    user_parameter: str | None


def _is_user(hint: Any) -> bool:
    if typing.get_origin(hint) is typing.Annotated:
        hint = typing.get_args(hint)[0]
    return hint is users.UserInfo


def describe(
    function: Callable[..., Awaitable[Any]], risk: Risk, name: str | None
) -> _Offered:
    """Reads a tool from an async function's signature and docstring.

    Args:
        function: The tool.
        risk: Its risk.
        name: Its name; the function's name if None.

    Returns:
        Its description.

    Raises:
        TypeError: The function cannot be a tool.
    """
    name = name or function.__name__
    if not _NAME.match(name):
        raise TypeError(
            f"Tool name {name!r} must be lowercase letters, digits and _."
        )
    if not inspect.iscoroutinefunction(function):
        raise TypeError(f"Tool {name!r} must be an async function.")
    if risk not in typing.get_args(Risk):
        raise TypeError(f"Tool {name!r}: risk must be one of {Risk}.")
    hints = typing.get_type_hints(function, include_extras=True)
    fields: dict[str, Any] = {}
    user_parameter = None
    for parameter in inspect.signature(function).parameters.values():
        hint = hints.get(parameter.name, Any)
        if _is_user(hint):
            user_parameter = parameter.name
            continue
        default = (
            ...
            if parameter.default is inspect.Parameter.empty
            else parameter.default
        )
        fields[parameter.name] = (hint, default)
    model_parameter = None
    if len(fields) == 1:
        ((only, (hint, _)),) = fields.items()
        if inspect.isclass(hint) and issubclass(hint, pydantic.BaseModel):
            model_parameter, arguments = only, hint
    if model_parameter is None:
        arguments = pydantic.create_model(
            f"{name}_arguments",
            __config__=pydantic.ConfigDict(extra="forbid"),
            **fields,
        )
    description = inspect.getdoc(function) or ""
    return _Offered(
        name=name,
        title=name.replace("_", " ").capitalize(),
        description=description,
        risk=risk,
        arguments=arguments,
        function=function,
        model_parameter=model_parameter,
        user_parameter=user_parameter,
    )


def routes(app: fastapi.FastAPI, offered: dict[str, _Offered]) -> None:
    """Serves the module's tools to core at `/_bloom/tools`."""

    def list_offered() -> list[dict[str, Any]]:
        return [
            {
                "name": tool.name,
                "title": tool.title,
                "description": tool.description,
                "risk": tool.risk,
                "input_schema": tool.arguments.model_json_schema(),
            }
            for tool in offered.values()
        ]

    async def run(name: str, request: fastapi.Request) -> Any:
        tool = offered.get(name)
        if tool is None:
            return _problem(
                http.HTTPStatus.NOT_FOUND,
                "tool_not_found",
                f"This module has no tool {name!r}.",
            )
        try:
            arguments = tool.arguments.model_validate_json(
                await request.body() or b"{}"
            )
        except pydantic.ValidationError as e:
            return _problem(
                http.HTTPStatus.UNPROCESSABLE_ENTITY,
                "invalid_arguments",
                f"The arguments of {name} are invalid: {e}",
            )
        if tool.model_parameter is not None:
            kwargs = {tool.model_parameter: arguments}
        else:
            kwargs = dict(arguments)
        if tool.user_parameter is not None:
            kwargs[tool.user_parameter] = users.current_user(request)
        return encoders.jsonable_encoder(await tool.function(**kwargs))

    app.add_api_route("/_bloom/tools", list_offered, include_in_schema=False)
    app.add_api_route(
        "/_bloom/tools/{name}",
        run,
        methods=["POST"],
        include_in_schema=False,
    )


def _problem(status: int, code: str, detail: str) -> fastapi.Response:
    return fastapi.responses.JSONResponse(
        {"status": status, "code": code, "detail": detail},
        status_code=status,
        media_type="application/problem+json",
    )


class Tools:
    """Calls tools through core, for the user a request is served for.

    Needs `permissions = ["tools"]` in the manifest. Every call is checked
    against that user's permissions and agent grants, at the time it is
    made; some wait for the user's approval.
    """

    def __init__(self, core: core_lib.Core) -> None:
        self._core = core

    def _headers(self, user: users.UserInfo) -> dict[str, str]:
        if not user.delegation:
            raise core_lib.BloomError(
                "This request carries no delegation, so the module cannot "
                "call tools for its user. Add 'tools' to permissions in "
                "[tool.bloom], and call tools only while serving the user's "
                "request.",
                code="delegation_missing",
            )
        return {"X-Bloom-Delegation": user.delegation}

    async def search(
        self, user: users.UserInfo, q: str = "", limit: int = 20
    ) -> ToolList:
        """Finds the tools the user lets the module call, best match first.

        Args:
            user: The user being served.
            q: Words to look for; empty lists every tool by name.
            limit: The most tools to return.

        Returns:
            The tools.

        Raises:
            bloom_sdk.BloomError: Core refused or is unreachable.
        """
        response = await self._core.request(
            "GET",
            "/tools",
            params={"q": q, "limit": limit},
            headers=self._headers(user),
        )
        return ToolList(Tool.model_validate(tool) for tool in response.json())

    async def call(
        self,
        user: users.UserInfo,
        name: str,
        args: dict[str, Any],
        *,
        run_id: str | None = None,
    ) -> Call:
        """Calls a tool for the user.

        Args:
            user: The user being served.
            name: The tool's name.
            args: Its arguments.
            run_id: The run the call belongs to: once a connector's
                result has entered a run, its later writes always ask.

        Returns:
            The call: `ok` or `error`, or `awaiting_approval`; then
            `wait` for it.

        Raises:
            bloom_sdk.BloomError: Refused (`code` is `permission_denied`,
                `agent_not_allowed` or `agent_denied`, status 403), invalid
                arguments (`invalid_arguments`, 422), or core is
                unreachable.
        """
        response = await self._core.request(
            "POST",
            f"/tools/{name}/calls",
            json={"args": args, "run_id": run_id},
            headers=self._headers(user),
        )
        return Call.model_validate(response.json())

    async def wait(self, user: users.UserInfo, call: Call) -> Call:
        """Waits until a call is no longer awaiting approval or running.

        The user has ten minutes to approve it; then it is `expired`.

        Args:
            user: The user being served.
            call: The call.

        Returns:
            The call as it ended.

        Raises:
            bloom_sdk.BloomError: Core refused or is unreachable.
        """
        while call.status in ("awaiting_approval", "running"):
            response = await self._core.request(
                "GET",
                f"/tools/calls/{call.id}",
                params={"wait": _WAIT_SECONDS},
                headers=self._headers(user),
            )
            call = Call.model_validate(response.json())
        return call

    async def withdraw(self, user: users.UserInfo, call_id: str) -> Call:
        """Takes back a call of the module's that waits for approval.

        For a run that stopped: the user is no longer asked, and the call
        never runs. It ends `denied`.

        Args:
            user: The user being served.
            call_id: The call's id.

        Returns:
            The call as it ended.

        Raises:
            bloom_sdk.BloomError: It no longer waits (`code`
                `not_awaiting_approval`, 409), is not the module's, or core
                is unreachable.
        """
        response = await self._core.request(
            "POST",
            f"/tools/calls/{call_id}/withdraw",
            headers=self._headers(user),
        )
        return Call.model_validate(response.json())
