"""Streams an HTTP request to another server and its response back."""

from collections.abc import AsyncIterator, Callable
import http

import fastapi
import httpx

from app import problems

# Meaningful for one connection only, so never forwarded.
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
# Credentials and identity are core's to give, never the caller's to pass.
_PRIVATE = frozenset({"host", "authorization", "cookie"})


def request_headers(
    request: fastapi.Request, body_rewritten: bool = False
) -> dict[str, str]:
    """Returns the headers of a request that may be forwarded.

    Args:
        request: The incoming request.
        body_rewritten: Whether the body changes, which drops its length.

    Returns:
        The headers, without hop-by-hop ones, credentials or `X-Bloom-*`.
    """
    dropped = _HOP_BY_HOP | _PRIVATE
    if body_rewritten:
        dropped |= {"content-length", "content-type"}
    return {
        key: value
        for key, value in request.headers.items()
        if key not in dropped and not key.startswith("x-bloom-")
    }


async def send(
    client: httpx.AsyncClient,
    upstream: httpx.Request,
    unreachable_detail: str,
    on_close: Callable[[], None] | None = None,
) -> fastapi.Response:
    """Sends a request upstream and streams the response back.

    Args:
        client: A client for the upstream server.
        upstream: The request to send, built with `client.build_request`.
        unreachable_detail: The error detail if the upstream is down.
        on_close: Called once the response is fully sent or has failed.

    Returns:
        The streaming response.

    Raises:
        problems.ApiError: The upstream server cannot be reached.
    """
    try:
        response = await client.send(upstream, stream=True)
    except httpx.TransportError as e:
        if on_close is not None:
            on_close()
        raise problems.ApiError(
            http.HTTPStatus.BAD_GATEWAY,
            "upstream_unreachable",
            unreachable_detail,
        ) from e
    return fastapi.responses.StreamingResponse(
        _relay(response, on_close),
        status_code=response.status_code,
        headers={
            key: value
            for key, value in response.headers.items()
            if key not in _HOP_BY_HOP
        },
    )


async def _relay(
    response: httpx.Response, on_close: Callable[[], None] | None
) -> AsyncIterator[bytes]:
    """Yields the raw body, so that compressed bodies stay compressed.

    The cleanup is here rather than in a background task, because it must
    also run when the client disconnects mid-response.
    """
    try:
        async for chunk in response.aiter_raw():
            yield chunk
    except httpx.TransportError:
        # The upstream went away mid-response: end the body here.
        return
    finally:
        await response.aclose()
        if on_close is not None:
            on_close()
