"""Runs core and its sandbox in real containers built from its Dockerfile.

`make sandbox-test` runs these. They need Docker, internet access (modules
install from PyPI, and one reaches pypi.org through the egress proxy) and
PostgreSQL at `BLOOM_SANDBOX_DATABASE_URL`, a database they empty first.
The two containers are set up as compose.yaml sets up `core` and
`sandbox`, with Docker's default security options, core published on
127.0.0.1 only; they and their volumes are removed afterwards. The image
is built under `BLOOM_SANDBOX_IMAGE` unless `BLOOM_SANDBOX_BUILD=0`.
"""

from collections.abc import Iterator
import json
import os
import pathlib
import socket
import subprocess
import threading
import time
import urllib.parse

import httpx
import psycopg
import pytest
import uvicorn

from tests import fake_models

REPO = pathlib.Path(__file__).resolve().parents[3]
MODULES = pathlib.Path(__file__).parent / "modules"
IMAGE = os.environ.get("BLOOM_SANDBOX_IMAGE", "bloom-core:sandbox-test")
PASSWORD = "correct horse battery"
_HOST = "host.docker.internal"
# The egress proxy's port in the container, and a listener on the host on
# that port and on another: a module must reach neither directly.
EGRESS_PORT = 4131
OTHER_PORT = 4132


class Canary:
    """Listens on the host and records every connection that reaches it."""

    def __init__(self, port: int) -> None:
        self.received: list[bytes] = []
        self._server = socket.create_server(("0.0.0.0", port))  # noqa: S104
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self._server.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(2)
                try:
                    self.received.append(connection.recv(64))
                except OSError:
                    self.received.append(b"")

    def close(self) -> None:
        """Stops listening."""
        self._server.close()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _docker(*args: str, check: bool = True) -> str:
    return subprocess.run(
        ["docker", *args], check=check, capture_output=True, text=True
    ).stdout


def _reset_database(url: str) -> None:
    """Creates the database if needed and empties it."""
    plain = url.replace("postgresql+psycopg://", "postgresql://")
    name = urllib.parse.urlsplit(plain).path.lstrip("/")
    admin = plain.rsplit("/", 1)[0] + "/postgres"
    with psycopg.connect(admin, autocommit=True) as connection:
        exists = connection.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
        ).fetchone()
        if not exists:
            connection.execute(f'CREATE DATABASE "{name}"')
    with psycopg.connect(plain, autocommit=True) as connection:
        connection.execute("DROP SCHEMA public CASCADE")
        connection.execute("CREATE SCHEMA public")


@pytest.fixture(scope="session")
def models_port() -> Iterator[int]:
    """Serves the fake model manager where the container can reach it."""
    port = _free_port()
    os.environ.setdefault("BLOOM_MODELS_TOKEN", "models-secret")
    server = uvicorn.Server(
        uvicorn.Config(
            fake_models.app, host="0.0.0.0", port=port, log_level="warning"
        )
    )
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.01)
    yield port
    server.should_exit = True


@pytest.fixture(scope="session")
def canaries() -> Iterator[list[Canary]]:
    """Listeners outside Bloom, on the egress proxy's port and another."""
    listeners = [Canary(EGRESS_PORT), Canary(OTHER_PORT)]
    yield listeners
    for listener in listeners:
        listener.close()


def _gateway_address() -> str:
    """The host's address on Docker's default bridge, as containers see it."""
    return _docker(
        "network",
        "inspect",
        "bridge",
        "--format",
        "{{(index .IPAM.Config 0).Gateway}}",
    ).strip()


_NAME = f"bloom-sandbox-test-{os.getpid()}"
# What compose.yaml gives core and the sandbox service: the data volume and
# the sockets' volume, in memory; here also the test modules, for both.
_VOLUMES = {
    f"{_NAME}-data": ("/data", []),
    f"{_NAME}-run": (
        "/run/bloom",
        ["--opt", "type=tmpfs", "--opt", "device=tmpfs"]
        + ["--opt", "o=mode=0711"],
    ),
    f"{_NAME}-modules": ("/opt/modules", []),
}
_MOUNTS = [
    argument
    for volume, (path, _) in _VOLUMES.items()
    for argument in ("--volume", f"{volume}:{path}")
]


@pytest.fixture(scope="session")
def core(models_port: int, canaries: list[Canary]) -> Iterator[str]:
    """Starts core and the sandbox service; yields core's base URL."""
    del canaries
    database = os.environ["BLOOM_SANDBOX_DATABASE_URL"]
    _reset_database(database)
    if os.environ.get("BLOOM_SANDBOX_BUILD", "1") != "0":
        subprocess.run(
            ["docker", "build", "-q", "-f", "apps/core/Dockerfile", "-t"]
            + [IMAGE, "."],
            cwd=REPO,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    parts = urllib.parse.urlsplit(database)
    inside = parts._replace(
        netloc=f"{parts.username}:{parts.password}@{_HOST}:{parts.port}"
    ).geturl()
    port = int(os.environ.get("BLOOM_SANDBOX_PORT") or _free_port())
    for volume, (_, options) in _VOLUMES.items():
        _docker("volume", "create", *options, volume)
    try:
        _docker(
            "run",
            "--detach",
            "--name",
            f"{_NAME}-sandbox",
            "--user",
            "root",
            "--network",
            "none",
            *_MOUNTS,
            "--env",
            f"BLOOM_EGRESS_PORT={EGRESS_PORT}",
            IMAGE,
            "python",
            "-m",
            "app.launcher",
        )
        _docker(
            "run",
            "--detach",
            "--name",
            _NAME,
            f"--add-host={_HOST}:host-gateway",
            "--publish",
            f"127.0.0.1:{port}:4100",
            *_MOUNTS,
            "--env",
            f"BLOOM_DATABASE_URL={inside}",
            "--env",
            "BLOOM_SECRET_KEY=sandbox-test",
            "--env",
            f"BLOOM_MODELS_URL=http://{_HOST}:{models_port}",
            "--env",
            "BLOOM_MODELS_TOKEN=models-secret",
            # As behind a reverse proxy: forwarded headers are believed.
            "--env",
            "FORWARDED_ALLOW_IPS=*",
            IMAGE,
        )
        url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{url}/healthz").status_code == httpx.codes.OK:
                    break
            except httpx.TransportError:
                pass
            time.sleep(0.5)
        else:
            raise RuntimeError(_docker("logs", _NAME, check=False))
        _install_test_modules(models_port, parts.port or 5432)
        yield url
    finally:
        logs = []
        for name in (_NAME, f"{_NAME}-sandbox"):
            output = subprocess.run(
                ["docker", "logs", name],
                check=False,
                capture_output=True,
                text=True,
            )
            logs.append(f"== {name}\n{output.stdout}{output.stderr}")
            _docker("rm", "--force", name, check=False)
        saved = os.environ.get("BLOOM_SANDBOX_LOG", "/dev/null")
        pathlib.Path(saved).write_text("\n".join(logs))
        _docker("volume", "rm", "--force", *_VOLUMES, check=False)


def _install_test_modules(models_port: int, postgres_port: int) -> None:
    """Copies the test modules in, root's like any installed code, locked.

    They are installed from a local path, which the sandbox keeps read-only,
    so their lockfiles are made here, outside it, in core's container,
    which has a network. Targets are addresses: the sandbox resolves no
    names.
    """
    host = _gateway_address()
    targets = {
        "postgres": [host, postgres_port],
        "models": [host, models_port],
        "outside_proxy_port": [host, EGRESS_PORT],
        "outside": [host, OTHER_PORT],
    }
    _docker("cp", f"{MODULES}/.", f"{_NAME}:/opt/modules")
    _docker(
        "exec",
        "--user",
        "root",
        _NAME,
        "sh",
        "-c",
        f"echo '{json.dumps(targets)}' > /opt/modules/hostile/targets.json "
        "&& chown -R root:root /opt/modules "
        "&& chmod -R a+rX,go-w /opt/modules "
        "&& for m in victim hostile; do "
        "UV_CACHE_DIR=/tmp/uv uv lock --quiet --project /opt/modules/$m "
        "|| exit 1; done && rm -rf /tmp/uv",
    )


@pytest.fixture(scope="session")
def admin(core: str) -> Iterator[httpx.Client]:
    """A client of the container's core, signed in as its first admin."""
    with httpx.Client(base_url=core, timeout=600) as client:
        response = client.post(
            "/api/v1/setup",
            json={
                "name": "Ada",
                "email": "ada@example.com",
                "password": PASSWORD,
            },
        )
        assert response.status_code == httpx.codes.CREATED, response.text
        yield client


@pytest.fixture(scope="session")
def info(admin: httpx.Client) -> dict:
    """What the container's core says it enforces."""
    return admin.get("/api/v1/system/info").json()["sandbox"]


def install(admin: httpx.Client, module_id: str) -> dict:
    """Installs a test module from its path and enables it."""
    response = admin.post(
        "/api/v1/modules", json={"source": f"/opt/modules/{module_id}"}
    )
    assert response.status_code == httpx.codes.ACCEPTED, response.text
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        module = admin.get(f"/api/v1/modules/{module_id}").json()
        if module["status"] != "installing":
            break
        time.sleep(1)
    assert module["status"] == "disabled", logs(admin, module_id)
    response = admin.post(f"/api/v1/modules/{module_id}/enable")
    assert response.status_code == httpx.codes.OK, logs(admin, module_id)
    return response.json()


def logs(admin: httpx.Client, module_id: str) -> str:
    """A module's log, to explain a failure."""
    lines = admin.get(f"/api/v1/modules/{module_id}/logs").json()["lines"]
    return "\n".join(lines)
