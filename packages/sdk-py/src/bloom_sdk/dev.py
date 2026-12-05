"""The app `bloom-module dev` serves: the module, as if core called it.

Requests get a fake signed-in user, so endpoints that take `bloom_sdk.User`
work from a browser, curl or the `/docs` page.
"""

import importlib
import os
import urllib.parse

from starlette import types

# Set by `bloom-module dev`; the reloader imports this module afresh.
ENTRYPOINT_VARIABLE = "BLOOM_DEV_ENTRYPOINT"
USER_VARIABLES = {
    "x-bloom-user-id": "BLOOM_DEV_USER_ID",
    "x-bloom-user-name": "BLOOM_DEV_USER_NAME",
    "x-bloom-user-email": "BLOOM_DEV_USER_EMAIL",
    "x-bloom-user-role": "BLOOM_DEV_USER_ROLE",
}


def create_app() -> types.ASGIApp:
    """Imports the module's app and wraps it to add the fake user."""
    module_name, _, attribute = os.environ[ENTRYPOINT_VARIABLE].partition(":")
    app = getattr(importlib.import_module(module_name), attribute)
    user = [
        (header.encode(), urllib.parse.quote(os.environ[variable]).encode())
        for header, variable in USER_VARIABLES.items()
    ]

    async def with_user(
        scope: types.Scope, receive: types.Receive, send: types.Send
    ) -> None:
        if scope["type"] in ("http", "websocket"):
            headers = [
                (key, value)
                for key, value in scope["headers"]
                if not key.startswith(b"x-bloom-user-")
            ]
            scope = {**scope, "headers": headers + user}
        await app(scope, receive, send)

    return with_user
