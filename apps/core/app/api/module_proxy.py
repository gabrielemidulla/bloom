"""The way in to modules: their API, over their socket, and their UI files.

`/api/modules/{id}/{path}` reaches the module process, starting it if
needed, with the caller's identity in `X-Bloom-User-*` headers. The caller
is a signed-in user or the module's own UI, which runs in a sandboxed iframe
without cookies and sends a token from `POST /modules/{id}/ui-token`.
"""

import asyncio
import contextlib
import http
import urllib.parse
import uuid

import fastapi
from fastapi import concurrency
from sqlalchemy import orm
from websockets.asyncio import client as ws_client
import websockets.exceptions

from app import config
from app import deps
from app import forwarding
from app import models
from app import problems
from app import registry
from app import security
from app import supervisor

router = fastapi.APIRouter(include_in_schema=False)

# A module UI always gets an opaque origin, so it can never read the
# dashboard's cookies or storage. Popups let links with target=_blank open in
# a normal tab. Keep in sync with the iframe's `sandbox` attribute in
# apps/web/app/bridge/module-frame.tsx: this header overrides it.
_UI_HEADERS = {
    "Content-Security-Policy": (
        "sandbox allow-scripts allow-forms allow-downloads allow-popups"
        " allow-popups-to-escape-sandbox"
    ),
    "Cache-Control": "no-cache",
}
_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
_TOKEN_QUERY = "access_token"


def _find_user(
    session: orm.Session,
    settings: config.Settings,
    token: str | None,
    request: fastapi.Request | fastapi.WebSocket,
    module_id: str,
) -> models.User | None:
    """Finds the user calling a module, by UI token or user session."""
    if token and token.startswith(security.UI_TOKEN_PREFIX):
        user_id = security.verify_ui_token(
            settings.secret_key, token, module_id
        )
        return session.get(models.User, uuid.UUID(user_id)) if user_id else None
    user_session = deps.find_session(request, session)
    return user_session.user if user_session else None


def _identity(user: models.User) -> dict[str, str]:
    """Returns the headers that tell a module who is calling.

    The name and email are percent-encoded UTF-8, since headers are ASCII.
    """
    return {
        "x-bloom-user-id": str(user.id),
        "x-bloom-user-name": urllib.parse.quote(user.name),
        "x-bloom-user-email": urllib.parse.quote(user.email),
        "x-bloom-user-role": user.role.value,
    }


def _get_runnable(
    module_registry: registry.Registry, module_id: str
) -> registry.Installed:
    module = module_registry.get(module_id)
    if module is None or module.manifest is None:
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "module_not_found",
            f"No usable module {module_id!r} is installed.",
        )
    return module


def _unavailable(error: supervisor.StartError) -> problems.ApiError:
    return problems.ApiError(
        http.HTTPStatus.SERVICE_UNAVAILABLE, "module_unavailable", str(error)
    )


@router.api_route("/api/modules/{module_id}/{path:path}", methods=_METHODS)
async def module_api(
    module_id: str,
    path: str,
    request: fastapi.Request,
    session: deps.DbSession,
    settings: deps.Settings,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> fastapi.Response:
    """Forwards a request to a module, starting it if needed."""
    user = await concurrency.run_in_threadpool(
        _find_user,
        session,
        settings,
        deps.bearer_token(request),
        request,
        module_id,
    )
    if user is None:
        raise deps.not_signed_in()
    module = _get_runnable(module_registry, module_id)
    try:
        client = await module_supervisor.acquire(module)
    except supervisor.StartError as e:
        raise _unavailable(e) from e
    upstream = client.build_request(
        request.method,
        f"/{path}",
        params=request.query_params.multi_items(),
        headers=forwarding.request_headers(request) | _identity(user),
        content=request.stream(),
    )
    return await forwarding.send(
        client,
        upstream,
        "The module stopped while answering. See its logs.",
        on_close=lambda: module_supervisor.release(module_id),
    )


@router.websocket("/api/modules/{module_id}/{path:path}")
async def module_websocket(
    websocket: fastapi.WebSocket,
    module_id: str,
    path: str,
    session: deps.DbSession,
    settings: deps.Settings,
    module_registry: deps.Registry,
    module_supervisor: deps.Supervisor,
) -> None:
    """Relays a WebSocket to a module, starting it if needed.

    Browsers cannot set headers on a WebSocket, so a module UI passes its
    token as the `access_token` query parameter.
    """
    token = websocket.query_params.get(_TOKEN_QUERY)
    user = await concurrency.run_in_threadpool(
        _find_user, session, settings, token, websocket, module_id
    )
    module = module_registry.get(module_id)
    if user is None or module is None or module.manifest is None:
        raise fastapi.WebSocketException(
            fastapi.status.WS_1008_POLICY_VIOLATION
        )
    try:
        await module_supervisor.acquire(module)
    except supervisor.StartError as e:
        raise fastapi.WebSocketException(
            fastapi.status.WS_1011_INTERNAL_ERROR, str(e)
        ) from e
    query = urllib.parse.urlencode(
        [
            (key, value)
            for key, value in websocket.query_params.multi_items()
            if key != _TOKEN_QUERY
        ]
    )
    try:
        async with ws_client.unix_connect(
            str(module_supervisor.socket_path(module_id)),
            f"ws://module/{path}" + (f"?{query}" if query else ""),
            additional_headers=_identity(user),
            subprotocols=websocket.scope.get("subprotocols") or None,
        ) as upstream:
            await websocket.accept(subprotocol=upstream.subprotocol)
            await _relay(websocket, upstream)
    except (OSError, websockets.exceptions.InvalidHandshake) as e:
        raise fastapi.WebSocketException(
            fastapi.status.WS_1011_INTERNAL_ERROR,
            "The module refused the connection.",
        ) from e
    finally:
        module_supervisor.release(module_id)


async def _relay(
    browser: fastapi.WebSocket, module: ws_client.ClientConnection
) -> None:
    """Copies messages both ways until either side closes."""

    async def to_module() -> None:
        while True:
            message = await browser.receive()
            if message["type"] == "websocket.disconnect":
                return
            await module.send(message.get("bytes") or message.get("text", ""))

    async def to_browser() -> None:
        async for message in module:
            if isinstance(message, bytes):
                await browser.send_bytes(message)
            else:
                await browser.send_text(message)

    tasks = [
        asyncio.create_task(to_module()),
        asyncio.create_task(to_browser()),
    ]
    with contextlib.suppress(websockets.exceptions.ConnectionClosed):
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in tasks:
        task.cancel()
    with contextlib.suppress(Exception):
        await browser.close()


@router.get("/modules/{module_id}/ui")
def module_ui_root(module_id: str) -> fastapi.responses.RedirectResponse:
    """Redirects to the UI with a trailing slash, for relative URLs."""
    return fastapi.responses.RedirectResponse(f"/modules/{module_id}/ui/")


@router.get("/modules/{module_id}/ui/{path:path}")
def module_ui(
    module_id: str, path: str, module_registry: deps.Registry
) -> fastapi.responses.FileResponse:
    """Serves a module's UI files, sandboxed.

    They are public: a sandboxed page cannot send cookies, and its code is
    no secret. What it does with the API is authenticated.
    """
    module = _get_runnable(module_registry, module_id)
    assert module.manifest is not None
    ui = module.manifest.bloom.ui
    if ui is None:
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND, "no_ui", "This module has no UI."
        )
    entry = module.path / ui.entry
    root = entry.parent.resolve()
    target = (root / (path or entry.name)).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "not_found",
            f"The module's UI has no file {path!r}.",
        )
    return fastapi.responses.FileResponse(target, headers=_UI_HEADERS)
