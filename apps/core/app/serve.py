"""Serves core in its container: `python -m app.serve`.

Core listens on TCP port 4100 for people and, when the launcher set
`BLOOM_CORE_SOCKET`, on that Unix socket for sandboxed modules, which may
not open TCP connections to core. uvicorn's command line takes one or the
other, so this starts it with both.
"""

import os
import pathlib
import socket

import uvicorn

from app import config


def main() -> None:
    """Binds the listeners and serves core until it is stopped."""
    listeners = [socket.create_server(("0.0.0.0", 4100), reuse_port=False)]  # noqa: S104
    path = config.get_settings().core_socket
    if path:
        pathlib.Path(path).unlink(missing_ok=True)
        unix = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix.bind(path)
        # Modules run as other users; their own socket directory is what
        # limits who reaches this.
        os.chmod(path, 0o666)  # noqa: S103
        unix.listen(128)
        listeners.append(unix)
    uvicorn.Server(
        uvicorn.Config(
            "app.main:app",
            proxy_headers=True,
            forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS"),
            # A dashboard's `/events` stream never ends by itself: the
            # timeout cuts such streams (browsers reconnect) instead of
            # hanging the stop.
            timeout_graceful_shutdown=5,
        )
    ).run(sockets=listeners)


if __name__ == "__main__":
    main()
