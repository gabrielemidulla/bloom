"""Tests of the egress proxy: which addresses and hosts it refuses."""

import asyncio
import base64
import socket

import pytest

from app import egress


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.20.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1%eth0",
        "fd00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "2002:a00:1::",
        "64:ff9b::a9fe:a9fe",
        "2001:0:4136:e378:8000:63bf:f5ff:fffe",
    ],
)
def test_local_addresses_are_not_public(address: str) -> None:
    assert not egress.is_public(address)


@pytest.mark.parametrize(
    "address", ["151.101.0.223", "2a04:4e42::223", "::ffff:151.101.0.223"]
)
def test_internet_addresses_are_public(address: str) -> None:
    assert egress.is_public(address)


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("pypi.org", True),
        ("files.pythonhosted.org", False),
        ("cdn.example.com", True),
        ("a.b.example.com", True),
        ("example.com", False),
        ("badexample.com", False),
        ("*.cdn.example.com", True),
        ("*.org", False),
        ("*", False),
    ],
)
def test_hosts_are_matched_by_name_or_subdomain(
    host: str, allowed: bool
) -> None:
    assert egress.host_allowed(host, ["pypi.org", "*.example.com"]) is allowed
    assert egress.host_allowed(host, ["*"])


def _resolving_to(
    monkeypatch: pytest.MonkeyPatch, *addresses: str
) -> list[tuple]:
    """Makes every name resolve to the addresses; returns the lookups."""
    lookups = []

    async def getaddrinfo(
        _: asyncio.AbstractEventLoop, host: str, port: int, **__: object
    ) -> list[tuple]:
        lookups.append((host, port))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in addresses
        ]

    monkeypatch.setattr(
        asyncio.BaseEventLoop, "getaddrinfo", getaddrinfo, raising=True
    )
    return lookups


def test_host_resolving_to_a_private_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolving_to(monkeypatch, "151.101.0.223", "10.0.0.7")

    with pytest.raises(egress.RefusedError, match="10.0.0.7"):
        asyncio.run(egress.resolve("pypi.org", 443))


def test_local_names_are_refused_without_a_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups = _resolving_to(monkeypatch, "151.101.0.223")

    with pytest.raises(egress.RefusedError, match="local name"):
        asyncio.run(egress.resolve("postgres", 443))
    assert lookups == []


def _through_proxy(
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    token: str | None = "secret",
    revoke: bool = False,
) -> tuple[str, list[str]]:
    """Asks the proxy to tunnel to a target; returns its answer and log.

    The proxy grants `*.example.com` to the token `secret`. Every name
    resolves to a local server that answers `hello`, standing in for an
    HTTPS site, except `private.example.com`, which resolves to a private
    address. `{port}` in the target is that server's port.
    """

    async def resolve(host: str, _: int) -> str:
        if host == "private.example.com":
            raise egress.RefusedError(f"{host} resolves to 10.0.0.7")
        return "127.0.0.1"

    async def answer(
        _: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.write(b"hello")
        await writer.drain()
        writer.close()

    async def run() -> str:
        upstream = await asyncio.start_server(answer, "127.0.0.1", 0)
        port = upstream.sockets[0].getsockname()[1]
        monkeypatch.setattr(egress, "_HTTPS_PORT", port)
        proxy = egress.Proxy()
        proxy.grant("secret", ["*.example.com"], refusals.append)
        if revoke:
            proxy.revoke("secret")
        await proxy.start(socket.create_server(("127.0.0.1", 0)))
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        where = target.format(port=port)
        head = f"CONNECT {where} HTTP/1.1\r\nHost: {where}\r\n"
        if token is not None:
            secret = base64.b64encode(f"bloom:{token}".encode()).decode()
            head += f"Proxy-Authorization: Basic {secret}\r\n"
        writer.write(f"{head}\r\n".encode())
        received = await reader.read()
        writer.close()
        await proxy.close()
        upstream.close()
        return received.decode()

    monkeypatch.setattr(egress, "resolve", resolve)
    refusals: list[str] = []
    return asyncio.run(run()), refusals


def test_proxy_tunnels_to_a_granted_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer, refusals = _through_proxy(monkeypatch, "api.example.com:{port}")

    assert answer == "HTTP/1.1 200 Connection established\r\n\r\nhello"
    assert refusals == []


@pytest.mark.parametrize(
    ("token", "revoke"), [(None, False), ("wrong", False), ("secret", True)]
)
def test_proxy_requires_a_valid_token(
    monkeypatch: pytest.MonkeyPatch, token: str | None, revoke: bool
) -> None:
    answer, _ = _through_proxy(
        monkeypatch, "api.example.com:{port}", token, revoke
    )

    assert answer.startswith("HTTP/1.1 407 ")


@pytest.mark.parametrize(
    ("target", "reason"),
    [
        ("pypi.org:{port}", "pypi.org is not among the hosts it may reach"),
        ("private.example.com:{port}", "resolves to 10.0.0.7"),
        ("api.example.com:80", "only HTTPS"),
    ],
)
def test_proxy_refuses_and_says_why(
    monkeypatch: pytest.MonkeyPatch, target: str, reason: str
) -> None:
    answer, refusals = _through_proxy(monkeypatch, target)

    assert answer.startswith("HTTP/1.1 403 ")
    assert reason in answer
    assert reason in refusals[0]
