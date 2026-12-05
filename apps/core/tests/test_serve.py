"""Tests of how core is served: nothing on its Unix socket is trusted."""

import asyncio
import json
import os
import pathlib
import socket
from typing import Any

import httpx
import uvicorn

from app import deps
from app import serve


async def _echo(scope: Any, receive: Any, send: Any) -> None:  # noqa: ANN401
    """Answers with who the request seems to come from."""
    del receive
    if scope["type"] != "http":
        return
    body = json.dumps(
        {"client": scope["client"], "peer_uid": scope.get(deps.PEER_UID)}
    ).encode()
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": body})


def test_unix_socket_names_its_peer_and_ignores_forwarded_headers(
    tmp_path: pathlib.Path,
) -> None:
    path = str(tmp_path / "core.sock")
    unix = socket.socket(socket.AF_UNIX)
    unix.bind(path)
    tcp = socket.create_server(("127.0.0.1", 0))
    port = tcp.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            serve.local_aware(_echo, "*"),
            http=serve.Protocol,
            proxy_headers=False,
            lifespan="off",
            log_level="warning",
        )
    )
    forged = {"X-Forwarded-For": "203.0.113.7"}

    async def run() -> tuple[dict, dict]:
        task = asyncio.create_task(server.serve(sockets=[unix, tcp]))
        while not server.started:
            await asyncio.sleep(0.01)
        transport = httpx.AsyncHTTPTransport(uds=path)
        async with httpx.AsyncClient(transport=transport) as client:
            local = (await client.get("http://core/", headers=forged)).json()
        async with httpx.AsyncClient() as client:
            remote = await client.get(
                f"http://127.0.0.1:{port}/", headers=forged
            )
        server.should_exit = True
        await task
        return local, remote.json()

    local, remote = asyncio.run(run())

    uid = os.getuid()
    assert local == {"client": [f"unix:{uid}", 0], "peer_uid": uid}
    assert remote == {"client": ["203.0.113.7", 0], "peer_uid": None}
