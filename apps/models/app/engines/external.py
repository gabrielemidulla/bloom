"""The `external` engine: a role served by any OpenAI-compatible server.

Nothing runs locally and no memory is reserved; "loading" checks that the
server answers, so a wrong URL or key fails fast with a clear message.
"""

import dataclasses

import httpx

from app import scheduler


@dataclasses.dataclass(frozen=True)
class Config:
    """Where to forward.

    Attributes:
        base_url: Base URL up to and including `/v1`.
        model: Model name sent upstream.
        api_key: Bearer token, if the server needs one.
    """

    base_url: str
    model: str
    api_key: str | None


@dataclasses.dataclass(frozen=True)
class RemoteHandle:
    """A configured upstream server."""

    base_url: str
    model: str
    api_key: str | None


class External:
    """Forwards to an upstream server.

    Args:
        client: HTTP client for the reachability check.
    """

    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    def estimate(self, variant: object, kind: str, context: int) -> int:
        """Returns 0: an external server uses no local memory."""
        del variant, kind, context  # Unused.
        return 0

    async def spawn(
        self, spec: scheduler.LoadSpec, placement: scheduler.Placement
    ) -> RemoteHandle:
        """Returns a handle to the upstream; nothing is started."""
        del placement  # Unused.
        config: Config = spec.config
        return RemoteHandle(
            config.base_url.rstrip("/"), config.model, config.api_key
        )

    async def health(self, handle: RemoteHandle) -> bool:
        """Checks once that the upstream answers `GET /models`.

        Raises:
            RuntimeError: It does not answer, or refuses the key.
        """
        headers = (
            {"Authorization": f"Bearer {handle.api_key}"}
            if handle.api_key
            else {}
        )
        try:
            reply = await self._client.get(
                f"{handle.base_url}/models", headers=headers, timeout=10
            )
        except httpx.HTTPError as error:
            raise RuntimeError(
                f"{handle.base_url} is unreachable: {error}"
            ) from None
        if reply.status_code in (401, 403):
            raise RuntimeError(f"{handle.base_url} refused the API key")
        if reply.is_error:
            raise RuntimeError(
                f"{handle.base_url}/models answered {reply.status_code}"
            )
        return True

    async def stop(self, handle: RemoteHandle) -> None:
        """Nothing to stop."""
        del handle  # Unused.
