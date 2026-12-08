"""Shared fixtures: core and a fake model manager, served for real.

Core runs in a thread on a free port, as uvicorn runs it in production, so
module processes it starts can call it back. Tests need PostgreSQL at
`BLOOM_DATABASE_URL` (e.g. from `.env`); tables are emptied before each test.
"""

from collections.abc import Iterator
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import time

from alembic import command
from alembic import config as alembic_config
import httpx
from mcp.server import mcpserver
import pytest
import sqlalchemy
import uvicorn


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


_CORE_PORT = _free_port()
_MODELS_PORT = _free_port()
DATA_DIR = pathlib.Path(tempfile.mkdtemp(prefix="bloom-test-"))
FIXTURES = pathlib.Path(__file__).parent / "fixtures"

os.environ.update(
    {
        "BLOOM_SECRET_KEY": "test-secret",
        "BLOOM_DATA_DIR": str(DATA_DIR),
        "BLOOM_CORE_URL": f"http://127.0.0.1:{_CORE_PORT}",
        "BLOOM_MODELS_URL": f"http://127.0.0.1:{_MODELS_PORT}",
        "BLOOM_MODELS_TOKEN": "models-secret",
        "BLOOM_WEB_DIR": str(DATA_DIR / "web"),
        "BLOOM_SDK_JS_DIR": str(DATA_DIR / "sdk-js"),
    }
)
# Module virtualenvs share the developer's uv cache rather than a new one.
os.environ.setdefault(
    "UV_CACHE_DIR",
    subprocess.check_output(["uv", "cache", "dir"], text=True).strip(),
)

# Imported after the environment is set: settings are read once.
from app import db  # noqa: E402
from app import main  # noqa: E402
from app import ratelimit  # noqa: E402
from app.api.v1 import identity  # noqa: E402
from app.api.v1 import people  # noqa: E402
from tests import fake_models  # noqa: E402

# Idle modules stop within a second in tests.
main._IDLE_CHECK_SECONDS = 0.2

CORE_URL = os.environ["BLOOM_CORE_URL"]
# What core asked the fake model manager while it started.
STARTUP_CALLS: list[tuple[str, str, object]] = []
PASSWORD = "correct horse battery"


def _serve(app: object, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.01)
    return server


@pytest.fixture(scope="session", autouse=True)
def servers() -> Iterator[None]:
    """Migrates the database, then serves core and the fake model manager."""
    command.upgrade(alembic_config.Config("alembic.ini"), "head")
    with db.get_engine().begin() as connection:
        connection.execute(sqlalchemy.text("TRUNCATE modules"))
        # Core starts as on an instance that had the retired Hello enabled.
        connection.execute(
            sqlalchemy.text(
                "INSERT INTO modules (id, enabled, settings, approved_access) "
                "VALUES ('hello', true, '{}', :approved)"
            ),
            {"approved": '{"permissions": ["models"]}'},
        )
    fake_models.bound["hello.writer"] = "tiny-q4"
    models = _serve(fake_models.app, _MODELS_PORT)
    core = _serve(main.app, _CORE_PORT)
    # Retirement runs in the background once core has started.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not any(
        call[:2] == ("DELETE", "/roles/hello.writer")
        for call in fake_models.calls
    ):
        time.sleep(0.05)
    STARTUP_CALLS.extend(fake_models.calls)
    del fake_models.bound["hello.writer"]
    yield
    core.should_exit = models.should_exit = True
    time.sleep(0.5)
    shutil.rmtree(DATA_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _clean() -> None:
    """Empties the identity tables and forgets the fake's calls."""
    with db.get_engine().begin() as connection:
        connection.execute(
            sqlalchemy.text(
                "TRUNCATE users, invitations, tool_calls, connectors CASCADE"
            )
        )
        connection.execute(
            sqlalchemy.text("DELETE FROM roles WHERE NOT builtin")
        )
    fake_models.calls.clear()
    fake_models.unsatisfiable.clear()
    fake_models.downloaded.clear()
    fake_models.downloaded.add("tiny-q4")
    identity._login_limiter = ratelimit.FailureLimiter(10, 900)
    people._pair_client_limiter = ratelimit.FailureLimiter(5, 600)
    people._pair_global_limiter = ratelimit.FailureLimiter(30, 600)


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    """Yields an anonymous client of core."""
    with httpx.Client(base_url=CORE_URL, timeout=60) as anonymous:
        yield anonymous


def sign_up_admin(client: httpx.Client) -> dict:
    """Creates the first admin, which signs the client in."""
    response = client.post(
        "/api/v1/setup",
        json={"name": "Ada", "email": "ada@example.com", "password": PASSWORD},
    )
    assert response.status_code == httpx.codes.CREATED, response.text
    return response.json()


def invite(admin: httpx.Client, client: httpx.Client, email: str) -> dict:
    """Creates a member with an invitation, which signs the client in."""
    created = admin.post("/api/v1/invitations", json={})
    response = client.post(
        "/api/v1/invitations/accept",
        json={
            "token": created.json()["token"],
            "name": "Bob Müller",
            "email": email,
            "password": PASSWORD,
        },
    )
    assert response.status_code == httpx.codes.CREATED, response.text
    return response.json()


@pytest.fixture
def admin(client: httpx.Client) -> httpx.Client:
    """Returns a client signed in as the first admin."""
    sign_up_admin(client)
    return client


@pytest.fixture
def member(admin: httpx.Client) -> Iterator[httpx.Client]:
    """Yields a client signed in as a member."""
    with httpx.Client(base_url=CORE_URL, timeout=60) as client:
        invite(admin, client, "bob@example.com")
        yield client


def wait_for(
    client: httpx.Client,
    status: str,
    timeout: float = 20,
    module_id: str = "probe",
) -> None:
    """Waits until a module has a status, failing if it fails instead."""
    deadline = time.monotonic() + timeout
    while (module := client.get(f"/api/v1/modules/{module_id}").json())[
        "status"
    ] != status:
        assert time.monotonic() < deadline, f"never {status}: {module}"
        if status != "failed":
            assert module["status"] != "failed", module
        time.sleep(0.1)


def install_probe() -> None:
    """Installs and enables the probe module, as a fresh first admin."""
    with db.get_engine().begin() as connection:
        connection.execute(sqlalchemy.text("TRUNCATE users CASCADE"))
    with httpx.Client(base_url=CORE_URL, timeout=120) as admin:
        sign_up_admin(admin)
        installed = admin.post(
            "/api/v1/modules", json={"source": str(FIXTURES / "probe")}
        )
        assert installed.status_code == httpx.codes.ACCEPTED, installed.text
        module = installed.json()["module"]
        # A module with nothing to install may already be `disabled` by
        # the time the plan for its models has been drawn up.
        assert module["status"] in ("installing", "disabled")
        assert module["source"] == str(FIXTURES / "probe")
        assert installed.json()["plan"]["can_enable"] is True
        wait_for(admin, "disabled", timeout=120)
        enabled = admin.post("/api/v1/modules/probe/enable")
        assert enabled.json()["status"] == "running", enabled.text


# What the fake MCP server saw: the Authorization header of each request.
# It answers 401 to the secret `wrong`.
mcp_authorizations: list[str] = []


def _fake_mcp() -> object:
    server = mcpserver.MCPServer("fake")

    @server.tool(title="Weather")
    def weather(city: str) -> str:
        """Tells the weather in a city."""
        return f"Sunny in {city}."

    @server.tool()
    def post_note(text: str) -> str:
        """Posts a note."""
        return f"Posted {text}."

    app = server.streamable_http_app(stateless_http=True, json_response=True)

    async def record(scope: dict, receive: object, send: object) -> None:
        if scope["type"] == "http":
            authorization = dict(scope["headers"]).get(b"authorization", b"")
            mcp_authorizations.append(authorization.decode())
            if authorization == b"Bearer wrong":
                await send({"type": "http.response.start", "status": 401})
                await send({"type": "http.response.body", "body": b""})
                return
        await app(scope, receive, send)

    return record


@pytest.fixture(scope="session")
def mcp_url() -> Iterator[str]:
    """Serves a fake MCP server with a read-like and a write-like tool."""
    port = _free_port()
    server = _serve(_fake_mcp(), port)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
