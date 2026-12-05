"""Tests of the tool gateway: who may call which tool, approvals, audit.

A user calls tools with their own session. The `probe` fixture module calls
them as an agent would, for the user whose request it serves, through its
`/tools` routes.
"""

from collections.abc import Iterator
import datetime
import uuid

import httpx
import pytest
import sqlalchemy
from sqlalchemy import orm

from app import db
from app import delegations
from app import models
from app import tools
from tests import conftest

_PROBE = "/api/modules/probe"


@pytest.fixture(scope="module", autouse=True)
def probe() -> Iterator[None]:
    """Installs and enables the probe module for the tests of this file."""
    conftest.install_probe()
    yield
    with db.get_engine().begin() as connection:
        connection.execute(sqlalchemy.text("TRUNCATE users CASCADE"))
    with httpx.Client(base_url=conftest.CORE_URL, timeout=60) as admin:
        conftest.sign_up_admin(admin)
        admin.delete("/api/v1/modules/probe", params={"purge": True})


def _agent(
    client: httpx.Client, name: str, run_id: str | None = None, **args: object
) -> dict:
    """Has the probe call a tool for the client's user."""
    response = client.post(
        f"{_PROBE}/tools/{name}", json={"args": args, "run_id": run_id}
    )
    assert response.status_code == httpx.codes.OK, response.text
    return response.json()


def _grant(client: httpx.Client, **modes: str) -> None:
    response = client.put(
        "/api/v1/agent/grants",
        json=[
            {"permission": permission.replace("_", ":"), "mode": mode}
            for permission, mode in modes.items()
        ],
    )
    assert response.status_code == httpx.codes.OK, response.text


def _audit(client: httpx.Client, **filters: object) -> list[dict]:
    response = client.get("/api/v1/audit", params=filters)
    assert response.status_code == httpx.codes.OK, response.text
    return response.json()["entries"]


def _tool(name: str, permission: str, risk: str) -> tools.Tool:
    return tools.Tool(
        name=name,
        title=name,
        description="",
        input_schema={"type": "object"},
        permission=permission,
        risk=risk,
        source="core",
        target="t",
    )


# Each case: the role's permissions, the tool's permission and risk, whether
# an agent calls, the user's grant, whether the run is tainted, and the
# decision.
_CASES = [
    # The user's role bounds everything, agent or not.
    ({"modules:read"}, "users:manage", "read", False, None, False, "deny"),
    ({"users:manage"}, "users:manage", "read", True, "allow", False, "deny"),
    # A user acting themself is never asked.
    ({"x"}, "x", "destructive", False, None, False, "allow"),
    # Defaults: reads run, writes ask.
    ({"agent:use", "x"}, "x", "read", True, None, False, "allow"),
    ({"agent:use", "x"}, "x", "write", True, None, False, "ask"),
    ({"agent:use", "x"}, "x", "write", True, "allow", False, "allow"),
    ({"agent:use", "x"}, "x", "read", True, "deny", False, "deny"),
    ({"agent:use", "x"}, "x", "read", True, "ask", False, "ask"),
    # Destructive tools always ask an agent's user.
    ({"agent:use", "x"}, "x", "destructive", True, "allow", False, "ask"),
    # After a connector's result, writes ask; reads still run.
    ({"agent:use", "x"}, "x", "write", True, "allow", True, "ask"),
    ({"agent:use", "x"}, "x", "read", True, None, True, "allow"),
]


@pytest.mark.parametrize("case", _CASES)
def test_authority_is_role_and_grant_and_risk(case: tuple) -> None:
    granted, permission, risk, agent, grant, tainted, decision = case

    found, _ = tools.decide(
        frozenset(granted), _tool("t", permission, risk), agent, grant, tainted
    )

    assert found == decision


@pytest.mark.parametrize(
    ("risk", "decision"),
    [("read", "allow"), ("write", "deny"), ("destructive", "deny")],
)
def test_a_read_only_token_only_reads(risk: str, decision: str) -> None:
    granted = frozenset({"agent:use", "x"})

    found, code = tools.decide(
        granted, _tool("t", "x", risk), True, "allow", False, read_only=True
    )

    assert found == decision
    assert code == (None if decision == "allow" else "token_read_only")


def test_tools_are_listed_by_what_the_user_may_do(
    admin: httpx.Client, member: httpx.Client
) -> None:
    theirs = {t["name"]: t for t in member.get("/api/v1/tools").json()}
    mine = {t["name"] for t in admin.get("/api/v1/tools").json()}
    found = member.get("/api/v1/tools", params={"q": "whisper", "limit": 1})

    assert "core.list_modules" in theirs
    assert "core.list_users" not in theirs
    assert "core.list_users" in mine
    assert theirs["probe.whisper"]["source"] == "module"
    assert theirs["probe.whisper"]["permission"] == "modules:use"
    assert theirs["probe.remember"]["risk"] == "write"
    assert [t["name"] for t in found.json()] == ["probe.whisper"]
    assert not [n for n in mine if "login" in n or "grant" in n]


def test_a_user_calls_tools_as_themself(member: httpx.Client) -> None:
    listed = member.post("/api/v1/tools/core.list_modules/calls", json={})
    whisper = member.post(
        "/api/v1/tools/probe.whisper/calls", json={"args": {"text": "hi"}}
    )
    remember = member.post(
        "/api/v1/tools/probe.remember/calls", json={"args": {"text": "x"}}
    )
    me = member.get("/api/v1/auth/me").json()

    assert listed.json()["status"] == "ok"
    assert "probe" in {m["id"] for m in listed.json()["result"]}
    assert whisper.json()["result"] == {"text": "hi", "user": me["id"]}
    assert remember.json()["status"] == "ok"


def test_refused_unknown_and_invalid_calls_are_audited(
    member: httpx.Client,
) -> None:
    refused = member.post("/api/v1/tools/core.list_users/calls", json={})
    unknown = member.post("/api/v1/tools/core.nope/calls", json={})
    invalid = member.post(
        "/api/v1/tools/probe.whisper/calls", json={"args": {"text": 1}}
    )

    audit = {entry["tool"]: entry for entry in _audit(member)}
    assert refused.status_code == unknown.status_code == httpx.codes.NOT_FOUND
    assert refused.json()["code"] == "tool_not_found"
    assert invalid.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert invalid.json()["code"] == "invalid_arguments"
    assert audit["core.list_users"]["outcome"] == "denied"
    assert audit["core.nope"]["outcome"] == "denied"
    assert audit["probe.whisper"]["outcome"] == "invalid"


def test_an_agent_reads_without_asking(member: httpx.Client) -> None:
    found = member.get(f"{_PROBE}/tools", params={"q": "modules"}).json()
    call = _agent(member, "core.list_modules")

    assert "core.list_modules" in [t["name"] for t in found]
    assert call["status"] == "ok"
    entry = _audit(member, tool="core.list_modules")[0]
    assert entry["actor"] == "probe"
    assert entry["decision"] == "allow"


def test_an_agent_never_exceeds_its_user(member: httpx.Client) -> None:
    _grant(member, users_manage="allow")

    refused = _agent(member, "core.list_users")

    assert refused == {"code": "tool_not_found", "status": 404}


def test_a_write_waits_for_the_users_approval(member: httpx.Client) -> None:
    call = _agent(member, "probe.remember", text="milk")

    waiting = member.get(f"/api/v1/tools/calls/{call['id']}").json()
    approved = member.post(f"/api/v1/tools/calls/{call['id']}/approve")
    again = member.post(f"/api/v1/tools/calls/{call['id']}/approve")

    assert call["status"] == "awaiting_approval"
    assert call["expires_at"]
    assert call["args"] == {"text": "milk"}
    assert waiting["status"] == "awaiting_approval"
    assert approved.json()["status"] == "ok"
    assert approved.json()["result"] == {"saved": "milk"}
    assert again.json()["code"] == "not_awaiting_approval"


def test_only_the_user_approves_their_calls(
    admin: httpx.Client, member: httpx.Client
) -> None:
    call = _agent(member, "probe.remember", text="milk")
    delegation = member.post(f"{_PROBE}/delegation").json()["delegation"]

    by_admin = admin.post(f"/api/v1/tools/calls/{call['id']}/approve")
    by_token = httpx.post(
        f"{conftest.CORE_URL}/api/v1/tools/calls/{call['id']}/approve",
        headers={"X-Bloom-Delegation": delegation},
    )
    denied = member.post(f"/api/v1/tools/calls/{call['id']}/deny")

    assert by_admin.json()["code"] == "tool_call_not_found"
    assert by_token.status_code == httpx.codes.UNAUTHORIZED
    assert denied.json()["status"] == "denied"
    assert denied.json()["error"] == "You denied it."


def test_an_unanswered_call_expires(member: httpx.Client) -> None:
    call = _agent(member, "probe.remember", text="milk")
    with db.get_engine().begin() as connection:
        connection.execute(
            sqlalchemy.update(models.ToolCall)
            .where(models.ToolCall.id == uuid.UUID(call["id"]))
            .values(
                expires_at=datetime.datetime.now(datetime.UTC)
                - datetime.timedelta(seconds=1)
            )
        )

    approved = member.post(f"/api/v1/tools/calls/{call['id']}/approve")
    seen = member.get(f"/api/v1/tools/calls/{call['id']}").json()

    assert approved.json()["code"] == "approval_expired"
    assert seen["status"] == "expired"


def test_grants_change_what_the_agent_may_do(member: httpx.Client) -> None:
    defaults = member.get("/api/v1/agent/grants").json()
    _grant(member, modules_use="allow")
    allowed = _agent(member, "probe.remember", text="milk")
    _grant(member, modules_use="deny")
    denied = _agent(member, "probe.whisper", text="hi")
    _grant(member)

    assert defaults == {
        "grants": [],
        "defaults": {"read": "allow", "write": "ask", "destructive": "ask"},
    }
    assert allowed["status"] == "ok"
    assert denied == {"code": "agent_denied", "status": 403}
    assert member.get("/api/v1/agent/grants").json()["grants"] == []


def test_destructive_tools_always_ask(admin: httpx.Client) -> None:
    _grant(admin, modules_manage="allow")

    call = _agent(admin, "core.uninstall_module", module_id="probe")
    admin.post(f"/api/v1/tools/calls/{call['id']}/deny")

    assert call["status"] == "awaiting_approval"
    assert admin.get("/api/v1/modules/probe").status_code == httpx.codes.OK


def test_after_a_connector_result_writes_ask(
    admin: httpx.Client, mcp_url: str
) -> None:
    connector = admin.post(
        "/api/v1/connectors",
        json={"name": "fake", "url": mcp_url},
    ).json()
    admin.patch(
        f"/api/v1/connectors/{connector['id']}",
        json={"read_tools": ["weather"]},
    )
    _grant(admin, modules_use="allow")

    before = _agent(admin, "probe.remember", "run-1", text="a")
    read = _agent(admin, "mcp.fake.weather", "run-1", city="Rome")
    after = _agent(admin, "probe.remember", "run-1", text="b")
    other_run = _agent(admin, "probe.remember", "run-2", text="c")

    assert before["status"] == "ok"
    assert read["status"] == "ok"
    assert after["status"] == "awaiting_approval"
    assert other_run["status"] == "ok"


def test_a_delegation_ends_with_the_session(
    admin: httpx.Client, member: httpx.Client
) -> None:
    delegation = member.post(f"{_PROBE}/delegation").json()["delegation"]
    with orm.Session(db.get_engine()) as session:
        assert delegations.find(session, delegation, "probe") is not None
        assert delegations.find(session, delegation, "hello") is None

    member.post("/api/v1/auth/logout")
    response = admin.post(
        f"{_PROBE}/tools/core.list_modules",
        json={"args": {}, "delegation": delegation},
    )

    assert response.json() == {"code": "delegation_invalid", "status": 403}


def test_the_audit_log_is_yours_unless_you_may_read_it_all(
    admin: httpx.Client, member: httpx.Client
) -> None:
    member.post(
        "/api/v1/tools/probe.whisper/calls",
        json={"args": {"text": "hi", "password": "hunter2"}},
    )
    admin.post("/api/v1/tools/core.list_modules/calls", json={})

    theirs = _audit(member)
    everyone = _audit(admin)
    by_prefix = _audit(admin, tool="probe.")

    assert {e["tool"] for e in theirs} == {"probe.whisper"}
    assert theirs[0]["args"]["password"] == "[redacted]"
    assert "hunter2" not in str(theirs)
    assert {e["tool"] for e in everyone} == {
        "probe.whisper",
        "core.list_modules",
    }
    assert [e["tool"] for e in by_prefix] == ["probe.whisper"]


def test_a_role_limited_to_some_modules_cannot_open_others(
    admin: httpx.Client, member: httpx.Client
) -> None:
    role = admin.post(
        "/api/v1/roles",
        json={
            "name": "Hello only",
            "permissions": ["modules:read", "modules:use"],
            "modules": ["hello"],
        },
    ).json()
    me = member.get("/api/v1/auth/me").json()
    admin.patch(f"/api/v1/users/{me['id']}", json={"role_id": role["id"]})

    listed = [m["id"] for m in member.get("/api/v1/modules").json()]
    shown = member.get("/api/v1/modules/probe")
    proxied = member.get(f"{_PROBE}/whoami")
    token = member.post("/api/v1/modules/probe/ui-token")
    tools_seen = [t["name"] for t in member.get("/api/v1/tools").json()]

    assert "hello" in listed
    assert "probe" not in listed
    assert shown.status_code == httpx.codes.NOT_FOUND
    assert proxied.json()["code"] == "module_not_found"
    assert token.status_code == httpx.codes.NOT_FOUND
    assert not [name for name in tools_seen if name.startswith("probe.")]


def test_core_only_paths_of_a_module_are_not_proxied(
    member: httpx.Client,
) -> None:
    response = member.post(f"{_PROBE}/_bloom/tools/whisper", json={})

    assert response.status_code == httpx.codes.NOT_FOUND
    assert response.json()["code"] == "route_not_found"
