"""Runs module processes.

A module process starts on its first request, is ready once it answers
`GET /_bloom/health` on its Unix socket, stops after `idle_timeout` seconds
without requests, and is restarted with backoff if it crashes. A module with
`idle_timeout = 0` is always on: it also starts as soon as it may run, when
core starts or its models finish downloading. Its output is appended to
`<data dir>/logs/<id>.log`. Each start also reads the module's settings
schema and its tools and keeps them in `<data dir>/settings-schemas/` and
`<data dir>/tools/`, so the settings form opens and the tools are listed
without starting the module.

The supervisor keeps its state in memory, so core runs as one process.
"""

import asyncio
from collections.abc import Callable, Coroutine
import contextlib
import dataclasses
import datetime
import json
import logging
import os
import pathlib
import shutil
import signal
import tempfile
import time
from typing import Any

import httpx

from app import manager_schemas
from app import registry
from app import schemas
from app import security

_logger = logging.getLogger(__name__)

Status = schemas.ModuleStatus

READY_TIMEOUT = 120.0
_STOP_TIMEOUT = 10.0
_SYNC_TIMEOUT = 900.0
MAX_RESTARTS = 3
# A process that ran this long before crashing starts a fresh backoff.
_STABLE_AFTER = 60.0
_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_TAIL_BYTES = 256 * 1024
# Environment variables a module inherits from core; everything else,
# including core's secrets, stays out.
_INHERITED = frozenset(
    {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "TZ",
        "TMPDIR",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
    }
)


class StartError(Exception):
    """A module could not be started; the message says why, for people."""


@dataclasses.dataclass(eq=False)
class _Record:
    """What the supervisor knows about one module."""

    module_id: str
    enabled: bool = False
    blocked_reason: str | None = None
    runtime: Status = Status.IDLE
    reason: str | None = None
    module: registry.Installed | None = None
    lock: asyncio.Lock = dataclasses.field(default_factory=asyncio.Lock)
    process: asyncio.subprocess.Process | None = None
    client: httpx.AsyncClient | None = None
    token_hash: str | None = None
    started_at: float = 0.0
    last_activity: float = 0.0
    idle_timeout: int = 0
    active: int = 0
    crashes: int = 0
    stopping: bool = False
    notified: (
        tuple[Status, str | None, schemas.ModuleDownload | None] | None
    ) = None
    # Variants its required slots wait for: (bytes done, bytes total).
    downloads: dict[str, tuple[int, int]] = dataclasses.field(
        default_factory=dict
    )


class Supervisor:
    """Starts, watches and stops module processes."""

    def __init__(
        self,
        data_dir: pathlib.Path,
        core_url: str,
        on_change: Callable[
            [str, Status, str | None, schemas.ModuleDownload | None], None
        ],
    ) -> None:
        """Creates a supervisor; it starts nothing until asked.

        Args:
            data_dir: Core's data directory.
            core_url: Base URL at which module processes reach core.
            on_change: Called with a module's id, status, reason and download
                progress whenever one of them changes.
        """
        self._data_dir = data_dir
        self._core_url = core_url
        self._on_change = on_change
        self._records: dict[str, _Record] = {}
        self._tokens: dict[str, str] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._socket_dir: pathlib.Path | None = None

    def spawn(self, coroutine: Coroutine[None, None, None]) -> None:
        """Runs a background task, keeping a reference until it is done."""
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _record(self, module_id: str) -> _Record:
        return self._records.setdefault(module_id, _Record(module_id))

    def status(self, module_id: str) -> tuple[Status, str | None]:
        """Returns a module's status and the reason for it, if any."""
        record = self._record(module_id)
        if record.runtime in (Status.INSTALLING, Status.FAILED):
            return record.runtime, record.reason
        if not record.enabled:
            if record.blocked_reason:
                return Status.BLOCKED, record.blocked_reason
            return Status.DISABLED, None
        if record.downloads:
            return Status.DOWNLOADING, (
                "Waiting for its models to download: "
                f"{', '.join(sorted(record.downloads))}."
            )
        return record.runtime, record.reason

    def download(self, module_id: str) -> schemas.ModuleDownload | None:
        """Returns the progress of a `downloading` module's downloads."""
        record = self._record(module_id)
        if self.status(module_id)[0] != Status.DOWNLOADING:
            return None
        return schemas.ModuleDownload(
            bytes_done=sum(done for done, _ in record.downloads.values()),
            bytes_total=sum(total for _, total in record.downloads.values()),
        )

    def _notify(self, record: _Record) -> None:
        state = (
            *self.status(record.module_id),
            self.download(record.module_id),
        )
        if state != record.notified:
            record.notified = state
            self._on_change(record.module_id, *state)

    def set_enabled(
        self, module_id: str, enabled: bool, blocked_reason: str | None = None
    ) -> None:
        """Records whether a module may run. Enabling clears a failure.

        Args:
            module_id: The module.
            enabled: Whether it may run.
            blocked_reason: Why it may not, if it was blocked.
        """
        record = self._record(module_id)
        record.enabled = enabled
        record.blocked_reason = blocked_reason
        if not enabled:
            record.downloads.clear()
        if record.runtime == Status.FAILED:
            record.runtime, record.reason, record.crashes = Status.IDLE, None, 0
        self._notify(record)

    def wait_for_downloads(
        self, module: registry.Installed, variants: set[str]
    ) -> None:
        """Keeps a module from starting until variants are downloaded.

        Args:
            module: The module.
            variants: Catalog variants its required slots need.
        """
        record = self._record(module.id)
        record.module = module
        record.downloads = dict.fromkeys(variants, (0, 0))
        self._notify(record)

    def download_progressed(self, download: manager_schemas.Download) -> None:
        """Updates the progress of the modules waiting for a download.

        Args:
            download: The download, as the model manager reports it.
        """
        for record in self._records.values():
            if download.variant in record.downloads:
                record.downloads[download.variant] = (
                    download.bytes_done,
                    download.bytes_total,
                )
                self._notify(record)

    def download_finished(self, download: manager_schemas.Download) -> None:
        """Lets modules waiting for a download start, or blocks them.

        An always-on module whose last download completed starts.

        Args:
            download: The download, completed, failed or cancelled.
        """
        for record in self._records.values():
            if download.variant not in record.downloads:
                continue
            del record.downloads[download.variant]
            if download.status != "completed":
                why = download.error or "it was cancelled"
                record.downloads.clear()
                record.enabled = False
                record.blocked_reason = (
                    f"Downloading {download.variant} failed: {why}. Enable "
                    "the module again to retry."
                )
            elif not record.downloads and record.module is not None:
                self.spawn(self.start_if_always_on(record.module))
            self._notify(record)

    async def start_if_always_on(self, module: registry.Installed) -> None:
        """Starts a module with `idle_timeout = 0` if it may run now.

        A module that is disabled or waits for downloads is left alone; a
        failure to start is in its status and log.

        Args:
            module: The module.
        """
        record = self._record(module.id)
        if (
            module.manifest is None
            or module.manifest.bloom.idle_timeout != 0
            or not record.enabled
            or record.downloads
        ):
            return
        try:
            await self.acquire(module)
        except StartError as e:
            _logger.warning("Module %s did not start: %s", module.id, e)
            return
        self.release(module.id)

    def module_for_token(self, token: str) -> str | None:
        """Returns the module a module token belongs to, if it is valid."""
        return self._tokens.get(security.hash_token(token))

    def _venv(self, module_id: str) -> pathlib.Path:
        return self._data_dir / "venvs" / module_id

    def socket_path(self, module_id: str) -> pathlib.Path:
        """Returns the Unix socket a module process serves on."""
        if self._socket_dir is None:
            # Socket paths are limited to about 100 bytes, so they live in a
            # short private directory rather than the data directory.
            self._socket_dir = pathlib.Path(tempfile.mkdtemp(prefix="bloom-"))
        return self._socket_dir / f"{module_id}.sock"

    def _schema_path(self, module_id: str) -> pathlib.Path:
        return self._data_dir / "settings-schemas" / f"{module_id}.json"

    def settings_schema(self, module_id: str) -> dict[str, Any] | None:
        """Returns a module's settings schema from its last start, if any.

        Args:
            module_id: The module.

        Returns:
            The JSON Schema, or None if the module has not started since
            its code was installed or updated.
        """
        try:
            return json.loads(self._schema_path(module_id).read_text())
        except (FileNotFoundError, ValueError):
            return None

    def _tools_path(self, module_id: str) -> pathlib.Path:
        return self._data_dir / "tools" / f"{module_id}.json"

    def tools(self, module_id: str) -> list[dict[str, Any]]:
        """Returns the tools a module served at its last start.

        Args:
            module_id: The module.

        Returns:
            Its tools as `GET /_bloom/tools` lists them; empty if it has
            not started since its code was installed or updated.
        """
        try:
            tools = json.loads(self._tools_path(module_id).read_text())
        except (FileNotFoundError, ValueError):
            return []
        return tools if isinstance(tools, list) else []

    async def _save_descriptions(
        self, module_id: str, client: httpx.AsyncClient
    ) -> None:
        """Keeps the settings schema and tools the module describes."""
        for endpoint, path in (
            ("/_bloom/settings-schema", self._schema_path(module_id)),
            ("/_bloom/tools", self._tools_path(module_id)),
        ):
            try:
                response = await client.get(endpoint)
                response.raise_for_status()
                described = response.json()
            except (httpx.HTTPError, ValueError) as e:
                self._log(module_id, f"[bloom] Nothing at {endpoint}: {e}")
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(described))

    def data_dir(self, module_id: str) -> pathlib.Path:
        """Returns a module's private data directory."""
        return self._data_dir / "module-data" / module_id

    def log_path(self, module_id: str) -> pathlib.Path:
        """Returns the file a module's output is appended to."""
        return self._data_dir / "logs" / f"{module_id}.log"

    def _env(self, module_id: str) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if key in _INHERITED or key.startswith("UV_")
        }
        env.setdefault("UV_CACHE_DIR", str(self._data_dir / "cache" / "uv"))
        env["UV_PROJECT_ENVIRONMENT"] = str(self._venv(module_id))
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def _open_log(self, module_id: str) -> pathlib.Path:
        path = self.log_path(module_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > _LOG_MAX_BYTES:
            path.replace(path.with_suffix(".log.1"))
        return path

    def _log(self, module_id: str, line: str) -> None:
        stamp = datetime.datetime.now(datetime.UTC).strftime("%H:%M:%S")
        with self._open_log(module_id).open("a", encoding="utf-8") as log:
            log.write(f"{stamp} {line.rstrip()}\n")

    async def _pump(self, module_id: str, stream: asyncio.StreamReader) -> None:
        """Copies a process's output to its log until the stream ends."""
        while line := await stream.readline():
            self._log(module_id, line.decode(errors="replace"))

    def logs(self, module_id: str, limit: int) -> list[str]:
        """Returns the last lines of a module's log, oldest first.

        Args:
            module_id: The module.
            limit: The most lines to return.

        Returns:
            The lines, without line endings.
        """
        path = self.log_path(module_id)
        if not path.exists():
            return []
        with path.open("rb") as log:
            log.seek(max(0, path.stat().st_size - _LOG_TAIL_BYTES))
            tail = log.read().decode(errors="replace")
        return tail.splitlines()[-limit:]

    async def sync(self, module: registry.Installed) -> None:
        """Creates or updates a module's virtualenv with `uv sync`.

        Args:
            module: The module.

        Raises:
            StartError: uv failed; its output is in the module's log.
        """
        record = self._record(module.id)
        async with record.lock:
            record.runtime, record.reason = Status.INSTALLING, None
            self._notify(record)
            self._log(module.id, "[bloom] Installing dependencies (uv sync)")
            # The code may have changed: the next start reads it again.
            self._schema_path(module.id).unlink(missing_ok=True)
            self._tools_path(module.id).unlink(missing_ok=True)
            process = await asyncio.create_subprocess_exec(
                "uv",
                "sync",
                "--project",
                str(module.path),
                cwd=module.path,
                env=self._env(module.id),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            assert process.stdout is not None
            try:
                await asyncio.wait_for(
                    self._pump(module.id, process.stdout), _SYNC_TIMEOUT
                )
                code = await process.wait()
            except TimeoutError:
                process.kill()
                code = await process.wait()
            if code:
                record.runtime = Status.FAILED
                record.reason = (
                    "Installing its dependencies failed. See its logs."
                )
                self._log(module.id, f"[bloom] uv sync exited with {code}")
            else:
                record.runtime = Status.IDLE
            self._notify(record)
            if code:
                raise StartError(record.reason)

    def install(self, module: registry.Installed) -> None:
        """Starts `sync` in the background; the status says how it went.

        Args:
            module: A module whose code was just installed.
        """
        record = self._record(module.id)
        record.runtime, record.reason = Status.INSTALLING, None
        self._notify(record)

        async def sync() -> None:
            with contextlib.suppress(StartError):
                await self.sync(module)

        self.spawn(sync())

    async def acquire(self, module: registry.Installed) -> httpx.AsyncClient:
        """Starts a module if needed and counts a request to it as active.

        Every call must be followed by `release` once the request is done.

        Args:
            module: The module, which must be enabled and valid.

        Returns:
            A client whose requests reach the module's socket.

        Raises:
            StartError: The module is not enabled, has failed, or did not
                become ready.
        """
        record = self._record(module.id)
        async with record.lock:
            if not record.enabled:
                raise StartError("The module is disabled. Enable it first.")
            if record.downloads:
                raise StartError(
                    "The module is waiting for its models to download."
                )
            if record.client is None:
                await self._start(record, module)
            assert record.client is not None
            record.active += 1
            record.last_activity = time.monotonic()
            return record.client

    def release(self, module_id: str) -> None:
        """Marks a request started by `acquire` as done."""
        record = self._record(module_id)
        record.active -= 1
        record.last_activity = time.monotonic()

    async def _start(self, record: _Record, module: registry.Installed) -> None:
        """Spawns a module process and waits until it is ready."""
        assert module.manifest is not None
        if record.runtime in (Status.INSTALLING, Status.FAILED):
            raise StartError(
                record.reason
                or "The module is not ready. Disable and enable it again."
            )
        socket = self.socket_path(module.id)
        socket.unlink(missing_ok=True)
        token = security.new_token()
        data_dir = self.data_dir(module.id)
        data_dir.mkdir(parents=True, exist_ok=True)
        env = self._env(module.id) | {
            "BLOOM_MODULE_ID": module.id,
            "BLOOM_SOCKET": str(socket),
            "BLOOM_CORE_URL": self._core_url,
            "BLOOM_MODULE_TOKEN": token,
            "BLOOM_DATA_DIR": str(data_dir),
        }
        record.module = module
        record.runtime, record.reason = Status.STARTING, None
        record.stopping = False
        self._notify(record)
        self._log(module.id, "[bloom] Starting")
        process = await asyncio.create_subprocess_exec(
            "uv",
            "run",
            "--project",
            str(module.path),
            "python",
            "-m",
            "bloom_sdk.run",
            cwd=module.path,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        assert process.stdout is not None
        pump = asyncio.create_task(self._pump(module.id, process.stdout))
        client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket)),
            base_url="http://module",
            timeout=httpx.Timeout(10.0, read=None),
        )
        record.process, record.client = process, client
        record.token_hash = security.hash_token(token)
        self._tokens[record.token_hash] = module.id
        record.started_at = record.last_activity = time.monotonic()
        try:
            await self._wait_ready(process, client)
        except StartError as e:
            await self._kill(process)
            await pump
            await self._discard(record)
            self._crashed(record, str(e))
            raise
        await self._save_descriptions(module.id, client)
        record.runtime = Status.RUNNING
        record.idle_timeout = module.manifest.bloom.idle_timeout
        self._notify(record)
        self._log(module.id, "[bloom] Ready")
        self.spawn(self._watch(record, process, pump))

    async def _wait_ready(
        self, process: asyncio.subprocess.Process, client: httpx.AsyncClient
    ) -> None:
        deadline = time.monotonic() + READY_TIMEOUT
        while time.monotonic() < deadline:
            if process.returncode is not None:
                raise StartError(
                    f"The module exited with code {process.returncode} while "
                    "starting. See its logs."
                )
            with contextlib.suppress(httpx.TransportError):
                response = await client.get("/_bloom/health")
                if response.status_code == httpx.codes.OK:
                    return
            await asyncio.sleep(0.1)
        raise StartError(
            f"The module did not become ready within {READY_TIMEOUT:.0f} "
            "seconds. See its logs."
        )

    async def _watch(
        self,
        record: _Record,
        process: asyncio.subprocess.Process,
        pump: asyncio.Task[None],
    ) -> None:
        """Waits for a running process to exit and handles a crash."""
        code = await process.wait()
        await pump
        if record.stopping or record.process is not process:
            return
        await self._discard(record)
        self._crashed(record, f"The module crashed (exit code {code}).")

    def _crashed(self, record: _Record, reason: str) -> None:
        """Counts a crash, then schedules a restart or gives up."""
        self._log(record.module_id, f"[bloom] {reason}")
        if time.monotonic() - record.started_at > _STABLE_AFTER:
            record.crashes = 0
        record.crashes += 1
        if record.crashes > MAX_RESTARTS:
            record.runtime = Status.FAILED
            record.reason = (
                f"{reason} It crashed {record.crashes} times in a row, so it "
                "was not restarted. Fix it, then disable and enable it."
            )
            self._notify(record)
            return
        record.runtime, record.reason = Status.CRASHED, reason
        self._notify(record)
        delay = 2.0 ** (record.crashes - 1)
        self.spawn(self._restart_after(record, delay))

    async def _restart_after(self, record: _Record, delay: float) -> None:
        await asyncio.sleep(delay)
        if record.runtime != Status.CRASHED or record.module is None:
            return
        try:
            await self.acquire(record.module)
        except StartError:
            return
        self.release(record.module_id)

    async def _discard(self, record: _Record) -> None:
        """Forgets a process that has exited."""
        if record.token_hash is not None:
            self._tokens.pop(record.token_hash, None)
        if record.client is not None:
            await record.client.aclose()
        record.process = record.client = record.token_hash = None
        record.active = 0

    async def _kill(self, process: asyncio.subprocess.Process) -> None:
        """Stops a process group: politely, then not."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(process.wait(), _STOP_TIMEOUT)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()

    async def stop(self, module_id: str) -> None:
        """Stops a module's process, if it runs, and marks it idle."""
        record = self._record(module_id)
        async with record.lock:
            if record.process is None:
                return
            record.stopping = True
            self._log(module_id, "[bloom] Stopping")
            await self._kill(record.process)
            await self._discard(record)
            record.runtime, record.reason = Status.IDLE, None
            self._notify(record)

    async def stop_idle(self) -> None:
        """Stops every module that has been idle for its `idle_timeout`."""
        now = time.monotonic()
        for record in list(self._records.values()):
            timeout = record.idle_timeout
            if (
                record.runtime == Status.RUNNING
                and timeout > 0
                and record.active == 0
                and now - record.last_activity > timeout
            ):
                _logger.info("Stopping idle module %s", record.module_id)
                await self.stop(record.module_id)

    async def remove(self, module_id: str, purge: bool) -> None:
        """Stops a module and deletes its virtualenv and, if asked, its data.

        Args:
            module_id: The module.
            purge: Also delete its data directory and logs.
        """
        await self.stop(module_id)
        self._records.pop(module_id, None)
        shutil.rmtree(self._venv(module_id), ignore_errors=True)
        self._schema_path(module_id).unlink(missing_ok=True)
        self._tools_path(module_id).unlink(missing_ok=True)
        if purge:
            shutil.rmtree(self.data_dir(module_id), ignore_errors=True)
            self.log_path(module_id).unlink(missing_ok=True)

    async def close(self) -> None:
        """Stops every module process."""
        for module_id in list(self._records):
            await self.stop(module_id)
        if self._socket_dir is not None:
            shutil.rmtree(self._socket_dir, ignore_errors=True)
