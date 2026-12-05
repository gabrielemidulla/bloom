"""Module sandboxes: what a module's process may do, and how that is enforced.

A module runs as its own user, sees the system's runtime, its code and
virtualenv read-only, and its data and socket directories read-write;
nothing else. It reaches core over a Unix socket and the internet only as
its manifest declares, through core's egress proxy. Its policy is
mechanism-neutral: `Sandbox.launch(command, policy)` is the one seam, so
another backend (a container per module) could enforce the same policy.

In the stack, `app.launcher` (root, PID 1 of the sandbox container, which
has no network) enforces it: a user per module, rlimits, Landlock and
seccomp. Core reaches it over a Unix socket. How much of that this machine
supports is the **tier**, probed once at boot. Outside the stack (tests,
local development) nothing is enforced, and the tier says so.
"""

import array
import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
import contextlib
import dataclasses
import json
import logging
import os
import pathlib
import shutil
import signal
import socket
from typing import Any

from app import egress
from app import manifest
from app import schemas
from app import security

_logger = logging.getLogger(__name__)

Tier = schemas.SandboxTier

# What every sandboxed process may read: the system's runtime and the
# handful of files in /etc that Python, TLS and name lookups read.
SYSTEM_READ = (
    "/usr",
    "/lib",
    "/lib64",
    "/bin",
    "/sbin",
    "/etc/alternatives",
    "/etc/ca-certificates",
    "/etc/ca-certificates.conf",
    "/etc/gai.conf",
    "/etc/group",
    "/etc/host.conf",
    "/etc/hosts",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/localtime",
    "/etc/mime.types",
    "/etc/nsswitch.conf",
    "/etc/os-release",
    "/etc/passwd",
    "/etc/resolv.conf",
    "/etc/ssl",
    "/etc/timezone",
    "/proc",
    "/sys/devices/system/cpu",
    "/sys/fs/cgroup",
)
# Devices every process may read and write.
DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom")
# Package indexes `uv sync` may reach at install, besides those configured
# with UV_* variables, and where uv downloads a Python it lacks.
INSTALL_HOSTS = (
    "pypi.org",
    "files.pythonhosted.org",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)
# Processes and threads an install may run: uv and the build backends.
INSTALL_PIDS = 1024
_INDEX_VARIABLES = (
    "UV_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "UV_EXTRA_INDEX_URL",
    "UV_INDEX",
)
# How long core waits for the sandbox service when it starts, before it
# stops and is restarted.
_CONNECT_TIMEOUT = 30.0
_PERMISSIONS = {
    "models": "use AI models through Bloom",
    "events": "send live updates to people's dashboards",
    "tools": "use Bloom's tools for the people who use it",
}


class SandboxError(Exception):
    """The launcher refused or failed a request; the message says why."""


@dataclasses.dataclass(frozen=True)
class Directory:
    """A directory a process owns, prepared before it starts.

    Attributes:
        path: The directory.
        mode: Its permission bits.
        core_group: Owned by core's group, so core can reach a socket in it;
            otherwise by the module's own group.
        fresh: Emptied first.
    """

    path: pathlib.Path
    mode: int
    core_group: bool = False
    fresh: bool = False


@dataclasses.dataclass(frozen=True)
class Policy:
    """What one process may do, whatever enforces it.

    Attributes:
        uid: The module's own user.
        read: Paths it may read and execute.
        write: Paths it may also write.
        hosts: Hosts it may reach over HTTPS through the egress proxy; empty
            for no network.
        limits: `memory_mb`, `pids` and `disk_mb`, for those that apply.
        quota: The directory whose size `disk_mb` limits.
        dirs: Directories it owns, created and handed to it first.
        core_link: Where core's socket appears for it, if it calls core.
    """

    uid: int
    read: tuple[pathlib.Path, ...]
    write: tuple[pathlib.Path, ...]
    hosts: tuple[str, ...] = ()
    limits: Mapping[str, int] = dataclasses.field(default_factory=dict)
    quota: pathlib.Path | None = None
    dirs: tuple[Directory, ...] = ()
    core_link: pathlib.Path | None = None


def system_paths() -> tuple[pathlib.Path, ...]:
    """Returns the system paths every process may read."""
    return tuple(pathlib.Path(path) for path in SYSTEM_READ)


def install_hosts(source: str | None) -> tuple[str, ...]:
    """Returns the hosts an install may reach: indexes and its git host.

    Args:
        source: Where the module came from, `<git URL>@<ref>` or a path.

    Returns:
        Host names for the egress proxy.
    """
    hosts = list(INSTALL_HOSTS)
    urls = [os.environ.get(variable, "") for variable in _INDEX_VARIABLES]
    if source and "://" in source:
        urls.append(source)
    for url in " ".join(urls).split():
        host = egress.host_of(url.rpartition("=")[2])
        if host and host not in hosts:
            hosts.append(host)
    return tuple(hosts)


def access(module_manifest: manifest.Manifest) -> dict[str, Any]:
    """Returns what a module asks for, as stored when an admin approves it.

    Args:
        module_manifest: Its manifest.

    Returns:
        Its permissions, network hosts and limits, as JSON.
    """
    box = module_manifest.bloom.sandbox
    return {
        "permissions": sorted(module_manifest.bloom.permissions),
        "network": sorted(box.network),
        "memory_mb": box.memory_mb,
        "pids": box.pids,
        "disk_mb": box.disk_mb,
    }


def widening(
    approved: Mapping[str, Any], current: Mapping[str, Any]
) -> list[str]:
    """Says, for people, what a module asks for beyond what was approved.

    Args:
        approved: `access()` as an admin approved it.
        current: `access()` of its manifest now.

    Returns:
        One sentence per new permission, host or higher limit; empty if it
        asks for nothing more.
    """
    changes = [
        f"It now asks to {_PERMISSIONS.get(permission, permission)}."
        for permission in current["permissions"]
        if permission not in approved.get("permissions", [])
    ]
    for host in current["network"]:
        if egress.host_allowed(host, approved.get("network", [])):
            continue
        if host == "*":
            changes.append("It now asks to reach any host on the internet.")
        else:
            changes.append(f"It now asks to reach {host} over the internet.")
    for key, what in (
        ("memory_mb", "MB of memory"),
        ("pids", "processes"),
        ("disk_mb", "MB of disk"),
    ):
        before = approved.get(key, current[key])
        if current[key] > before:
            changes.append(
                f"It now asks for {current[key]} {what} (approved: {before})."
            )
    return changes


def describe(
    module_manifest: manifest.Manifest, info: schemas.SandboxInfo
) -> schemas.ModuleSandbox:
    """Describes a module's sandbox for the API, on this machine.

    Args:
        module_manifest: Its manifest.
        info: What this machine enforces.

    Returns:
        Its policy, with warnings for what this machine cannot enforce.
    """
    box = module_manifest.bloom.sandbox
    warnings = []
    if "*" in box.network:
        warnings.append(
            "It may reach any host on the internet, and send anything it "
            "can read there."
        )
    if box.network and info.tier in (Tier.FILESYSTEM, Tier.UID):
        warnings.append(
            "This machine cannot limit its connections to the hosts it "
            "declares, so it runs only if BLOOM_ALLOW_UNCONFINED_NETWORK=1, "
            "and then may connect to anything its sandbox can reach."
            if not info.unconfined_network
            else "This machine cannot limit its connections to the hosts "
            "it declares: it may connect to anything its sandbox can reach."
        )
    if info.tier == Tier.UNSANDBOXED:
        warnings.append(
            "It runs without a sandbox here: it can read and change "
            "everything Bloom can."
        )
    return schemas.ModuleSandbox(
        tier=info.tier,
        network=box.network,
        memory_mb=box.memory_mb,
        pids=box.pids,
        disk_mb=box.disk_mb,
        warnings=warnings,
    )


def refusal(
    module_manifest: manifest.Manifest, info: schemas.SandboxInfo
) -> str | None:
    """Says why a module may not run on this machine, if it may not.

    Args:
        module_manifest: Its manifest.
        info: What this machine enforces.

    Returns:
        The reason, for people; None if it may run.
    """
    if (
        module_manifest.bloom.sandbox.network
        and info.tier in (Tier.FILESYSTEM, Tier.UID)
        and not info.unconfined_network
    ):
        return (
            "It asks for network access, and this machine cannot limit it "
            "to the hosts it declares: that needs Linux 6.7 or later "
            "(Landlock network rules) and a sandbox service without a "
            "network of its own (`network_mode: none`, as in compose.yaml). "
            "Set BLOOM_ALLOW_UNCONFINED_NETWORK=1 to run it anyway, with "
            "unconfined network access."
        )
    return None


class Process:
    """A process started by a sandbox.

    Attributes:
        pid: Its process id.
        stdout: Its output, standard error included.
    """

    def __init__(
        self,
        pid: int,
        stdout: asyncio.StreamReader,
        exited: asyncio.Future[int],
        send_signal: Callable[[int], Awaitable[None]],
    ) -> None:
        self.pid = pid
        self.stdout = stdout
        self._exited = exited
        self._send_signal = send_signal

    @property
    def returncode(self) -> int | None:
        """Its exit status once it has exited; negative for a signal."""
        return self._exited.result() if self._exited.done() else None

    async def wait(self) -> int:
        """Waits for it to exit and returns its status."""
        return await asyncio.shield(self._exited)

    async def signal(self, signum: int) -> None:
        """Signals it and every process of its session, if it runs."""
        if not self._exited.done():
            await self._send_signal(signum)


class Sandbox:
    """Runs processes as core's own user, enforcing nothing.

    Used outside the stack, in development and tests, where core runs
    without a sandbox service.

    Attributes:
        info: What this machine enforces.
    """

    def __init__(self, info: schemas.SandboxInfo) -> None:
        self.info = info

    @property
    def confined(self) -> bool:
        """Whether processes run in their own sandbox."""
        return False

    async def launch(
        self,
        argv: Sequence[str],
        env: Mapping[str, str],
        cwd: pathlib.Path,
        policy: Policy,
        log: Callable[[str], None],
    ) -> Process:
        """Starts a process under a policy.

        Args:
            argv: The command; `argv[0]` is a path.
            env: Its whole environment.
            cwd: Its working directory.
            policy: What it may do.
            log: Where refused connections are reported, for people.

        Returns:
            The process.
        """
        del policy, log
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=dict(env),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        assert process.stdout is not None

        async def send_signal(signum: int) -> None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signum)

        exited = asyncio.ensure_future(process.wait())
        return Process(process.pid, process.stdout, exited, send_signal)

    async def seal(self, path: pathlib.Path) -> None:
        """Makes a tree root's and read-only for everyone else.

        Args:
            path: The tree, under the data directory.
        """
        del path

    def sealed(self, path: pathlib.Path) -> bool:
        """Says whether a tree is sealed, by its top directory."""
        del path
        return True

    async def remove(self, path: pathlib.Path) -> None:
        """Deletes a file or tree under the data directory, if it exists.

        Args:
            path: What to delete.
        """
        if path.is_symlink() or path.is_file():
            path.unlink()
        else:
            await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)


class _Client:
    """Talks to the launcher over the socket core inherited from it."""

    def __init__(self, channel: socket.socket) -> None:
        self._channel = channel
        self._channel.setblocking(False)
        self._next = 0
        self._replies: dict[int, asyncio.Future[dict[str, Any]]] = {}
        # Exits of running processes, by pid: pids are reused.
        self._exits: dict[int, asyncio.Future[int]] = {}
        asyncio.get_running_loop().add_reader(channel.fileno(), self._receive)

    def _receive(self) -> None:
        while True:
            try:
                data, ancillary, _, _ = self._channel.recvmsg(
                    1 << 20, socket.CMSG_SPACE(4)
                )
            except BlockingIOError:
                return
            except OSError:
                data, ancillary = b"", []
            if not data:
                # Its modules are gone with it. Compose restarts core, which
                # then finds the sandbox service again.
                _logger.error("The sandbox service has gone; core stops.")
                asyncio.get_running_loop().remove_reader(self._channel.fileno())
                for future in self._replies.values():
                    if not future.done():
                        future.set_exception(
                            SandboxError("The sandbox service has gone.")
                        )
                os.kill(os.getpid(), signal.SIGTERM)
                return
            message = json.loads(data)
            for level, kind, payload in ancillary:
                if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                    message["ok"]["fd"] = array.array("i", payload[:4])[0]
            if message.get("event") == "exit":
                future = self._exits.pop(message["pid"], None)
                if future is not None:
                    future.set_result(message["code"])
                continue
            started = message.get("ok")
            if isinstance(started, dict) and "pid" in started:
                # A spawn's exit is awaited from here on: the next message
                # may be that exit.
                future = asyncio.get_running_loop().create_future()
                started["exited"] = self._exits[started["pid"]] = future
            reply = self._replies.pop(message.get("id"), None)
            if reply is not None and not reply.done():
                reply.set_result(message)

    async def call(self, op: str, fd: int | None = None, **fields: Any) -> Any:
        """Sends a request and waits for its reply.

        Args:
            op: The operation.
            fd: A file descriptor to pass along, if any.
            **fields: The request's fields.

        Returns:
            The reply's `ok` value.

        Raises:
            SandboxError: The launcher refused or failed.
        """
        self._next += 1
        reply = asyncio.get_running_loop().create_future()
        self._replies[self._next] = reply
        data = json.dumps({"op": op, "id": self._next, **fields}).encode()
        try:
            if fd is None:
                self._channel.send(data)
            else:
                rights = array.array("i", [fd])
                self._channel.sendmsg(
                    [data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, rights)]
                )
        except BaseException:
            del self._replies[self._next]
            raise
        message = await reply
        if "error" in message:
            raise SandboxError(message["error"])
        return message["ok"]


class Confined(Sandbox):
    """Runs processes in their own sandbox, through the root launcher."""

    def __init__(
        self,
        info: schemas.SandboxInfo,
        client: _Client,
        proxy: egress.Proxy,
    ) -> None:
        super().__init__(info)
        self._client = client
        self._proxy = proxy

    @property
    def confined(self) -> bool:
        """Whether processes run in their own sandbox."""
        return True

    async def launch(
        self,
        argv: Sequence[str],
        env: Mapping[str, str],
        cwd: pathlib.Path,
        policy: Policy,
        log: Callable[[str], None],
    ) -> Process:
        """Starts a process under a policy; see `Sandbox.launch`."""
        env = dict(env)
        token = None
        connect_ports = None
        if policy.hosts:
            token = security.new_token()
            self._proxy.grant(token, policy.hosts, log)
            url = f"http://bloom:{token}@127.0.0.1:{self._proxy.port}"
            for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
                env[variable] = env[variable.lower()] = url
            if self.info.tier == Tier.FULL:
                connect_ports = [self._proxy.port]
        read, write = [*system_paths(), *policy.read], list(policy.write)
        write += [pathlib.Path(device) for device in DEVICES]
        request = {
            "uid": policy.uid,
            "argv": list(argv),
            "env": env,
            "cwd": str(cwd),
            "read": [str(path) for path in read],
            "write": [str(path) for path in write],
            "inet": bool(policy.hosts),
            "connect_ports": connect_ports,
            "limits": dict(policy.limits),
            "quota": str(policy.quota) if policy.quota else None,
            "dirs": [
                {
                    "path": str(directory.path),
                    "mode": directory.mode,
                    "core_group": directory.core_group,
                    "fresh": directory.fresh,
                }
                for directory in policy.dirs
            ],
            "link_core": str(policy.core_link) if policy.core_link else None,
        }
        loop = asyncio.get_running_loop()
        read_end, write_end = os.pipe()
        try:
            started = await self._client.call("spawn", write_end, **request)
        except BaseException:
            os.close(read_end)
            if token:
                self._proxy.revoke(token)
            raise
        finally:
            os.close(write_end)
        stdout = asyncio.StreamReader()
        transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(stdout),
            os.fdopen(read_end, "rb", buffering=0),
        )
        pid, exited = started["pid"], started["exited"]

        def done(_: asyncio.Future[int]) -> None:
            if token:
                self._proxy.revoke(token)

        exited.add_done_callback(done)

        async def send_signal(signum: int) -> None:
            with contextlib.suppress(SandboxError):
                await self._client.call("kill", pid=pid, signal=signum)

        del transport
        return Process(pid, stdout, exited, send_signal)

    async def seal(self, path: pathlib.Path) -> None:
        """Makes a tree root's and read-only; see `Sandbox.seal`."""
        await self._client.call("chown", path=str(path), uid=0)

    def sealed(self, path: pathlib.Path) -> bool:
        """Says whether a tree is sealed, by its top directory."""
        try:
            return path.stat().st_uid == 0
        except FileNotFoundError:
            return True

    async def remove(self, path: pathlib.Path) -> None:
        """Deletes a file or tree; see `Sandbox.remove`."""
        if path.exists() or path.is_symlink():
            await self._client.call("remove", path=str(path))


def _info(
    tier: Tier,
    abi: int,
    reason: str | None,
    allow_unconfined: bool,
    isolated: bool = False,
) -> schemas.SandboxInfo:
    warnings = [reason] if reason else []
    lower = tier in (Tier.FILESYSTEM, Tier.UID)
    if lower and allow_unconfined and isolated:
        warnings.append(
            "BLOOM_ALLOW_UNCONFINED_NETWORK is set: modules that ask for the "
            "network may open TCP connections inside the sandbox, to each "
            "other included. It has no network, so the egress proxy is "
            "still their only way out."
        )
    elif lower and allow_unconfined:
        warnings.append(
            "BLOOM_ALLOW_UNCONFINED_NETWORK is set: modules that ask for the "
            "network may connect anywhere, this machine's network included."
        )
    elif lower:
        warnings.append(
            "Modules that ask for network access are refused: this kernel "
            "cannot limit their connections. Set "
            "BLOOM_ALLOW_UNCONFINED_NETWORK=1 to run them anyway."
        )
    return schemas.SandboxInfo(
        tier=tier,
        landlock_abi=abi,
        unconfined_network=lower and allow_unconfined,
        warnings=warnings,
    )


async def _connect(path: str) -> socket.socket:
    """Connects to the launcher, waiting for the sandbox service to start."""
    while True:
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            channel.connect(path)
        except OSError:
            channel.close()
            await asyncio.sleep(0.5)
        else:
            return channel


async def start(
    launcher_socket: str, allow_unconfined_network: bool
) -> Sandbox:
    """Connects to the launcher, if core runs with one, and probes it.

    Args:
        launcher_socket: The sandbox service's socket; empty outside the
            stack (development).
        allow_unconfined_network: Whether modules that ask for the network
            may run where it cannot be confined.

    Returns:
        The sandbox modules run in.

    Raises:
        SandboxError: Core runs with a sandbox service that does not answer.
            Core stops rather than run modules unconfined; Compose restarts
            it.
    """
    if not launcher_socket:
        info = _info(Tier.UNSANDBOXED, 0, None, allow_unconfined_network)
        info.warnings.append(
            "Unsandboxed: development. Core runs outside its container, so "
            "modules run as core's own user."
        )
        return Sandbox(info)
    try:
        async with asyncio.timeout(_CONNECT_TIMEOUT):
            client = _Client(await _connect(launcher_socket))
            probe = await client.call("probe")
    except TimeoutError:
        raise SandboxError(
            f"Core cannot reach the sandbox service at {launcher_socket}, "
            f"which did not answer in {_CONNECT_TIMEOUT:.0f} s, so it stops "
            "rather than run modules without their sandbox. Start the "
            "`sandbox` service of compose.yaml, as root (without `user:`); "
            "core starts again once it answers."
        ) from None
    tier, abi = Tier(probe["tier"]), probe["landlock_abi"]
    reasons = []
    if not probe["isolated"]:
        reasons.append(
            "The sandbox container has a network of its own, so modules' "
            "connections cannot be confined to the egress proxy. Give the "
            "`sandbox` service `network_mode: none`, as in compose.yaml."
        )
    if tier == Tier.UID:
        reasons.append(
            "This kernel has no Landlock, so modules are kept apart by "
            "their own users only: they can read every world-readable file."
        )
    elif abi < 4:  # noqa: PLR2004  Landlock's first ABI with network rules.
        reasons.append(
            f"This kernel's Landlock (ABI {abi}) limits files but not "
            "network connections."
        )
    if not probe["seccomp"]:
        reasons.append("seccomp is unavailable too.")
    egress_socket = await client.call("egress")
    proxy = egress.Proxy()
    await proxy.start(socket.socket(fileno=egress_socket["fd"]))
    info = _info(
        tier,
        abi,
        " ".join(reasons) or None,
        allow_unconfined_network,
        probe["isolated"],
    )
    return Confined(info, client, proxy)
