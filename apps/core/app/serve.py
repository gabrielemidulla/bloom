"""Serves core in its container: `python -m app.serve`.

Core listens on TCP port 4100 for people and, with the sandbox service, on
its Unix socket for sandboxed modules, which have no network. uvicorn's
command line takes one or the other, so this starts it with both.

Nothing on the Unix socket is trusted for being local: forwarded headers
are ignored there, and each request carries the user id of the process
that connected (`SO_PEERCRED`), so a module's token works only from its
own module's user, and failed sign-ins count against that user.
"""

import os
import pathlib
import socket
import struct
from typing import Any

import uvicorn
from uvicorn.middleware import proxy_headers
from uvicorn.protocols.http import httptools_impl

from app import config
from app import deps
from app import launcher
from app import main as core


class Protocol(httptools_impl.HttpToolsProtocol):
    """uvicorn's HTTP protocol, recording who is on a Unix connection."""

    peer_uid: int | None = None

    def connection_made(self, transport: Any) -> None:  # noqa: ANN401
        """Notes the peer's user id on a Unix socket."""
        super().connection_made(transport)
        connection = transport.get_extra_info("socket")
        if connection is not None and connection.family == socket.AF_UNIX:
            credentials = connection.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            )
            self.peer_uid = struct.unpack("3i", credentials)[1]

    def on_message_begin(self) -> None:
        """Starts a request's scope, with the peer's user id if known."""
        super().on_message_begin()
        if self.peer_uid is not None:
            self.scope[deps.PEER_UID] = self.peer_uid  # type: ignore[literal-required]


def local_aware(inner: Any, trusted_proxies: str) -> Any:  # noqa: ANN401
    """Wraps an ASGI app to believe forwarded headers on TCP only.

    On the Unix socket the client is `unix:<uid>` of the peer instead.

    Args:
        inner: The app.
        trusted_proxies: Whose forwarded headers to believe on TCP, as
            uvicorn's `forwarded_allow_ips`.

    Returns:
        The wrapped app.
    """
    proxied = proxy_headers.ProxyHeadersMiddleware(inner, trusted_proxies)

    async def app(scope: Any, receive: Any, send: Any) -> None:  # noqa: ANN401
        server = scope.get("server")
        if scope["type"] != "lifespan" and server and server[1] is None:
            uid = scope.get(deps.PEER_UID)
            scope["client"] = None if uid is None else (f"unix:{uid}", 0)
            await inner(scope, receive, send)
        else:
            await proxied(scope, receive, send)

    return app


def main() -> None:
    """Binds the listeners and serves core until it is stopped."""
    listeners = [socket.create_server(("0.0.0.0", 4100), reuse_port=False)]  # noqa: S104
    if config.get_settings().launcher_socket:
        path = pathlib.Path(launcher.CORE_SOCKET)
        path.unlink(missing_ok=True)
        unix = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix.bind(str(path))
        # Its directory admits core alone; each module reaches it through a
        # link in its own socket directory, which only it may enter.
        os.chmod(path, 0o666)  # noqa: S103
        unix.listen(128)
        listeners.append(unix)
    uvicorn.Server(
        uvicorn.Config(
            local_aware(
                core.app,
                os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1,::1"),
            ),
            http=Protocol,
            proxy_headers=False,
            # A dashboard's `/events` stream never ends by itself: the
            # timeout cuts such streams (browsers reconnect) instead of
            # hanging the stop.
            timeout_graceful_shutdown=5,
        )
    ).run(sockets=listeners)


if __name__ == "__main__":
    main()
