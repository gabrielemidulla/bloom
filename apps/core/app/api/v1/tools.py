"""The tool gateway: list and call tools, approve calls, read the audit log.

A user, with their own session, acts as themself: their permissions decide.
Agents act for a user: a module with the `tools` permission, with its
module token and the `X-Bloom-Delegation` token core gave it with a user's
request, and a personal access token (an MCP client, see `app.api.mcp`).
For them the user's permissions, agent grants and the tool's risk decide,
and some calls wait for the user's approval.
"""

import asyncio
import dataclasses
import datetime
import http
from typing import Annotated, Any
import uuid

import fastapi
from fastapi import concurrency
import jsonschema
import sqlalchemy
from sqlalchemy import orm

from app import connectors
from app import delegations
from app import deps
from app import models
from app import problems
from app import registry
from app import schemas
from app import supervisor
from app import tools
from app.api.v1 import module_api

router = fastapi.APIRouter(tags=["tools"])

APPROVAL_TTL = datetime.timedelta(minutes=10)
_MAX_WAIT_SECONDS = 60
_POLL_SECONDS = 0.5
_AUDIT_MAX = 200


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


@dataclasses.dataclass(frozen=True)
class Caller:
    """Who calls the gateway.

    Attributes:
        session: The user session whose authority is used: theirs, or an
            access token of theirs.
        module_id: The module acting for the user, if one is.
    """

    session: models.Session
    module_id: str | None

    @property
    def user(self) -> models.User:
        """The user whose authority is used."""
        return self.session.user

    @property
    def agent(self) -> bool:
        """Whether someone acts for the user: a module or an access token."""
        return self.module_id is not None or self.session.kind == "token"

    @property
    def actor(self) -> str:
        """`user`, the acting module's id, or `token:<name> (<client>)`."""
        if self.module_id is not None:
            return self.module_id
        if self.session.kind != "token":
            return "user"
        client = self.session.client_name
        return f"token:{self.session.name}" + (f" ({client})" if client else "")


def _find_caller(
    request: fastapi.Request,
    session: orm.Session,
    module_supervisor: supervisor.Supervisor,
    module_registry: registry.Registry,
) -> Caller:
    module_id = deps.calling_module(request, module_supervisor)
    if module_id is None:
        user_session = deps.find_session(request, session)
        if user_session is None:
            raise deps.not_signed_in()
        return Caller(user_session, None)
    module_api.require_permission(module_registry, module_id, "tools")
    delegation = delegations.find(
        session, request.headers.get("x-bloom-delegation", ""), module_id
    )
    if delegation is None:
        raise problems.ApiError(
            http.HTTPStatus.FORBIDDEN,
            "delegation_invalid",
            "A module calls tools only for the user whose request it is "
            "serving: send the X-Bloom-Delegation header core added to that "
            "request. It ends 15 minutes after its last use, or when the "
            "user signs out.",
        )
    user_session = session.get(models.Session, delegation.session_id)
    assert user_session is not None
    return Caller(user_session, module_id)


async def get_caller(
    request: fastapi.Request,
    session: deps.DbSession,
    module_supervisor: deps.Supervisor,
    module_registry: deps.Registry,
) -> Caller:
    """Returns the caller: a user, or a module acting for one.

    Raises:
        problems.ApiError: Neither signed in nor a module with a valid
            delegation.
    """
    return await concurrency.run_in_threadpool(
        _find_caller, request, session, module_supervisor, module_registry
    )


ToolCaller = Annotated[Caller, fastapi.Depends(get_caller)]


def visible(
    app: fastapi.FastAPI, session: orm.Session, caller: Caller
) -> list[tools.Tool]:
    """The tools the caller could call now: an agent sees no denied ones."""
    found = tools.available(app, session, caller.user)
    if not caller.agent:
        return found
    granted = deps.permissions_of(caller.user.role)
    user_grants = tools.grants(session, caller.user.id)
    return [
        tool
        for tool in found
        if tools.decide(
            granted,
            tool,
            True,
            user_grants.get(tool.permission),
            False,
            read_only=not caller.session.allow_write,
        )[0]
        != "deny"
    ]


@router.get("/tools")
async def list_tools(
    request: fastapi.Request,
    caller: ToolCaller,
    session: deps.DbSession,
    q: str = "",
    limit: Annotated[int, fastapi.Query(ge=1, le=500)] = 50,
) -> list[schemas.Tool]:
    """Lists the tools the caller could call now, best matches of `q` first.

    Without `q`, every such tool, by name. A module acting for a user does
    not see the tools the user's agent grants deny.
    """
    found = await concurrency.run_in_threadpool(
        visible, request.app, session, caller
    )
    return [tool.view() for tool in tools.search(found, q, limit)]


def _record(session: orm.Session, **fields: Any) -> models.ToolCall:
    call = models.ToolCall(at=_now(), **fields)
    session.add(call)
    session.commit()
    return call


def _prepare(  # noqa: PLR0913 (each is one input of the decision)
    app: fastapi.FastAPI,
    session: orm.Session,
    caller: Caller,
    body: schemas.ToolCallRequest,
    record: dict[str, Any],
    raised: tuple[str, str] | None,
) -> tuple[tools.Tool, str, Any]:
    """Finds the tool and decides; records refused and invalid calls.

    `record` is what every audit entry of the call has; `raised` is the
    call's own risk and note, from `tools.CALL_RISKS`.

    Returns:
        The tool, the decision (`allow` or `ask`) and, for a connector tool,
        how to reach it.

    Raises:
        problems.ApiError: No such tool, refused, or invalid arguments.
    """
    user, name = caller.user, record["tool"]
    tool = tools.find(app, session, user, name)
    granted = deps.permissions_of(user.role)
    if tool is None:
        # A tool the user's role does not reach is listed nowhere, so it is
        # refused like an unknown one; both are audited.
        _record(
            session,
            **record,
            risk="read",
            decision="deny",
            outcome="denied",
            error="No such tool for this user.",
        )
        raise tools.not_found(name)
    if raised:
        tool = dataclasses.replace(tool, risk=raised[0])
    decision, code = tools.decide(
        granted,
        tool,
        caller.agent,
        tools.grants(session, user.id).get(tool.permission),
        bool(body.run_id) and tools.tainted(session, user.id, body.run_id),
        read_only=not caller.session.allow_write,
    )
    record = {**record, "risk": tool.risk}
    if decision == "deny":
        details = {
            "permission_denied": deps.forbidden(tool.permission).detail,
            "agent_not_allowed": (
                "Your role does not let the assistant act for you "
                "('agent:use'). Ask someone who manages people."
            ),
            "agent_denied": (
                f"You do not let the assistant use {tool.permission!r}. "
                "Change it in your agent settings."
            ),
            "token_read_only": (
                "This access token may only use tools that read, so it "
                "cannot ask you to approve a change. To let this client ask "
                "for changes you approve in Bloom, create a token with write "
                "access under Settings, Access tokens."
            ),
        }
        _record(
            session,
            **record,
            decision="deny",
            outcome="denied",
            error=details[code],
        )
        raise problems.ApiError(http.HTTPStatus.FORBIDDEN, code, details[code])
    validator = jsonschema.Draft202012Validator(tool.input_schema)
    errors = [
        problems.FieldError(
            loc=["body", "args", *error.absolute_path], message=error.message
        )
        for error in validator.iter_errors(body.args)
    ]
    if errors:
        _record(
            session,
            **record,
            decision=decision,
            outcome="invalid",
            error="; ".join(error.message for error in errors),
        )
        raise problems.ApiError(
            http.HTTPStatus.UNPROCESSABLE_CONTENT,
            "invalid_arguments",
            f"The arguments do not fit {name}'s input schema: "
            f"{'; '.join(e.message for e in errors)}. Fix them and call "
            "again.",
            errors=errors,
        )
    access = None
    if tool.connector_id is not None:
        try:
            access = tools.connector_access(session, tool.connector_id)
        except connectors.ConnectorError as e:
            raise problems.ApiError(
                http.HTTPStatus.CONFLICT, "connector_unusable", str(e)
            ) from e
    return tool, decision, access


def _publish(
    app: fastapi.FastAPI,
    event: str,
    call: schemas.ToolCall,
    user_id: uuid.UUID,
) -> None:
    app.state.broker.publish(
        schemas.Event(type=event, data=call.model_dump(mode="json")),
        user_id=user_id,
    )


async def submit(
    app: fastapi.FastAPI,
    session: orm.Session,
    caller: Caller,
    name: str,
    body: schemas.ToolCallRequest,
) -> schemas.ToolCall:
    """Runs a call, or queues it for the user's approval, and audits it.

    Raises:
        problems.ApiError: No such tool, refused, or invalid arguments.
    """
    call_risk = tools.CALL_RISKS.get(name)
    raised = await call_risk(app, body.args) if call_risk else None
    record = {
        "user_id": caller.user.id,
        "actor": caller.actor,
        "run_id": body.run_id,
        "tool": name,
        "target": tools.as_target(tools.naming_arg(body.args)),
        "args_redacted": tools.redact(body.args),
        "note": raised[1] if raised else None,
    }
    tool, decision, access = await concurrency.run_in_threadpool(
        _prepare, app, session, caller, body, record, raised
    )
    record |= {
        "risk": tool.risk,
        "decision": decision,
        "target": await tools.target_of(app, name, body.args),
    }
    if decision == "ask":
        call = await concurrency.run_in_threadpool(
            _record,
            session,
            **record,
            args=body.args,
            outcome="awaiting_approval",
            session_id=caller.session.id,
            expires_at=_now() + APPROVAL_TTL,
        )
        view = tools.view(call, tool)
        _publish(app, "tool.approval_requested", view, caller.user.id)
        return view
    ok, result, ms = await tools.run(
        app, tool, body.args, caller.session, access
    )
    call = await concurrency.run_in_threadpool(
        _record,
        session,
        **record,
        outcome="ok" if ok else "error",
        result=result if ok else None,
        error=None if ok else str(result),
        ms=ms,
    )
    return tools.view(call, tool)


@router.post(
    "/tools/{name}/calls",
    responses={
        http.HTTPStatus.ACCEPTED: {
            "model": schemas.ToolCall,
            "description": "Waiting for the user's approval.",
        }
    },
)
async def call_tool(
    name: str,
    body: schemas.ToolCallRequest,
    request: fastapi.Request,
    response: fastapi.Response,
    caller: ToolCaller,
    session: deps.DbSession,
) -> schemas.ToolCall:
    """Calls a tool; or, for an agent, asks the user first.

    Answers 200 with the result (`status` `ok` or `error`), or 202 with
    `status` `awaiting_approval` when the user must approve it: wait for
    it with `GET /tools/calls/{id}?wait=`. 403 if it is refused, 422 if
    the arguments do not fit the tool's schema. A user calling with their
    own session acts as themself and is never asked; an access token acts
    as an agent, and one without write access only reads.
    """
    view = await submit(request.app, session, caller, name, body)
    if view.status == "awaiting_approval":
        response.status_code = http.HTTPStatus.ACCEPTED
    return view


def _own_call(
    session: orm.Session, call_id: uuid.UUID, user: models.User
) -> models.ToolCall:
    call = session.get(models.ToolCall, call_id)
    if call is None or call.user_id != user.id:
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "tool_call_not_found",
            "There is no such tool call of yours.",
        )
    return call


def _expire(session: orm.Session, call: models.ToolCall) -> bool:
    """Marks a waiting call whose time ran out; says whether it did."""
    if call.outcome != "awaiting_approval" or (
        call.expires_at is not None and call.expires_at > _now()
    ):
        return False
    call.outcome, call.args = "expired", None
    call.error = "Nobody approved it in time."
    session.commit()
    return True


def _load(
    app: fastapi.FastAPI,
    session: orm.Session,
    call_id: uuid.UUID,
    user: models.User,
) -> tuple[models.ToolCall, tools.Tool | None, bool]:
    session.expire_all()
    call = _own_call(session, call_id, user)
    expired = _expire(session, call)
    return call, tools.find(app, session, user, call.tool), expired


@router.get("/tools/calls/{call_id}")
async def get_tool_call(
    call_id: uuid.UUID,
    request: fastapi.Request,
    caller: ToolCaller,
    session: deps.DbSession,
    wait: Annotated[int, fastapi.Query(ge=0, le=_MAX_WAIT_SECONDS)] = 0,
) -> schemas.ToolCall:
    """Returns a call of yours; with `wait`, once it is no longer waiting.

    `wait` holds the answer up to that many seconds while the call awaits
    approval. A call nobody approves within ten minutes ends `expired`.
    """
    return await await_call(request.app, session, call_id, caller.user, wait)


async def await_call(
    app: fastapi.FastAPI,
    session: orm.Session,
    call_id: uuid.UUID,
    user: models.User,
    seconds: float,
) -> schemas.ToolCall:
    """Returns a call of the user's once it no longer awaits approval.

    Or after `seconds`, still waiting.

    Raises:
        problems.ApiError: There is no such call of the user's.
    """
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        call, tool, expired = await concurrency.run_in_threadpool(
            _load, app, session, call_id, user
        )
        if expired:
            _publish(
                app, "tool.approval_resolved", tools.view(call, tool), user.id
            )
        if (
            call.outcome != "awaiting_approval"
            or asyncio.get_running_loop().time() >= deadline
        ):
            return tools.view(call, tool)
        await asyncio.sleep(_POLL_SECONDS)


def _claim(
    app: fastapi.FastAPI,
    session: orm.Session,
    call_id: uuid.UUID,
    user_session: models.Session,
    outcome: str,
) -> tuple[models.ToolCall, tools.Tool | None, Any]:
    """Takes a waiting call out of the queue, once, for the user's answer.

    Raises:
        problems.ApiError: Not theirs, no longer waiting, or expired.
    """
    user = user_session.user
    call = session.scalar(
        sqlalchemy.select(models.ToolCall)
        .where(models.ToolCall.id == call_id)
        .with_for_update()
    )
    if call is None or call.user_id != user.id:
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "tool_call_not_found",
            "There is no such tool call of yours.",
        )
    if _expire(session, call):
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "approval_expired",
            "Nobody approved this call within ten minutes, so it expired. "
            "Ask the assistant again.",
        )
    if call.outcome != "awaiting_approval":
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "not_awaiting_approval",
            f"This call is already {call.outcome}.",
        )
    tool = tools.find(app, session, user, call.tool)
    access = None
    if outcome == "approved":
        acting = (
            session.get(models.Session, call.session_id)
            if call.session_id
            else None
        )
        # Authority is checked again: the role may have changed since.
        if tool is None or acting is None:
            outcome = "denied"
            call.error = (
                "You may no longer call this tool, or the session that asked "
                "for it has ended."
            )
        elif tool.connector_id is not None:
            try:
                access = tools.connector_access(session, tool.connector_id)
            except connectors.ConnectorError as e:
                call.error, outcome = str(e), "error"
    call.approved_by = user.id
    call.outcome = "running" if outcome == "approved" else outcome
    if outcome == "denied" and call.error is None:
        call.error = "You denied it."
    args = call.args
    if outcome != "approved":
        call.args = None
    session.commit()
    return call, tool, (args, access)


def _finish(
    session: orm.Session, call: models.ToolCall, ok: bool, result: Any, ms: int
) -> None:
    call.outcome = "ok" if ok else "error"
    call.result = result if ok else None
    call.error = None if ok else str(result)
    call.ms = ms
    call.args = None
    session.commit()


@router.post("/tools/calls/{call_id}/approve")
async def approve_tool_call(
    call_id: uuid.UUID,
    request: fastapi.Request,
    user_session: deps.SignedInSession,
    session: deps.DbSession,
) -> schemas.ToolCall:
    """Approves a call the assistant asked you for, and runs it.

    Only you, signed in, can approve your calls; a module cannot. It runs
    with the arguments as they were when it asked, as you.
    """
    call, tool, (args, access) = await concurrency.run_in_threadpool(
        _claim, request.app, session, call_id, user_session, "approved"
    )
    if call.outcome == "running":
        assert tool is not None and args is not None
        acting = await concurrency.run_in_threadpool(
            session.get, models.Session, call.session_id
        )
        ok, result, ms = await tools.run(
            request.app, tool, args, acting, access
        )
        await concurrency.run_in_threadpool(
            _finish, session, call, ok, result, ms
        )
    view = tools.view(call, tool)
    _publish(request.app, "tool.approval_resolved", view, user_session.user_id)
    return view


@router.post("/tools/calls/{call_id}/deny")
async def deny_tool_call(
    call_id: uuid.UUID,
    request: fastapi.Request,
    user_session: deps.SignedInSession,
    session: deps.DbSession,
) -> schemas.ToolCall:
    """Denies a call the assistant asked you for; it never runs."""
    call, tool, _ = await concurrency.run_in_threadpool(
        _claim, request.app, session, call_id, user_session, "denied"
    )
    view = tools.view(call, tool)
    _publish(request.app, "tool.approval_resolved", view, user_session.user_id)
    return view


def _withdraw(
    session: orm.Session, call_id: uuid.UUID, caller: Caller
) -> models.ToolCall:
    """Takes a call its agent asked for out of the user's queue.

    Raises:
        problems.ApiError: Not the agent's, or no longer waiting.
    """
    call = session.scalar(
        sqlalchemy.select(models.ToolCall)
        .where(models.ToolCall.id == call_id)
        .with_for_update()
    )
    if call is None or call.user_id != caller.user.id or not caller.agent:
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "tool_call_not_found",
            "There is no such tool call of yours.",
        )
    if call.actor != caller.actor or call.outcome != "awaiting_approval":
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "not_awaiting_approval",
            f"This call is {call.outcome}, so it cannot be taken back.",
        )
    call.outcome, call.args = "denied", None
    call.error = "The assistant stopped before you answered."
    session.commit()
    return call


@router.post("/tools/calls/{call_id}/withdraw")
async def withdraw_tool_call(
    call_id: uuid.UUID,
    request: fastapi.Request,
    caller: ToolCaller,
    session: deps.DbSession,
) -> schemas.ToolCall:
    """Takes back a call you asked the user to approve; it never runs.

    For an agent whose run stopped: a module with a delegation, or an
    access token, on its own calls that still wait. It ends `denied`, and
    the user is no longer asked.
    """
    call = await concurrency.run_in_threadpool(
        _withdraw, session, call_id, caller
    )
    tool = await concurrency.run_in_threadpool(
        tools.find, request.app, session, caller.user, call.tool
    )
    view = tools.view(call, tool)
    _publish(request.app, "tool.approval_resolved", view, caller.user.id)
    return view


@router.get("/audit")
def list_audit(
    user: deps.CurrentUser,
    session: deps.DbSession,
    user_id: uuid.UUID | None = None,
    tool: str | None = None,
    run_id: str | None = None,
    outcome: schemas.ToolStatus | None = None,
    before: datetime.datetime | None = None,
    limit: Annotated[int, fastapi.Query(ge=1, le=_AUDIT_MAX)] = 50,
) -> schemas.AuditPage:
    """Lists tool calls, newest first, refused ones included.

    With `audit:read`, everyone's; otherwise your own. Filter by user,
    tool name (a prefix, e.g. `mcp.`), run or outcome; page with `before`.
    """
    query = sqlalchemy.select(models.ToolCall)
    if "audit:read" not in deps.permissions_of(user.role):
        query = query.where(models.ToolCall.user_id == user.id)
    if user_id is not None:
        query = query.where(models.ToolCall.user_id == user_id)
    if tool:
        query = query.where(models.ToolCall.tool.startswith(tool))
    if run_id:
        query = query.where(models.ToolCall.run_id == run_id)
    if outcome:
        query = query.where(models.ToolCall.outcome == outcome)
    if before is not None:
        query = query.where(models.ToolCall.at < before)
    calls = list(
        session.scalars(
            query.order_by(models.ToolCall.at.desc()).limit(limit + 1)
        )
    )
    return schemas.AuditPage(
        entries=[schemas.AuditEntry.model_validate(c) for c in calls[:limit]],
        next_before=calls[limit - 1].at if len(calls) > limit else None,
    )


@router.get("/agent/grants")
def get_agent_grants(
    user: deps.CurrentUser, session: deps.DbSession
) -> schemas.AgentGrants:
    """Returns how you let the assistant use your permissions."""
    return schemas.AgentGrants(
        grants=[
            schemas.AgentGrant(permission=permission, mode=mode)
            for permission, mode in sorted(
                tools.grants(session, user.id).items()
            )
        ],
        defaults={"read": "allow", "write": "ask", "destructive": "ask"},
    )


@router.put("/agent/grants", dependencies=[deps.NOT_A_TOKEN])
def update_agent_grants(
    body: list[schemas.AgentGrant],
    user: deps.CurrentUser,
    session: deps.DbSession,
) -> schemas.AgentGrants:
    """Replaces how you let the assistant use your permissions.

    A permission left out goes back to the defaults. Grants never add to
    what your role allows, and `allow` never skips asking for destructive
    tools.
    """
    session.execute(
        sqlalchemy.delete(models.AgentGrant).where(
            models.AgentGrant.user_id == user.id
        )
    )
    session.add_all(
        models.AgentGrant(
            user_id=user.id, permission=grant.permission, mode=grant.mode
        )
        for grant in {grant.permission: grant for grant in body}.values()
    )
    session.commit()
    return get_agent_grants(user, session)
