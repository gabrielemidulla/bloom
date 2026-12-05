"""Bloom as an MCP server: the tool gateway, for MCP clients.

Served at `/mcp` over Streamable HTTP, stateless, to clients presenting a
personal access token as `Authorization: Bearer`. It offers the tools the
gateway would offer the token, decided and audited the same way: the token
is an agent of its owner, so their agent grants apply, and a call that asks
waits for their approval in the dashboard. Without elicitation, the client
cannot be asked: a read-only token sees and calls only reading tools; with
write access, a call that asks waits here a short while, then answers that
it awaits approval.

The bearer token is the only credential: no cookie is read, and browsers
cannot send the header from another origin without CORS, which `/mcp`
does not answer.
"""

from collections.abc import AsyncIterator
import contextlib
import http
import json
from typing import Any
import uuid

import fastapi
from fastapi import concurrency
from mcp import server as mcp_server
from mcp import types as mcp_types
from mcp.server import streamable_http_manager
import sqlalchemy
from sqlalchemy import orm
from starlette import types as asgi

from app import db
from app import deps
from app import models
from app import problems
from app import schemas
from app import tools
from app.api.v1 import tools as gateway

# How long a call waiting for approval holds its answer: below the tool
# timeouts of common clients (60 seconds), so they get the explanation.
APPROVAL_WAIT_SECONDS = 45.0
# The ASGI scope key with the id of the token the request presented.
_TOKEN = "bloom.mcp_token"
_INSTRUCTIONS = (
    "Bloom's tools, used as the person this access token belongs to, with "
    "their permissions. Calls that change something may wait for their "
    "approval in Bloom; a result says so when one does."
)


def _token_id(scope: asgi.Scope) -> uuid.UUID | None:
    """Finds the live access token a request presents, noting its use."""
    with orm.Session(db.get_engine()) as session:
        connection = fastapi.requests.HTTPConnection(scope)
        found = deps.find_session(connection, session)
        if found is None or found.kind != "token":
            return None
        return found.id


def _remember_client(token_id: uuid.UUID, name: str) -> None:
    with orm.Session(db.get_engine()) as session:
        session.execute(
            sqlalchemy.update(models.Session)
            .where(
                models.Session.id == token_id,
                models.Session.client_name.is_distinct_from(name),
            )
            .values(client_name=name)
        )
        session.commit()


def _caller(session: orm.Session, token_id: uuid.UUID) -> gateway.Caller:
    token = session.get(models.Session, token_id)
    if token is None:
        # Revoked during the request.
        raise deps.not_signed_in()
    return gateway.Caller(token, None)


def _describe(tool: tools.Tool) -> mcp_types.Tool:
    return mcp_types.Tool(
        name=tool.name,
        title=tool.title,
        description=tool.description,
        input_schema=tool.input_schema,
        annotations=mcp_types.ToolAnnotations(
            read_only_hint=tool.risk == "read",
            destructive_hint=tool.risk == "destructive",
        ),
    )


def _text(text: str, *, error: bool) -> mcp_types.CallToolResult:
    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=text)],
        is_error=error,
    )


def _answer(call: schemas.ToolCall) -> mcp_types.CallToolResult:
    """Says how a call ended, or that it still awaits approval."""
    if call.status == "ok":
        result = call.result
        if isinstance(result, dict):
            # For people in Bloom's Assistant, not for a model.
            result = {k: v for k, v in result.items() if k != "preview"}
        text = result if isinstance(result, str) else json.dumps(result)
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=text)],
            structured_content=result if isinstance(result, dict) else None,
        )
    if call.status == "awaiting_approval":
        assert call.expires_at is not None
        text = (
            f"Waiting for approval: {call.title} changes something, so the "
            "person must approve it in Bloom, under Activity, before "
            f"{call.expires_at.strftime('%H:%M UTC')}. Nothing has run yet. "
            "If they approve, it runs then and its result is shown there. Do "
            "not call it again for this request; tell the person it is "
            "waiting."
        )
        # Some clients show only the structured content: it says it too.
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=text)],
            structured_content={
                "status": call.status,
                "detail": text,
                "call_id": str(call.id),
                "expires_at": call.expires_at.isoformat(),
            },
        )
    return _text(call.error or f"The call ended {call.status}.", error=True)


class McpServer:
    """The `/mcp` endpoint, an ASGI app.

    Enter `run()` for as long as core runs.
    """

    def __init__(self, app: fastapi.FastAPI) -> None:
        """Creates the endpoint.

        Args:
            app: Core, whose tool gateway it serves.
        """
        self._app = app
        server = mcp_server.Server(
            "bloom",
            version=app.version,
            title="Bloom",
            instructions=_INSTRUCTIONS,
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
        )
        server.middleware.append(self._note_client)
        self._manager = streamable_http_manager.StreamableHTTPSessionManager(
            server, stateless=True, json_response=True
        )

    def run(self) -> contextlib.AbstractAsyncContextManager[None]:
        """Returns the context in which the endpoint serves requests."""
        return self._manager.run()

    async def __call__(
        self, scope: asgi.Scope, receive: asgi.Receive, send: asgi.Send
    ) -> None:
        """Serves a request that presents a live access token."""
        if scope.get("method") != "POST":
            # Stateless: no session to end (DELETE) and no stream for
            # messages outside a request (GET), which the spec answers so.
            response = fastapi.responses.Response(
                status_code=http.HTTPStatus.METHOD_NOT_ALLOWED,
                headers={"Allow": "POST"},
            )
            await response(scope, receive, send)
            return
        token_id = await concurrency.run_in_threadpool(_token_id, scope)
        if token_id is None:
            problem = problems.ProblemDetails(
                title="Unauthorized",
                status=http.HTTPStatus.UNAUTHORIZED,
                code="token_required",
                detail=(
                    "Bloom's MCP server needs a personal access token as "
                    "'Authorization: Bearer <token>'. Create one in Bloom, "
                    "under Settings, Access tokens; this one is missing, "
                    "wrong, revoked or expired."
                ),
            )
            response = fastapi.responses.JSONResponse(
                problem.model_dump(exclude_none=True),
                status_code=http.HTTPStatus.UNAUTHORIZED,
                media_type=problems.MEDIA_TYPE,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        await self._manager.handle_request(
            {**scope, _TOKEN: token_id}, receive, send
        )

    @staticmethod
    def _token(ctx: mcp_server.ServerRequestContext) -> uuid.UUID:
        assert ctx.request is not None
        return ctx.request.scope[_TOKEN]

    async def _note_client(
        self, ctx: mcp_server.ServerRequestContext, call_next: Any
    ) -> Any:
        """Remembers the client's name: from `initialize`, or per request."""
        name = None
        if ctx.method == "initialize":
            name = ((ctx.params or {}).get("clientInfo") or {}).get("name")
        elif ctx.session.client_params is not None:
            name = ctx.session.client_params.client_info.name
        if isinstance(name, str) and name.strip() and ctx.request is not None:
            await concurrency.run_in_threadpool(
                _remember_client, self._token(ctx), name.strip()[:100]
            )
        return await call_next(ctx)

    @contextlib.asynccontextmanager
    async def _session(
        self, ctx: mcp_server.ServerRequestContext
    ) -> AsyncIterator[tuple[orm.Session, gateway.Caller]]:
        with orm.Session(db.get_engine(), expire_on_commit=False) as session:
            caller = await concurrency.run_in_threadpool(
                _caller, session, self._token(ctx)
            )
            yield session, caller

    async def _list_tools(
        self,
        ctx: mcp_server.ServerRequestContext,
        params: mcp_types.PaginatedRequestParams | None,
    ) -> mcp_types.ListToolsResult:
        del params  # Every tool fits one page.
        async with self._session(ctx) as (session, caller):
            found = await concurrency.run_in_threadpool(
                gateway.visible, self._app, session, caller
            )
        return mcp_types.ListToolsResult(tools=[_describe(t) for t in found])

    async def _call_tool(
        self,
        ctx: mcp_server.ServerRequestContext,
        params: mcp_types.CallToolRequestParams,
    ) -> mcp_types.CallToolResult:
        async with self._session(ctx) as (session, caller):
            try:
                call = await gateway.submit(
                    self._app,
                    session,
                    caller,
                    params.name,
                    schemas.ToolCallRequest(args=params.arguments or {}),
                )
                if call.status == "awaiting_approval":
                    call = await gateway.await_call(
                        self._app,
                        session,
                        call.id,
                        caller.user,
                        APPROVAL_WAIT_SECONDS,
                    )
            except problems.ApiError as e:
                return _text(f"{e.detail} ({e.code})", error=True)
        return _answer(call)
