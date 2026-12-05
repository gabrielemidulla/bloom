"""CORS for what sandboxed module UIs load and call.

A module UI runs with an opaque origin (`Origin: null`), so it may read only
responses that allow any origin. It sends no cookies: its API calls carry a
bearer token. So these paths allow every origin, without credentials, on
every response, errors included, and answer preflights themselves.
"""

import http
import re

from starlette import types

_PATHS = re.compile(r"^/(sdk/v1/|modules/[^/]+/ui(/|$)|api/modules/[^/]+/)")
_ALLOW = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-expose-headers", b"*"),
]
# `Authorization` must be named: the `*` wildcard does not cover it.
_PREFLIGHT = [
    *_ALLOW,
    (
        b"access-control-allow-methods",
        b"GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS",
    ),
    (b"access-control-allow-headers", b"Authorization, Content-Type, *"),
    (b"access-control-max-age", b"600"),
    (b"content-length", b"0"),
]


class ModuleCors:
    """ASGI middleware adding CORS headers to module UI and SDK paths."""

    def __init__(self, app: types.ASGIApp) -> None:
        """Wraps an app."""
        self._app = app

    async def __call__(
        self, scope: types.Scope, receive: types.Receive, send: types.Send
    ) -> None:
        """Handles one connection."""
        if scope["type"] != "http" or not _PATHS.match(scope["path"]):
            await self._app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS":
            await send(
                {
                    "type": "http.response.start",
                    "status": http.HTTPStatus.NO_CONTENT,
                    "headers": _PREFLIGHT,
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message: types.Message) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if not key.lower().startswith(b"access-control-")
                ]
                message = {**message, "headers": headers + _ALLOW}
            await send(message)

        await self._app(scope, receive, send_with_cors)
