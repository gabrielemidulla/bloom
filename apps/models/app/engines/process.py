"""Running engine servers as child processes on local ports."""

import asyncio
import collections
import contextlib
import dataclasses
import logging
import os
import pathlib
import signal
import socket

import httpx

from app import hardware
from app import scheduler

_LOG = logging.getLogger(__name__)
_STOP_TIMEOUT = 15


@dataclasses.dataclass
class ProcessHandle:
    """A child process serving an OpenAI-style API on a local port.

    Attributes:
        base_url: `http://127.0.0.1:<port>/v1`.
        process: The child process.
        log_path: Where its output goes.
        device: Device id it runs on.
        gpu_baseline_mb: GPU memory in use before it started, so its own
            usage can be measured where NVML cannot see its PID.
        headers: Headers every request to it carries, e.g. its API key.
    """

    base_url: str
    process: asyncio.subprocess.Process
    log_path: pathlib.Path
    device: str
    gpu_baseline_mb: int | None = None
    headers: dict[str, str] = dataclasses.field(default_factory=dict)


class Ports:
    """Hands out free local ports, starting at a configured one."""

    def __init__(self, first: int) -> None:
        self._first = first
        self._taken: set[int] = set()

    def take(self) -> int:
        """Returns a port nothing listens on, and reserves it."""
        port = self._first
        while True:
            if port not in self._taken and _is_free(port):
                self._taken.add(port)
                return port
            port += 1

    def give_back(self, port: int) -> None:
        """Releases a port."""
        self._taken.discard(port)


def _is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def gpu_index(device: str) -> int | None:
    """Returns the CUDA index of `cuda:<n>`, None for other devices."""
    kind, _, index = device.partition(":")
    return int(index) if kind == "cuda" else None


def device_env(device: str) -> dict[str, str]:
    """Returns environment variables restricting a child to one device.

    A CPU child sees no CUDA devices at all, so it cannot allocate on one.
    """
    env = dict(os.environ)
    index = gpu_index(device)
    if index is not None:
        env["CUDA_VISIBLE_DEVICES"] = str(index)
    elif device == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = ""
    return env


async def start(
    command: list[str],
    *,
    port: int,
    device: str,
    log_path: pathlib.Path,
    env: dict[str, str],
    cwd: pathlib.Path | None = None,
    headers: dict[str, str] | None = None,
) -> ProcessHandle:
    """Starts a server process with its output appended to `log_path`.

    Args:
        command: The program and its arguments.
        port: Port it listens on, on loopback.
        device: Device id it runs on.
        log_path: Where its output goes.
        env: Its whole environment.
        cwd: Its working directory; ours if None.
        headers: Headers every request to it must carry.

    Returns:
        The handle of the started process.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    index = gpu_index(device)
    baseline = hardware.gpu_used_mb(index) if index is not None else None
    _LOG.info("Starting %s", " ".join(command))
    with log_path.open("ab") as log:
        log.write(f"\n$ {' '.join(command)}\n".encode())
        log.flush()
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
    return ProcessHandle(
        base_url=f"http://127.0.0.1:{port}/v1",
        process=process,
        log_path=log_path,
        device=device,
        gpu_baseline_mb=baseline,
        headers=headers or {},
    )


async def health(handle: ProcessHandle, path: str) -> bool:
    """Probes `path` on the server.

    Returns:
        Whether it answered 200.

    Raises:
        RuntimeError: The process exited; the message ends with its log.
    """
    if handle.process.returncode is not None:
        raise RuntimeError(
            f"the engine exited with code {handle.process.returncode}: "
            f"{tail(handle.log_path)}"
        )
    root = handle.base_url.removesuffix("/v1")
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            reply = await client.get(root + path, headers=handle.headers)
    except httpx.HTTPError:
        return False
    return reply.status_code == httpx.codes.OK


async def stop(handle: ProcessHandle) -> None:
    """Terminates the process group, killing it if it lingers."""
    process = handle.process
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(process.wait(), _STOP_TIMEOUT)
        except TimeoutError:
            _LOG.warning("Engine %s ignored SIGTERM; killing it", process.pid)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()


def tail(path: pathlib.Path, lines: int = 5) -> str:
    """Returns the last lines of a log, joined, for error messages."""
    try:
        with path.open(encoding="utf-8", errors="replace") as log:
            last = collections.deque(log, maxlen=lines)
    except OSError:
        return "(no log)"
    return " | ".join(line.strip() for line in last if line.strip())


def port_of(handle: scheduler.Handle) -> int:
    """Returns the port of a local handle."""
    return int(handle.base_url.rsplit(":", 1)[1].split("/", 1)[0])
