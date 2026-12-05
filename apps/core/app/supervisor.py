"""Runs module processes.

A module process starts on its first request, is ready once it answers
`GET /_bloom/health` on its Unix socket, stops after `idle_timeout` seconds
without requests, and is restarted with backoff if it crashes. Its own
calls to core count too, while they last: a module working on its own,
e.g. a reply nobody watches, stays up, but at most `UNATTENDED` past the
last request of a person, so a stuck one cannot stay up forever. A module with
`idle_timeout = 0` is always on: it also starts as soon as it may run, when
core starts or its models finish downloading. Its output is appended to
`<data dir>/logs/<id>.log`. Each start also reads the module's settings
schema and its tools and keeps them in `<data dir>/settings-schemas/` and
`<data dir>/tools/`, so the settings form opens and the tools are listed
without starting the module.

Every process runs through `sandbox.Sandbox.launch`: `uv sync` at install
and the module itself, each under its policy. A module starts only while
it asks for no more access than an admin approved.

The supervisor keeps its state in memory, so core runs as one process.
"""

import asyncio
from collections.abc import Callable, Coroutine, Iterator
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

from app import launcher
from app import manager_schemas
from app import registry
from app import sandbox
from app import schemas
from app import security

_logger = logging.getLogger(__name__)

Status = schemas.ModuleStatus

READY_TIMEOUT = 120.0
_STOP_TIMEOUT = 10.0
# How long a module's own calls to core keep it up after people's last
# request: longer than an agent's run of a few steps, each waiting up to ten
# minutes for an approval.
UNATTENDED = datetime.timedelta(hours=1)
_SYNC_TIMEOUT = 900.0
MAX_RESTARTS = 3
# A process that ran this long before crashing starts a fresh backoff.
_STABLE_AFTER = 60.0
_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_TAIL_BYTES = 256 * 1024
# Environment variables a module inherits from core; everything else,
# including core's secrets, stays out. A sandboxed module gets its own HOME,
# TMPDIR and proxy instead.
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
_CONFINED_INHERITED = frozenset(
    {"LANG", "LC_ALL", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR"}
)
# uv settings a sandboxed install takes from core's environment: where
# packages come from, not where they go.
_UV_KEPT = (
    "UV_INDEX",
    "UV_DEFAULT_INDEX",
    "UV_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
)
_PATH = "/usr/local/bin:/usr/bin:/bin"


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
    uid: int | None = None
    approved: dict[str, Any] | None = None
    lock: asyncio.Lock = dataclasses.field(default_factory=asyncio.Lock)
    process: sandbox.Process | None = None
    client: httpx.AsyncClient | None = None
    token_hash: str | None = None
    started_at: float = 0.0
    last_activity: float = 0.0
    # The last request of a person, which only `acquire` counts.
    last_request: float = 0.0
    idle_timeout: int = 0
    active: int = 0
    # The module's own calls to core, in flight.
    calls: int = 0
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
    """Starts, watches and stops module processes.

    Attributes:
        sandbox: What module processes run in.
    """

    def __init__(
        self,
        data_dir: pathlib.Path,
        core_url: str,
        on_change: Callable[
            [str, Status, str | None, schemas.ModuleDownload | None], None
        ],
        module_sandbox: sandbox.Sandbox,
        readable: tuple[pathlib.Path, ...] = (),
    ) -> None:
        """Creates a supervisor; it starts nothing until asked.

        Args:
            data_dir: Core's data directory.
            core_url: Base URL at which module processes reach core.
            on_change: Called with a module's id, status, reason and download
                progress whenever one of them changes.
            module_sandbox: What module processes run in.
            readable: Paths every module may read, such as the Python SDK
                that first-party modules install from source.
        """
        self._data_dir = data_dir
        self._core_url = core_url
        self._on_change = on_change
        self.sandbox = module_sandbox
        self._readable = readable
        self._records: dict[str, _Record] = {}
        self._tokens: dict[str, str] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._socket_dir: pathlib.Path | None = None
        if module_sandbox.confined:
            # Module users must pass through these to reach their own
            # entries, but may not list them.
            for area in launcher.DATA_AREAS:
                (data_dir / area).mkdir(exist_ok=True)
                (data_dir / area).chmod(0o711)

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

    def set_account(
        self, module_id: str, uid: int, approved: dict[str, Any] | None
    ) -> None:
        """Records a module's own user and the access an admin approved.

        Args:
            module_id: The module.
            uid: Its user (and group) in the sandbox.
            approved: `sandbox.access()` as last approved; None if never.
        """
        record = self._record(module_id)
        record.uid, record.approved = uid, approved

    def access_changes(self, module: registry.Installed) -> list[str]:
        """Says what a module asks for beyond what an admin approved.

        Args:
            module: The module.

        Returns:
            One sentence per change; empty if none, or if it was never
            approved (it is then not enabled).
        """
        approved = self._record(module.id).approved
        if module.manifest is None or approved is None:
            return []
        return sandbox.widening(approved, sandbox.access(module.manifest))

    def module_for_token(self, token: str, peer_uid: int | None) -> str | None:
        """Returns the module a module token belongs to, if it is valid.

        Args:
            token: The token.
            peer_uid: The user of the process that sent it, on core's Unix
                socket. Sandboxed, it must be the module's own user, so a
                token that leaked is of no use to another module.

        Returns:
            The module's id, or None.
        """
        module_id = self._tokens.get(security.hash_token(token))
        if module_id is None or (
            self.sandbox.confined and peer_uid != self._record(module_id).uid
        ):
            return None
        return module_id

    def _venv(self, module_id: str) -> pathlib.Path:
        return self._data_dir / "venvs" / module_id

    def _pythons(self, module_id: str) -> pathlib.Path:
        return self._data_dir / "pythons" / module_id

    def _cache(self, module_id: str) -> pathlib.Path:
        return self._data_dir / "uv-cache" / module_id

    def _owns_code(self, module: registry.Installed) -> bool:
        """Whether Bloom keeps the module's code: fetched, not linked."""
        return module.path.is_relative_to(self._data_dir / "modules")

    def socket_dir(self, module_id: str) -> pathlib.Path:
        """Returns the directory of a module's socket, and core's for it."""
        if self.sandbox.confined:
            return pathlib.Path(launcher.MODULE_RUN_DIR) / module_id
        if self._socket_dir is None:
            # Socket paths are limited to about 100 bytes, so they live in a
            # short private directory rather than the data directory.
            self._socket_dir = pathlib.Path(tempfile.mkdtemp(prefix="bloom-"))
        return self._socket_dir

    def socket_path(self, module_id: str) -> pathlib.Path:
        """Returns the Unix socket a module process serves on."""
        if self.sandbox.confined:
            return self.socket_dir(module_id) / "module.sock"
        return self.socket_dir(module_id) / f"{module_id}.sock"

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

    def _env(self, module_id: str, home: pathlib.Path) -> dict[str, str]:
        """Returns the environment of a module's processes.

        Args:
            module_id: The module.
            home: Its HOME and, below it, TMPDIR when sandboxed.
        """
        if not self.sandbox.confined:
            env = {
                key: value
                for key, value in os.environ.items()
                if key in _INHERITED or key.startswith("UV_")
            }
            env.setdefault("UV_CACHE_DIR", str(self._data_dir / "cache" / "uv"))
        else:
            env = {
                key: value
                for key, value in os.environ.items()
                if key in _CONFINED_INHERITED or key in _UV_KEPT
            }
            env |= {
                "PATH": _PATH,
                "HOME": str(home),
                "TMPDIR": str(home / ".tmp"),
                "UV_CACHE_DIR": str(self._cache(module_id)),
                "UV_PYTHON_INSTALL_DIR": str(self._pythons(module_id)),
                "UV_COMPILE_BYTECODE": "1",
                "UV_LINK_MODE": "copy",
            }
        env["UV_PROJECT_ENVIRONMENT"] = str(self._venv(module_id))
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def _uid(self, record: _Record) -> int:
        if record.uid is None:
            # Core gives every module a user before installing or starting
            # it; without one, it must not run as anyone else.
            raise StartError(
                "The module has no user of its own yet. Enable it again."
            )
        return record.uid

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

        Sandboxed, it runs as the module's own user, with its own uv cache,
        and reaches only package indexes and the module's git host. Then
        the module's code is compiled to bytecode, and its code and
        virtualenv become root's, read-only to it.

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
            try:
                code = await self._install(record, module)
            except (StartError, sandbox.SandboxError) as e:
                self._log(module.id, f"[bloom] {e}")
                code = -1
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

    async def _install(
        self, record: _Record, module: registry.Installed
    ) -> int:
        """Runs uv sync and, sandboxed, seals the result; returns its status."""
        cache = self._cache(module.id)
        owned = self._owns_code(module)
        dirs = [
            sandbox.Directory(self._venv(module.id), 0o755),
            sandbox.Directory(self._pythons(module.id), 0o755),
            sandbox.Directory(cache, 0o700),
            sandbox.Directory(cache / ".tmp", 0o700, fresh=True),
        ]
        if owned and self.sandbox.confined:
            dirs.append(sandbox.Directory(module.path, 0o755))
        policy = sandbox.Policy(
            uid=self._uid(record) if self.sandbox.confined else 0,
            read=(module.path, *self._readable),
            write=tuple(directory.path for directory in dirs)
            + ((module.path,) if owned else ()),
            hosts=sandbox.install_hosts(module.source),
            limits={"pids": sandbox.INSTALL_PIDS},
            dirs=tuple(dirs),
        )
        env = self._env(module.id, cache)
        uv = shutil.which("uv") or "uv"
        code = await self._run(
            module.id,
            [uv, "sync", "--no-dev", "--project", str(module.path)],
            env,
            module.path,
            policy,
        )
        if code or not self.sandbox.confined:
            return code
        if owned:
            # The code becomes read-only: compile it now, so Python never
            # needs to write bytecode next to it.
            python = str(self._venv(module.id) / "bin" / "python")
            code = await self._run(
                module.id,
                [python, "-m", "compileall", "-q", str(module.path)],
                env,
                module.path,
                policy,
            )
            if code:
                return code
            await self.sandbox.seal(module.path)
        await self.sandbox.seal(self._venv(module.id))
        await self.sandbox.seal(self._pythons(module.id))
        return 0

    async def _run(
        self,
        module_id: str,
        argv: list[str],
        env: dict[str, str],
        cwd: pathlib.Path,
        policy: sandbox.Policy,
    ) -> int:
        """Runs an install step, logging its output; returns its status."""
        process = await self.sandbox.launch(
            argv, env, cwd, policy, lambda line: self._log(module_id, line)
        )
        try:
            await asyncio.wait_for(
                self._pump(module_id, process.stdout), _SYNC_TIMEOUT
            )
            return await process.wait()
        except TimeoutError:
            await process.signal(signal.SIGKILL)
            return await process.wait()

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

    async def acquire(
        self, module: registry.Installed, *, attended: bool = True
    ) -> httpx.AsyncClient:
        """Starts a module if needed and counts a request to it as active.

        Every call must be followed by `release` once the request is done.

        Args:
            module: The module, which must be enabled and valid.
            attended: A person makes the request, rather than an agent's
                tool call: it puts off `UNATTENDED`.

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
            if self.access_changes(module):
                reason = (
                    "It asks for more access than an admin approved. "
                    "Enable it again to allow it."
                )
                if record.process is not None:
                    record.stopping = True
                    await self._kill(record.process)
                    await self._discard(record)
                    record.runtime, record.reason = Status.IDLE, None
                self.set_enabled(module.id, False, reason)
                raise StartError(reason)
            if record.client is None:
                await self._start(record, module)
            assert record.client is not None
            record.active += 1
            record.last_activity = time.monotonic()
            if attended:
                record.last_request = record.last_activity
            return record.client

    def release(self, module_id: str, *, attended: bool = True) -> None:
        """Marks a request started by `acquire` as done, as it says."""
        record = self._record(module_id)
        record.active -= 1
        record.last_activity = time.monotonic()
        if attended:
            record.last_request = record.last_activity

    @contextlib.contextmanager
    def calling(self, module_id: str) -> Iterator[None]:
        """Counts a module's call to core as its activity, while it lasts.

        A module waiting on core, e.g. for a model's answer or a person's
        approval, is not idle.
        """
        record = self._record(module_id)
        record.calls += 1
        record.last_activity = time.monotonic()
        try:
            yield
        finally:
            record.calls -= 1
            record.last_activity = time.monotonic()

    def _policy(
        self,
        record: _Record,
        module: registry.Installed,
        data_dir: pathlib.Path,
        socket: pathlib.Path,
    ) -> sandbox.Policy:
        """Returns the policy of a module's process, from its manifest."""
        assert module.manifest is not None
        box = module.manifest.bloom.sandbox
        return sandbox.Policy(
            uid=self._uid(record) if self.sandbox.confined else 0,
            read=(
                module.path,
                self._venv(module.id),
                self._pythons(module.id),
                *self._readable,
            ),
            write=(data_dir, socket.parent),
            hosts=tuple(box.network),
            limits={
                "memory_mb": box.memory_mb,
                "pids": box.pids,
                "disk_mb": box.disk_mb,
            },
            quota=data_dir,
            dirs=(
                sandbox.Directory(data_dir, 0o700),
                sandbox.Directory(data_dir / ".tmp", 0o700, fresh=True),
                sandbox.Directory(
                    socket.parent, 0o2750, core_group=True, fresh=True
                ),
            ),
            core_link=socket.parent / "core.sock",
        )

    def _module_env(
        self,
        module_id: str,
        token: str,
        data_dir: pathlib.Path,
        socket: pathlib.Path,
    ) -> dict[str, str]:
        """Returns a module process's environment: the process contract."""
        env = self._env(module_id, data_dir) | {
            "BLOOM_MODULE_ID": module_id,
            "BLOOM_SOCKET": str(socket),
            "BLOOM_CORE_URL": self._core_url,
            "BLOOM_MODULE_TOKEN": token,
            "BLOOM_DATA_DIR": str(data_dir),
            # Its own code is compiled at install and read-only after.
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if self.sandbox.confined:
            env["BLOOM_CORE_SOCKET"] = str(socket.parent / "core.sock")
            env["BLOOM_CORE_URL"] = "http://core"
            env["BLOOM_SANDBOX"] = self.sandbox.info.tier
        else:
            data_dir.mkdir(parents=True, exist_ok=True)
            socket.unlink(missing_ok=True)
        return env

    async def _ready_to_start(self, module: registry.Installed) -> pathlib.Path:
        """Checks a module may start here; returns its Python.

        Raises:
            StartError: It may not, or its dependencies are missing.
        """
        assert module.manifest is not None
        refused = sandbox.refusal(module.manifest, self.sandbox.info)
        if refused:
            raise StartError(refused)
        python = self._venv(module.id) / "bin" / "python"
        if not python.exists():
            raise StartError(
                "Its dependencies are not installed. Enable it again."
            )
        for tree in (self._venv(module.id), self._pythons(module.id)) + (
            (module.path,) if self._owns_code(module) else ()
        ):
            # Installed before modules were sandboxed: seal it now.
            if not self.sandbox.sealed(tree):
                await self.sandbox.seal(tree)
        return python

    async def _start(self, record: _Record, module: registry.Installed) -> None:
        """Spawns a module process and waits until it is ready."""
        assert module.manifest is not None
        if record.runtime in (Status.INSTALLING, Status.FAILED):
            raise StartError(
                record.reason
                or "The module is not ready. Disable and enable it again."
            )
        python = await self._ready_to_start(module)
        socket = self.socket_path(module.id)
        token = security.new_token()
        data_dir = self.data_dir(module.id)
        env = self._module_env(module.id, token, data_dir, socket)
        policy = self._policy(record, module, data_dir, socket)
        record.module = module
        record.runtime, record.reason = Status.STARTING, None
        record.stopping = False
        self._notify(record)
        self._log(module.id, "[bloom] Starting")
        try:
            process = await self.sandbox.launch(
                [str(python), "-m", "bloom_sdk.run"],
                env,
                module.path,
                policy,
                lambda line: self._log(module.id, line),
            )
        except sandbox.SandboxError as e:
            record.runtime, record.reason = Status.FAILED, str(e)
            self._notify(record)
            raise StartError(f"The module could not be started: {e}") from e
        pump = asyncio.create_task(self._pump(module.id, process.stdout))
        client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket)),
            base_url="http://module",
            timeout=httpx.Timeout(10.0, read=None),
        )
        record.process, record.client = process, client
        record.token_hash = security.hash_token(token)
        self._tokens[record.token_hash] = module.id
        record.started_at = record.last_activity = record.last_request = (
            time.monotonic()
        )
        try:
            await self._wait_ready(process, client)
        except StartError as e:
            await self._kill(process)
            await pump
            await self._discard(record)
            if process.returncode == launcher.EXIT_OVER_QUOTA:
                record.runtime, record.reason = (
                    Status.FAILED,
                    (
                        "Its data takes more than the "
                        f"{module.manifest.bloom.sandbox.disk_mb} MB it may "
                        "use, so it was not started. See its logs."
                    ),
                )
                self._notify(record)
                raise StartError(record.reason) from e
            self._crashed(record, str(e))
            raise
        await self._save_descriptions(module.id, client)
        record.runtime = Status.RUNNING
        record.idle_timeout = module.manifest.bloom.idle_timeout
        self._notify(record)
        self._log(module.id, "[bloom] Ready")
        self.spawn(self._watch(record, process, pump))

    async def _wait_ready(
        self, process: sandbox.Process, client: httpx.AsyncClient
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
        process: sandbox.Process,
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

    async def _kill(self, process: sandbox.Process) -> None:
        """Stops a process and its session: politely, then not."""
        await process.signal(signal.SIGTERM)
        try:
            await asyncio.wait_for(process.wait(), _STOP_TIMEOUT)
        except TimeoutError:
            await process.signal(signal.SIGKILL)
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
        """Stops every module that has been idle for its `idle_timeout`.

        Its own calls to core keep a module up, but no longer than
        `UNATTENDED` after the last request of a person.
        """
        now = time.monotonic()
        for record in list(self._records.values()):
            timeout = record.idle_timeout
            if (
                record.runtime != Status.RUNNING
                or timeout <= 0
                or record.active > 0
            ):
                continue
            unattended = (
                now - record.last_request > timeout + UNATTENDED.total_seconds()
            )
            if unattended:
                self._log(
                    record.module_id,
                    "[bloom] Stopping: it kept working with nobody using it "
                    f"for {UNATTENDED} past its idle timeout",
                )
            elif record.calls > 0 or now - record.last_activity <= timeout:
                continue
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
        for tree in (
            self._venv(module_id),
            self._pythons(module_id),
            self._cache(module_id),
        ) + ((self.data_dir(module_id),) if purge else ()):
            await self.sandbox.remove(tree)
        self._schema_path(module_id).unlink(missing_ok=True)
        self._tools_path(module_id).unlink(missing_ok=True)
        if purge:
            self.log_path(module_id).unlink(missing_ok=True)

    async def close(self) -> None:
        """Stops every module process."""
        for module_id in list(self._records):
            await self.stop(module_id)
        if self._socket_dir is not None and not self.sandbox.confined:
            shutil.rmtree(self._socket_dir, ignore_errors=True)
