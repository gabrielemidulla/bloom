"""Connectors: MCP servers whose tools Bloom offers, reached over HTTP.

Core is the MCP client, over the Streamable HTTP transport only. A
connector's secret is a bearer token, encrypted with a key derived from
`BLOOM_SECRET_KEY` and never returned by the API. Addresses on this
machine or its networks are refused to callers who may not manage
connectors, so that a connector cannot be pointed at core's neighbours.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import hashlib
import ipaddress
import os
import socket
from typing import Any
import urllib.parse

from cryptography.hazmat.primitives.ciphers import aead
import httpx2
from mcp.client import client as mcp_client
from mcp.client import streamable_http

_NONCE_BYTES = 12
_TIMEOUT = httpx2.Timeout(15.0, read=120.0)
# Text a tool result keeps, so one call cannot fill the database.
_MAX_TEXT = 100_000


class ConnectorError(Exception):
    """A connector cannot be used; the message says why, for people.

    Attributes:
        rejected: The server refused the secret (HTTP 401 or 403), so the
            person must change it; anything else may pass by itself.
    """

    def __init__(self, message: str, rejected: bool = False) -> None:
        super().__init__(message)
        self.rejected = rejected


def _key(secret_key: str) -> bytes:
    return hashlib.sha256(f"bloom-connectors:{secret_key}".encode()).digest()


def encrypt(secret_key: str, plaintext: str) -> bytes:
    """Encrypts a connector secret with AES-GCM.

    Args:
        secret_key: Core's `BLOOM_SECRET_KEY`.
        plaintext: The secret.

    Returns:
        The nonce followed by the ciphertext.
    """
    nonce = os.urandom(_NONCE_BYTES)
    cipher = aead.AESGCM(_key(secret_key))
    return nonce + cipher.encrypt(nonce, plaintext.encode(), None)


def decrypt(secret_key: str, blob: bytes) -> str:
    """Decrypts a connector secret.

    Raises:
        ConnectorError: It was encrypted with another key.
    """
    cipher = aead.AESGCM(_key(secret_key))
    try:
        plain = cipher.decrypt(blob[:_NONCE_BYTES], blob[_NONCE_BYTES:], None)
    except Exception as e:
        raise ConnectorError(
            "The connector's secret cannot be read: BLOOM_SECRET_KEY changed "
            "since it was saved. Enter the secret again."
        ) from e
    return plain.decode()


async def check_address(url: str, allow_private: bool) -> None:
    """Checks that a connector URL may be reached by its owner.

    Args:
        url: The connector's URL.
        allow_private: Whether the owner may reach addresses that are not
            on the public internet (loopback, link-local, private networks,
            the containers next to core).

    Raises:
        ConnectorError: The URL is malformed, does not resolve, or points
            somewhere its owner may not reach.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConnectorError(
            "The URL must start with https:// (or http://) and name a host."
        )
    if allow_private:
        return
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, parts.port or 443, type=socket.SOCK_STREAM
        )
    except OSError as e:
        raise ConnectorError(
            f"The host {parts.hostname!r} does not resolve. Check the URL."
        ) from e
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        if not address.is_global:
            raise ConnectorError(
                f"{parts.hostname!r} is on this machine or a private network "
                f"({address}). Only people who manage connectors may connect "
                "to such addresses; ask one to add it for everyone."
            )


@contextlib.asynccontextmanager
async def _session(
    url: str, secret: str | None
) -> AsyncIterator[mcp_client.Client]:
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    # The MCP client turns an HTTP error into a bare JSON-RPC error, so the
    # status that says the secret was refused is caught on its way in.
    refused: list[int] = []

    async def note_refusal(response: httpx2.Response) -> None:
        if response.status_code in (401, 403):
            refused.append(response.status_code)

    try:
        async with (
            httpx2.AsyncClient(
                headers=headers,
                timeout=_TIMEOUT,
                event_hooks={"response": [note_refusal]},
            ) as http,
            mcp_client.Client(
                streamable_http.streamable_http_client(url, http_client=http)
            ) as client,
        ):
            yield client
    except Exception as e:
        if refused:
            raise ConnectorError(
                f"The server rejected the secret ({refused[0]}). Check the "
                "token, or set one if the server needs it.",
                rejected=True,
            ) from e
        raise ConnectorError(_explain(e)) from e


def _explain(error: BaseException) -> str:
    """Says why talking to an MCP server failed, for people."""
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    if isinstance(error, httpx2.ConnectError | httpx2.ConnectTimeout):
        return (
            "The server cannot be reached. Check the URL and that the server "
            "is running."
        )
    if isinstance(error, httpx2.HTTPStatusError):
        return (
            f"The server answered with HTTP {error.response.status_code}. "
            "Check the URL."
        )
    if isinstance(error, httpx2.TimeoutException):
        return "The server took too long to answer. Try again later."
    return (
        f"The server did not speak MCP over Streamable HTTP ({error}). Check "
        "the URL; it usually ends in /mcp."
    )


async def list_tools(
    url: str, secret: str | None, allow_private: bool
) -> list[dict[str, Any]]:
    """Asks an MCP server for its tools.

    Args:
        url: Its Streamable HTTP endpoint.
        secret: Its bearer token, if it needs one.
        allow_private: See `check_address`.

    Returns:
        The tools: `name`, `title`, `description`, `input_schema`.

    Raises:
        ConnectorError: The server cannot be used; the message says why.
    """
    await check_address(url, allow_private)
    async with _session(url, secret) as client:
        listed = await client.list_tools()
    return [
        {
            "name": tool.name,
            "title": tool.title
            or (tool.annotations and tool.annotations.title)
            or tool.name,
            "description": tool.description or "",
            "input_schema": tool.input_schema
            or {"type": "object", "properties": {}},
        }
        for tool in listed.tools
    ]


async def call_tool(
    url: str,
    secret: str | None,
    allow_private: bool,
    name: str,
    args: dict[str, Any],
) -> tuple[bool, Any]:
    """Calls a tool of an MCP server.

    Args:
        url: Its Streamable HTTP endpoint.
        secret: Its bearer token, if it needs one.
        allow_private: See `check_address`.
        name: The tool's name on the server.
        args: Its arguments.

    Returns:
        Whether it succeeded, and its result: the structured content if
        the server sent one, else the text of its content.

    Raises:
        ConnectorError: The server cannot be used; the message says why.
    """
    await check_address(url, allow_private)
    async with _session(url, secret) as client:
        result = await client.call_tool(name, args)
    if result.structured_content is not None and not result.is_error:
        return True, result.structured_content
    text = "\n".join(
        getattr(part, "text", None) or f"[{part.type}]"
        for part in result.content
    )
    return not result.is_error, text[:_MAX_TEXT]
