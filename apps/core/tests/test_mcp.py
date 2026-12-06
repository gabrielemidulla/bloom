"""Tests of Bloom as an MCP server, with the MCP SDK's client and by hand.

An access token is an agent of its user: the same decisions, approvals and
audit as the tool gateway's.
"""

import asyncio
from collections.abc import Iterator
import concurrent.futures
import contextlib
import datetime
import threading
import time
from typing import Any
import uuid

import httpx
import httpx2
from mcp import types
from mcp.client import client as mcp_client
from mcp.client import streamable_http
import pytest

from app import schemas
from app.api import mcp_server
from tests import conftest
from tests import test_tokens

_URL = f"{conftest.CORE_URL}/mcp"


@pytest.fixture(autouse=True)
def _short_wait() -> Iterator[None]:
    """Calls awaiting approval answer after a second, not 45."""
    mcp_server.APPROVAL_WAIT_SECONDS = 1.0
    yield
    mcp_server.APPROVAL_WAIT_SECONDS = 45.0


async def _session(
    token: str, action: Any, mode: str = "auto", name: str = "sdk-test"
) -> Any:
    async with (
        httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"}, timeout=30
        ) as http,
        mcp_client.Client(
            streamable_http.streamable_http_client(_URL, http_client=http),
            client_info=types.Implementation(name=name, version="1"),
            mode=mode,
            cache=None,
        ) as client,
    ):
        return await action(client)


def _list(token: str, mode: str = "auto") -> dict[str, types.Tool]:
    async def action(client: mcp_client.Client) -> dict[str, types.Tool]:
        return {tool.name: tool for tool in (await client.list_tools()).tools}

    return asyncio.run(_session(token, action, mode))


def _call(token: str, name: str, **args: object) -> types.CallToolResult:
    async def action(client: mcp_client.Client) -> types.CallToolResult:
        return await client.call_tool(name, args)

    return asyncio.run(_session(token, action))


def _text(result: types.CallToolResult) -> str:
    return "".join(getattr(part, "text", "") for part in result.content)


def _audit(client: httpx.Client) -> list[dict]:
    return client.get("/api/v1/audit").json()["entries"]


def test_it_needs_an_access_token(member: httpx.Client) -> None:
    session_cookie = member.cookies.get("bloom_session")
    anonymous = httpx.post(_URL, json={})
    with_session = httpx.post(
        _URL, json={}, headers={"Authorization": f"Bearer {session_cookie}"}
    )

    assert anonymous.status_code == httpx.codes.UNAUTHORIZED
    assert anonymous.headers["www-authenticate"] == "Bearer"
    assert anonymous.json()["code"] == "token_required"
    assert with_session.status_code == httpx.codes.UNAUTHORIZED


def test_it_answers_only_posts(member: httpx.Client) -> None:
    token = test_tokens.create_token(member)["token"]
    headers = {"Authorization": f"Bearer {token}"}

    stream = httpx.get(_URL, headers=headers)
    end = httpx.delete(_URL, headers=headers)

    assert stream.status_code == httpx.codes.METHOD_NOT_ALLOWED
    assert end.status_code == httpx.codes.METHOD_NOT_ALLOWED
    assert stream.headers["allow"] == "POST"


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_a_read_only_token_sees_only_reading_tools(
    admin: httpx.Client, mode: str
) -> None:
    token = test_tokens.create_token(admin)["token"]

    listed = _list(token, mode)

    assert "core.list_modules" in listed
    assert listed["core.list_modules"].annotations.read_only_hint is True
    assert "core.disable_module" not in listed
    assert all(tool.annotations.read_only_hint for tool in listed.values())


def test_a_token_with_write_access_sees_writing_tools(
    admin: httpx.Client,
) -> None:
    token = test_tokens.create_token(admin, allow_write=True)["token"]

    listed = _list(token)

    assert listed["core.disable_module"].annotations.read_only_hint is False
    assert listed["core.uninstall_module"].annotations.destructive_hint


def test_a_call_runs_as_the_user_and_is_audited_as_the_token(
    member: httpx.Client,
) -> None:
    token = test_tokens.create_token(member, name="Laptop")["token"]

    result = _call(token, "core.get_system_info")
    entry = _audit(member)[0]

    assert not result.is_error
    assert result.structured_content["name"]
    assert entry["tool"] == "core.get_system_info"
    assert entry["actor"] == "token:Laptop (sdk-test)"
    assert entry["outcome"] == "ok"
    assert member.get("/api/v1/tokens").json()[0]["client_name"] == "sdk-test"


def test_a_token_never_exceeds_its_user(member: httpx.Client) -> None:
    token = test_tokens.create_token(member, allow_write=True)["token"]

    result = _call(token, "core.list_users")

    assert result.is_error
    assert "tool_not_found" in _text(result)


def test_a_read_only_token_cannot_ask_for_changes(
    admin: httpx.Client,
) -> None:
    token = test_tokens.create_token(admin)["token"]

    result = _call(token, "core.disable_module", module_id="nope")

    assert result.is_error
    assert "token_read_only" in _text(result)
    assert "write access" in _text(result)
    assert _audit(admin)[0]["outcome"] == "denied"


def test_a_change_waits_for_approval_in_bloom(admin: httpx.Client) -> None:
    token = test_tokens.create_token(admin, allow_write=True)["token"]

    result = _call(token, "core.disable_module", module_id="nope")
    call_id = result.structured_content["call_id"]
    approved = admin.post(f"/api/v1/tools/calls/{call_id}/approve")

    assert not result.is_error
    assert result.structured_content["status"] == "awaiting_approval"
    assert "under Activity" in _text(result)
    assert approved.json()["status"] == "error"
    assert "module_not_found" in approved.json()["error"]


def test_an_approval_given_while_the_client_waits_returns_the_result(
    admin: httpx.Client,
) -> None:
    mcp_server.APPROVAL_WAIT_SECONDS = 20.0
    token = test_tokens.create_token(admin, allow_write=True)["token"]
    with concurrent.futures.ThreadPoolExecutor() as pool:
        pending = pool.submit(
            _call, token, "core.disable_module", module_id="nope"
        )
        deadline = time.monotonic() + 10
        while not (
            waiting := [
                e for e in _audit(admin) if e["outcome"] == "awaiting_approval"
            ]
        ):
            assert time.monotonic() < deadline
            time.sleep(0.1)
        admin.post(f"/api/v1/tools/calls/{waiting[0]['id']}/deny")
        result = pending.result(timeout=20)

    assert result.is_error
    assert _text(result) == "You denied it."


def test_destructive_tools_always_ask(admin: httpx.Client) -> None:
    admin.put(
        "/api/v1/agent/grants",
        json=[{"permission": "modules:manage", "mode": "allow"}],
    )
    token = test_tokens.create_token(admin, allow_write=True)["token"]

    write = _call(token, "core.disable_module", module_id="nope")
    destructive = _call(token, "core.uninstall_module", module_id="nope")

    assert write.is_error
    assert "module_not_found" in _text(write)
    assert destructive.structured_content["status"] == "awaiting_approval"


def test_the_handshake_names_the_client_by_hand(member: httpx.Client) -> None:
    token = test_tokens.create_token(member)["token"]
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
    }

    def rpc(method: str, params: dict | None = None) -> dict:
        response = httpx.post(
            _URL,
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method}
            | ({"params": params} if params is not None else {}),
        )
        assert response.status_code == httpx.codes.OK, response.text
        return response.json()

    initialized = rpc(
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "hand-rolled", "version": "0"},
        },
    )
    headers["MCP-Protocol-Version"] = "2025-11-25"
    pong = rpc("ping")
    listed = rpc("tools/list")
    called = rpc(
        "tools/call", {"name": "core.get_system_info", "arguments": {}}
    )

    assert initialized["result"]["serverInfo"]["name"] == "bloom"
    assert initialized["result"]["capabilities"]["tools"] is not None
    assert pong["result"] == {}
    assert any(
        tool["name"] == "core.list_modules"
        for tool in listed["result"]["tools"]
    )
    assert called["result"]["isError"] is False
    assert member.get("/api/v1/tokens").json()[0]["client_name"] == (
        "hand-rolled"
    )


def _listen(
    client: httpx.Client, seen: list[str], stop: threading.Event
) -> None:
    # Ends with an error when the test closes the client.
    with (
        contextlib.suppress(httpx.HTTPError),
        client.stream("GET", "/api/v1/events", timeout=30) as stream,
    ):
        for line in stream.iter_lines():
            if line.startswith("event: tool."):
                seen.append(line.removeprefix("event: "))
            if stop.is_set():
                return


def test_approval_events_go_to_the_calls_user_only(
    admin: httpx.Client, member: httpx.Client
) -> None:
    token = test_tokens.create_token(admin, allow_write=True)["token"]
    seen_by_admin: list[str] = []
    seen_by_member: list[str] = []
    stop = threading.Event()
    listeners = [
        threading.Thread(
            target=_listen, args=(admin, seen_by_admin, stop), daemon=True
        ),
        threading.Thread(
            target=_listen, args=(member, seen_by_member, stop), daemon=True
        ),
    ]
    for listener in listeners:
        listener.start()
    time.sleep(0.5)

    with test_tokens.bearer(token) as client:
        call = client.post(
            "/api/v1/tools/core.disable_module/calls",
            json={"args": {"module_id": "nope"}},
        ).json()
    admin.post(f"/api/v1/tools/calls/{call['id']}/deny")
    deadline = time.monotonic() + 10
    while "tool.approval_resolved" not in seen_by_admin:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    stop.set()

    assert call["status"] == "awaiting_approval"
    assert seen_by_admin == [
        "tool.approval_requested",
        "tool.approval_resolved",
    ]
    assert seen_by_member == []


def test_a_preview_is_for_people_not_for_the_client() -> None:
    call = schemas.ToolCall(
        id=uuid.uuid4(),
        tool="images.generate_image",
        title="Make an image",
        description="Makes a picture.",
        about="Makes a picture.",
        target=None,
        risk="write",
        args={},
        status="ok",
        result={"id": "1", "preview": {"image": "data:image/webp;base64,AA=="}},
        error=None,
        run_id=None,
        actor="user",
        at=datetime.datetime.now(datetime.UTC),
        expires_at=None,
    )

    result = mcp_server._answer(call)

    assert result.structured_content == {"id": "1"}
    assert "preview" not in _text(result)
