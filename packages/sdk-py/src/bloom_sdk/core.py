"""Calls from a module back to Bloom core, with the module's token."""

import http
import os
from typing import Any

import httpx


class BloomError(Exception):
    """Bloom core refused a call or could not be reached.

    Attributes:
        status: The HTTP status, or 0 if core was not reached.
        code: Core's stable error code, if it sent one.
        node: The node of an image graph the error is about, if any.
    """

    def __init__(
        self, message: str, status: int = 0, code: str = "", node: str = ""
    ) -> None:
        """Creates the error.

        Args:
            message: What went wrong, for people.
            status: The HTTP status, if any.
            code: Core's stable error code, if any.
            node: The node of an image graph it is about, if any.
        """
        super().__init__(message)
        self.status = status
        self.code = code
        self.node = node


class Core:
    """A client for core's API, created on first use.

    Attributes:
        url: Base URL of core, from `BLOOM_CORE_URL`; empty when running
            without core, e.g. under `bloom-module dev`.
        token: The module's token, from `BLOOM_MODULE_TOKEN`.
        socket: The Unix socket core answers on, from `BLOOM_CORE_SOCKET`;
            a sandboxed module may reach core only there.
    """

    def __init__(self) -> None:
        self.url = os.environ.get("BLOOM_CORE_URL", "").rstrip("/")
        self.token = os.environ.get("BLOOM_MODULE_TOKEN", "")
        self.socket = os.environ.get("BLOOM_CORE_SOCKET", "")
        self._client: httpx.AsyncClient | None = None

    @property
    def connected(self) -> bool:
        """Whether the module runs under core and can call it."""
        return bool(self.url and self.token)

    def client(self) -> httpx.AsyncClient:
        """Returns the client, whose base URL is core's `/api/v1`.

        Raises:
            BloomError: The module does not run under core.
        """
        if not self.connected:
            raise BloomError(
                "This module is not running under Bloom core, so it cannot "
                "call it. Set BLOOM_CORE_URL and BLOOM_MODULE_TOKEN, or run "
                "it from Bloom."
            )
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=f"{self.url}/api/v1",
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=httpx.Timeout(30.0, read=None),
                transport=httpx.AsyncHTTPTransport(uds=self.socket)
                if self.socket
                else None,
            )
        return self._client

    async def request(
        self, method: str, path: str, **kwargs: Any
    ) -> httpx.Response:
        """Calls core and checks the response.

        Args:
            method: The HTTP method.
            path: The path under `/api/v1`.
            **kwargs: Passed to `httpx.AsyncClient.request`.

        Returns:
            The successful response.

        Raises:
            BloomError: Core is unreachable or answered with an error.
        """
        try:
            response = await self.client().request(method, path, **kwargs)
        except httpx.TransportError as e:
            raise BloomError(f"Cannot reach Bloom core: {e}") from e
        raise_for_status(response)
        return response

    async def aclose(self) -> None:
        """Closes the client, if it was created."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def raise_for_status(response: httpx.Response) -> None:
    """Raises a `BloomError` for an error response, with core's message.

    Raises:
        BloomError: The response is an error.
    """
    if response.is_success:
        return
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    error = body.get("error")
    detail = body.get("detail") or (
        error.get("message") if isinstance(error, dict) else None
    )
    phrase = http.HTTPStatus(response.status_code).phrase
    raise BloomError(
        str(detail or f"{response.status_code} {phrase}"),
        response.status_code,
        str(body.get("code", "")),
        str(body.get("node") or ""),
    )
