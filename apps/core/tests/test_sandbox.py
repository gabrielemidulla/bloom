"""Tests of sandbox policy: what a module may do, by tier, and approvals."""

import array
import asyncio
import json
import pathlib
import socket
import threading

import pytest

from app import egress
from app import manifest
from app import sandbox
from app import schemas

Tier = schemas.SandboxTier

_MANIFEST = """
[project]
name = "weather"
version = "0.1.0"

[tool.bloom]
manifest = 1
name = "Weather"
entrypoint = "main:app"
permissions = ["models"]
"""


def _module(
    table: str = "", permissions: str = '["models"]'
) -> manifest.Manifest:
    text = _MANIFEST.replace('["models"]', permissions)
    return manifest.parse(f"{text}\n[tool.bloom.sandbox]\n{table}")


def _info(tier: Tier, unconfined: bool = False) -> schemas.SandboxInfo:
    return schemas.SandboxInfo(
        tier=tier,
        landlock_abi=0,
        unconfined_network=unconfined,
        warnings=[],
    )


def test_access_is_what_the_manifest_asks_for() -> None:
    access = sandbox.access(_module('network = ["b.example.com", "a.org"]'))

    assert access == {
        "permissions": ["models"],
        "network": ["a.org", "b.example.com"],
        "memory_mb": 1024,
        "pids": 256,
        "disk_mb": 2048,
    }


def test_asking_for_the_same_or_less_is_no_widening() -> None:
    approved = sandbox.access(
        _module('network = ["*.example.com"]\nmemory_mb = 2048')
    )
    current = sandbox.access(
        _module('network = ["api.example.com"]', permissions="[]")
    )

    assert sandbox.widening(approved, current) == []


def test_widening_says_what_is_new() -> None:
    approved = sandbox.access(_module('network = ["api.example.com"]'))
    current = sandbox.access(
        _module(
            'network = ["api.example.com", "*.example.com", "*"]\npids = 512',
            permissions='["models", "tools"]',
        )
    )

    assert sandbox.widening(approved, current) == [
        "It now asks to use Bloom's tools for the people who use it.",
        "It now asks to reach any host on the internet.",
        "It now asks to reach *.example.com over the internet.",
        "It now asks for 512 processes (approved: 256).",
    ]


def test_install_reaches_indexes_and_its_git_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UV_INDEX", "corp=https://pypi.corp.example.com/simple")

    hosts = sandbox.install_hosts("https://git.example.com/a/b.git@main")

    assert "pypi.org" in hosts
    assert "pypi.corp.example.com" in hosts
    assert "git.example.com" in hosts
    assert "git.example.com" not in sandbox.install_hosts("/srv/modules/a")


def test_full_tier_runs_network_modules_without_warnings() -> None:
    module = _module('network = ["api.example.com"]')

    described = sandbox.describe(module, _info(Tier.FULL))

    assert described.network == ["api.example.com"]
    assert described.warnings == []
    assert sandbox.refusal(module, _info(Tier.FULL)) is None


def test_any_host_is_a_warning() -> None:
    described = sandbox.describe(_module('network = ["*"]'), _info(Tier.FULL))

    assert "any host on the internet" in described.warnings[0]


@pytest.mark.parametrize("tier", [Tier.FILESYSTEM, Tier.UID])
def test_lower_tiers_refuse_network_modules_unless_allowed(tier: Tier) -> None:
    networked = _module('network = ["api.example.com"]')

    refused = sandbox.refusal(networked, _info(tier))
    allowed = sandbox.refusal(networked, _info(tier, unconfined=True))
    described = sandbox.describe(networked, _info(tier, unconfined=True))

    assert refused is not None
    assert "BLOOM_ALLOW_UNCONFINED_NETWORK=1" in refused
    assert allowed is None
    assert "may connect to anything its sandbox" in described.warnings[0]
    assert sandbox.refusal(_module(), _info(tier)) is None


def test_unsandboxed_modules_are_warned_about() -> None:
    described = sandbox.describe(_module(), _info(Tier.UNSANDBOXED))

    assert "without a sandbox" in described.warnings[0]


def test_development_runs_unsandboxed() -> None:
    box = asyncio.run(sandbox.start("", allow_unconfined_network=False))

    assert box.info.tier == Tier.UNSANDBOXED
    assert box.info.warnings[0].startswith("Unsandboxed: development.")


def _serve_launcher(
    tmp_path: pathlib.Path, capabilities: dict, done: threading.Event
) -> str:
    """Answers core's probe and egress requests, as the launcher does."""
    path = str(tmp_path / "launcher.sock")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    listener.bind(path)
    listener.listen(1)
    egress = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        connection, _ = listener.accept()
        for reply, fds in (
            (capabilities, []),
            ({"port": egress.getsockname()[1]}, [egress.fileno()]),
        ):
            request = json.loads(connection.recv(4096))
            message = json.dumps({"id": request["id"], "ok": reply})
            rights = array.array("i", fds)
            connection.sendmsg(
                [message.encode()],
                [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)] if fds else [],
            )
        # Hanging up would stop core: the launcher keeps the connection.
        done.wait()
        connection.close()

    threading.Thread(target=serve, daemon=True).start()
    return path


@pytest.mark.parametrize(
    ("abi", "isolated", "tier", "reason"),
    [
        (6, True, Tier.FULL, None),
        (6, False, Tier.FILESYSTEM, "network of its own"),
        (3, True, Tier.FILESYSTEM, "(ABI 3) limits files"),
    ],
)
def test_network_is_confined_only_by_a_sandbox_without_network(
    tmp_path: pathlib.Path,
    abi: int,
    isolated: bool,
    tier: Tier,
    reason: str | None,
) -> None:
    done = threading.Event()
    capabilities = {
        "tier": tier.value,
        "landlock_abi": abi,
        "seccomp": True,
        "isolated": isolated,
    }
    path = _serve_launcher(tmp_path, capabilities, done)
    networked = _module('network = ["api.example.com"]')

    try:
        box = asyncio.run(sandbox.start(path, allow_unconfined_network=False))
    finally:
        done.set()

    assert box.info.tier == tier
    assert box.confined
    if reason is None:
        assert box.info.warnings == []
        assert sandbox.refusal(networked, box.info) is None
    else:
        assert reason in box.info.warnings[0]
        assert "network_mode: none" in sandbox.refusal(networked, box.info)


def test_a_reused_pid_is_a_new_process(tmp_path: pathlib.Path) -> None:
    core_end, launcher_end = socket.socketpair(
        socket.AF_UNIX, socket.SOCK_SEQPACKET
    )
    policy = sandbox.Policy(uid=1, read=(), write=())
    crashed = 3

    async def main() -> tuple[int, int | None, int, dict]:
        loop = asyncio.get_running_loop()
        launcher_end.setblocking(False)
        client = sandbox._Client(core_end)
        box = sandbox.Confined(_info(Tier.FULL), client, egress.Proxy())

        async def spawned(pid: int, exit_code: int | None) -> sandbox.Process:
            launch = asyncio.create_task(
                box.launch(["/bin/true"], {}, tmp_path, policy, print)
            )
            request = json.loads(await loop.sock_recv(launcher_end, 1 << 16))
            reply = {"id": request["id"], "ok": {"pid": pid}}
            launcher_end.send(json.dumps(reply).encode())
            if exit_code is not None:
                exit_event = {"event": "exit", "pid": pid, "code": exit_code}
                launcher_end.send(json.dumps(exit_event).encode())
            return await launch

        first = await spawned(42, exit_code=crashed)
        first_code = await first.wait()
        second = await spawned(42, exit_code=None)
        await asyncio.sleep(0.05)
        running = second.returncode
        exit_event = {"event": "exit", "pid": 42, "code": 0}
        launcher_end.send(json.dumps(exit_event).encode())
        second_code = await second.wait()
        loop.remove_reader(core_end.fileno())
        return first_code, running, second_code, client._exits

    try:
        first, running, second, waiting = asyncio.run(main())
    finally:
        core_end.close()
        launcher_end.close()

    assert first == crashed
    assert running is None
    assert second == 0
    assert waiting == {}


def test_a_request_that_cannot_be_sent_is_forgotten() -> None:
    core_end, launcher_end = socket.socketpair(
        socket.AF_UNIX, socket.SOCK_SEQPACKET
    )

    async def main() -> dict:
        client = sandbox._Client(core_end)
        with pytest.raises(OSError):
            await client.call("spawn", argv=["x" * (8 << 20)])
        asyncio.get_running_loop().remove_reader(core_end.fileno())
        return client._replies

    try:
        assert asyncio.run(main()) == {}
    finally:
        core_end.close()
        launcher_end.close()


def test_core_does_not_start_without_its_sandbox_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(sandbox, "_CONNECT_TIMEOUT", 0.1)

    with pytest.raises(sandbox.SandboxError) as missing:
        asyncio.run(sandbox.start(str(tmp_path / "missing.sock"), False))

    assert "cannot reach the sandbox service" in str(missing.value)
    assert "as root" in str(missing.value)


def test_core_does_not_start_when_its_sandbox_service_hangs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(sandbox, "_CONNECT_TIMEOUT", 0.1)
    path = str(tmp_path / "launcher.sock")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    listener.bind(path)
    listener.listen(1)

    try:
        with pytest.raises(sandbox.SandboxError):
            asyncio.run(asyncio.wait_for(sandbox.start(path, False), 5))
    finally:
        listener.close()
