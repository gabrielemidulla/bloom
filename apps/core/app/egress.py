"""The egress proxy: the only way a sandboxed module reaches the internet.

An HTTP `CONNECT` proxy on the sandbox's loopback, for HTTPS only. A
process may use it with the token its sandbox was given (`HTTPS_PROXY`
carries it), and only for the hosts its policy allows. The proxy resolves
names itself and never connects to an address that is not public:
loopback, private, link-local (cloud metadata included), shared and
reserved ranges are refused, as are names without a dot, such as the
compose services. It connects to the very address it checked, so a name
that resolves differently a moment later gains nothing.
"""

import asyncio
import base64
import binascii
from collections.abc import Callable, Sequence
import contextlib
import dataclasses
import ipaddress
import logging
import socket
import urllib.parse

_logger = logging.getLogger(__name__)

_HEAD_LIMIT = 16 * 1024
_TIMEOUT = 10.0
_HTTPS_PORT = 443
# NAT64 embeds an IPv4 address that a gateway would reach.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class RefusedError(Exception):
    """A connection the proxy does not make; the message says why."""


@dataclasses.dataclass(frozen=True)
class _Grant:
    hosts: tuple[str, ...]
    log: Callable[[str], None]


def host_of(url: str) -> str | None:
    """Returns the lowercase host of a URL, if it has one."""
    try:
        return urllib.parse.urlsplit(url).hostname
    except ValueError:
        return None


def is_public(address: str) -> bool:
    """Says whether an IP address is on the public internet.

    Args:
        address: An IPv4 or IPv6 address, possibly with a `%zone`.

    Returns:
        False for loopback, private, link-local, shared, reserved,
        multicast and unspecified addresses, including IPv4 addresses
        embedded in IPv6 (mapped, 6to4, Teredo, NAT64).
    """
    ip = ipaddress.ip_address(address.partition("%")[0])
    embedded = []
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = [ip.ipv4_mapped, ip.sixtofour]
        if ip.teredo:
            embedded += list(ip.teredo)
        if ip in _NAT64:
            embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return all(
        candidate.is_global and not candidate.is_multicast
        for candidate in [ip, *(e for e in embedded if e is not None)]
    )


def host_allowed(host: str, patterns: Sequence[str]) -> bool:
    """Says whether a host, or a host pattern, is within others.

    Args:
        host: A lowercase host name, or a pattern: `*.<domain>` or `*`.
        patterns: Host names, `*.<domain>` for its subdomains, or `*`.

    Returns:
        Whether the patterns allow every host it names.
    """
    if "*" in patterns or host in patterns:
        return True
    name = host.removeprefix("*.")
    return host != "*" and any(
        pattern.startswith("*.") and name.endswith(pattern[1:])
        for pattern in patterns
    )


async def resolve(host: str, port: int) -> str:
    """Resolves a host to an address the proxy may connect to.

    Args:
        host: A host name or an IP literal.
        port: The port.

    Returns:
        A public address of the host.

    Raises:
        RefusedError: The host is local, does not resolve, or resolves to an
            address that is not public.
    """
    if "." not in host and ":" not in host:
        raise RefusedError(f"{host} is a local name, not an internet host")
    try:
        found = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    except OSError as e:
        raise RefusedError(f"{host} does not resolve: {e}") from e
    addresses = [str(entry[4][0]) for entry in found]
    private = [address for address in addresses if not is_public(address)]
    if private or not addresses:
        raise RefusedError(
            f"{host} resolves to {', '.join(private) or 'nothing'}, which is "
            "not on the public internet"
        )
    return addresses[0]


class Proxy:
    """The proxy, and the tokens it accepts.

    Attributes:
        port: The port it listens on, once started.
    """

    def __init__(self) -> None:
        self.port = 0
        self._grants: dict[str, _Grant] = {}
        self._server: asyncio.Server | None = None

    def grant(
        self, token: str, hosts: Sequence[str], log: Callable[[str], None]
    ) -> None:
        """Lets a token's holder reach some hosts.

        Args:
            token: The secret the process sends as its proxy password.
            hosts: Host names, `*.<domain>` or `*`, as in a manifest.
            log: Where refusals are reported, for people.
        """
        self._grants[token] = _Grant(tuple(hosts), log)

    def revoke(self, token: str) -> None:
        """Forgets a token."""
        self._grants.pop(token, None)

    async def start(self, listener: socket.socket) -> None:
        """Serves a listening socket.

        Args:
            listener: A TCP socket on a loopback address. In the stack the
                launcher opens it in the sandbox container, which has no
                other network, so only modules reach it.
        """
        self._server = await asyncio.start_server(self._serve, sock=listener)
        self.port = listener.getsockname()[1]

    async def close(self) -> None:
        """Stops listening."""
        if self._server is not None:
            self._server.close()

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            upstream = await asyncio.wait_for(
                self._open(reader, writer), _TIMEOUT
            )
        except (RefusedError, TimeoutError, OSError, ValueError) as e:
            with contextlib.suppress(OSError):
                writer.close()
            _logger.debug("Proxy request failed: %s", e)
            return
        if upstream is None:
            return
        up_reader, up_writer = upstream
        await asyncio.gather(
            _pipe(reader, up_writer),
            _pipe(up_reader, writer),
            return_exceptions=True,
        )

    async def _open(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        """Reads a request; connects, or answers why not."""
        head = await reader.readuntil(b"\r\n\r\n")
        if len(head) > _HEAD_LIMIT:
            raise ValueError("request head too long")
        request, *lines = head.decode("latin-1").split("\r\n")
        method, target, _ = (request.split(" ") + ["", ""])[:3]
        headers = {}
        for line in lines:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        grant = self._grants.get(_password(headers))
        if grant is None:
            await _answer(
                writer,
                "407 Proxy Authentication Required",
                "This proxy is Bloom's, for its modules only.",
                'Proxy-Authenticate: Basic realm="bloom"\r\n',
            )
            return None
        host, _, port_text = target.rpartition(":")
        host = host.strip("[]").lower()
        try:
            if method != "CONNECT" or not port_text.isdigit():
                raise RefusedError(
                    f"{method} {target}: only HTTPS goes through Bloom's proxy"
                )
            port = int(port_text)
            if port != _HTTPS_PORT:
                raise RefusedError(
                    f"{target}: only HTTPS, on port 443, is allowed"
                )
            if not host_allowed(host, grant.hosts):
                raise RefusedError(
                    f"{host} is not among the hosts it may reach "
                    f"({', '.join(grant.hosts)})"
                )
            address = await resolve(host, port)
        except RefusedError as e:
            grant.log(f"[bloom] Refused a connection: {e}.")
            await _answer(writer, "403 Forbidden", f"Refused: {e}.")
            return None
        try:
            upstream = await asyncio.open_connection(address, port)
        except OSError as e:
            await _answer(writer, "502 Bad Gateway", f"Cannot reach {host}.")
            raise RefusedError(str(e)) from e
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        return upstream


def _password(headers: dict[str, str]) -> str:
    scheme, _, credentials = headers.get("proxy-authorization", "").partition(
        " "
    )
    if scheme.lower() != "basic":
        return ""
    try:
        decoded = base64.b64decode(credentials, validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return ""
    return decoded.partition(":")[2]


async def _answer(
    writer: asyncio.StreamWriter, status: str, text: str, extra: str = ""
) -> None:
    body = f"{text}\n".encode()
    writer.write(
        f"HTTP/1.1 {status}\r\n{extra}Content-Type: text/plain\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )
    with contextlib.suppress(OSError):
        await writer.drain()
        writer.close()


async def _pipe(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    finally:
        with contextlib.suppress(OSError):
            writer.close()
