"""Tests of cloud providers through core: who may do what, in both modes."""

from collections.abc import Iterator

import httpx
import pytest
import sqlalchemy

from app import db
from tests import conftest
from tests import fake_models

_PROVIDER = {"kind": "openai", "api_key": "sk-test"}
_MODELS = {"models": [{"model": "gpt-x", "features": ["tools"]}]}
# What changes providers, with what each needs: all `models:manage`.
_MANAGING = [
    ("POST", "/api/v1/models/providers", _PROVIDER),
    ("PATCH", "/api/v1/models/providers/openai", {"name": "Work"}),
    ("POST", "/api/v1/models/providers/openai/test", None),
    ("PUT", "/api/v1/models/providers/openai/models", _MODELS),
    ("DELETE", "/api/v1/models/providers/openai", None),
]


@pytest.fixture(scope="module", autouse=True)
def probe() -> Iterator[None]:
    """Installs the probe module, whose `ears` slot is local_only."""
    conftest.install_probe()
    yield
    with db.get_engine().begin() as connection:
        connection.execute(sqlalchemy.text("TRUNCATE users CASCADE"))
    with httpx.Client(base_url=conftest.CORE_URL, timeout=60) as admin:
        conftest.sign_up_admin(admin)
        admin.delete("/api/v1/modules/probe", params={"purge": True})


def _set_mode(client: httpx.Client, mode: str) -> None:
    response = client.patch("/api/v1/auth/me", json={"mode": mode})
    assert response.status_code == httpx.codes.OK, response.text


@pytest.mark.parametrize("mode", ["simple", "advanced"])
@pytest.mark.parametrize("call", _MANAGING)
def test_changing_providers_needs_models_manage_in_both_modes(
    admin: httpx.Client,
    member: httpx.Client,
    mode: str,
    call: tuple[str, str, dict | None],
) -> None:
    method, path, body = call
    _set_mode(member, mode)
    _set_mode(admin, mode)

    refused = member.request(method, path, json=body)
    allowed = admin.request(method, path, json=body)

    assert refused.status_code == httpx.codes.FORBIDDEN
    assert refused.json()["code"] == "permission_denied"
    assert allowed.is_success, allowed.text


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_anyone_who_reads_models_sees_providers_without_keys(
    member: httpx.Client, mode: str
) -> None:
    _set_mode(member, mode)

    listed = member.get("/api/v1/models/providers")

    assert listed.status_code == httpx.codes.OK
    assert listed.json()[0]["has_key"] is True
    assert "api_key" not in listed.text


def test_adding_a_provider_passes_the_key_to_the_model_manager(
    admin: httpx.Client,
) -> None:
    response = admin.post("/api/v1/models/providers", json=_PROVIDER)

    assert response.status_code == httpx.codes.CREATED
    assert fake_models.calls[-1][2] == _PROVIDER
    assert "sk-test" not in response.text


def test_a_local_only_slot_refuses_a_cloud_model(
    admin: httpx.Client,
) -> None:
    refused = admin.put(
        "/api/v1/models/roles/probe.ears", json={"variant": "openai:gpt-x"}
    )
    local = admin.put(
        "/api/v1/models/roles/probe.ears", json={"variant": "tiny-q4"}
    )
    other = admin.put(
        "/api/v1/models/roles/probe.writer", json={"variant": "openai:gpt-x"}
    )

    assert refused.status_code == httpx.codes.CONFLICT
    assert refused.json()["code"] == "slot_local_only"
    assert "Probe" in refused.json()["detail"]
    assert local.status_code == httpx.codes.OK
    assert other.status_code == httpx.codes.OK


def test_the_manifest_says_which_slots_are_local_only(
    member: httpx.Client,
) -> None:
    probe = member.get("/api/v1/modules/probe").json()

    slots = {slot["slot"]: slot["local_only"] for slot in probe["models"]}
    assert slots == {"writer": False, "ears": True}


def test_plans_carry_local_only_to_the_model_manager(
    admin: httpx.Client,
) -> None:
    admin.get("/api/v1/modules/probe/plan")

    planned = [call for call in fake_models.calls if call[1] == "/plan"][-1]
    assert [slot["local_only"] for slot in planned[2]["slots"]] == [
        False,
        True,
    ]


def test_removing_a_provider_is_a_destructive_tool(
    admin: httpx.Client,
) -> None:
    tools = {
        tool["name"]: tool
        for tool in admin.get("/api/v1/tools", params={"limit": 500}).json()
    }

    assert tools["core.models_delete_provider"]["risk"] == "destructive"
    assert tools["core.models_list_providers"]["risk"] == "read"
    assert "core.models_create_provider" not in tools
    assert "core.models_update_provider" not in tools


def test_anyone_who_reads_models_sees_one_provider(
    member: httpx.Client,
) -> None:
    response = member.get("/api/v1/models/providers/openai")

    assert response.status_code == httpx.codes.OK
    assert response.json()["host"] == "api.openai.test"
    assert "api_key" not in response.text


def test_managing_models_says_it_covers_providers(
    member: httpx.Client,
) -> None:
    listed = member.get("/api/v1/permissions").json()

    manage = next(p for p in listed if p["name"] == "models:manage")
    assert "cloud providers" in manage["description"]


def test_a_modules_local_only_slot_is_marked_for_the_model_manager(
    admin: httpx.Client,
) -> None:
    admin.post("/api/modules/probe/transcribe")
    ears = fake_models.local_only[-1]
    admin.post("/api/modules/probe/chat")
    writer = fake_models.local_only[-1]

    assert ears == "probe.ears"
    assert writer is None


def test_a_persons_request_for_a_local_only_role_is_marked(
    admin: httpx.Client,
) -> None:
    path = "/api/v1/inference/v1/chat/completions"
    admin.post(path, json={"model": "probe.ears", "messages": []})
    ears = fake_models.local_only[-1]
    admin.post(
        path,
        json={"model": "probe.writer", "messages": []},
        headers={"X-Bloom-Local-Only": ""},
    )
    writer = fake_models.local_only[-1]

    assert ears == "probe.ears"
    assert writer is None


@pytest.fixture
def bound() -> Iterator[dict[str, str]]:
    """Roles the fake model manager lists as bound, emptied afterwards."""
    yield fake_models.bound
    fake_models.bound.clear()
    fake_models.unsatisfiable.clear()


def _since(start: int) -> list[tuple[str, str, object]]:
    return fake_models.calls[start:]


def test_removing_a_provider_rebinds_module_roles_at_once(
    admin: httpx.Client, bound: dict[str, str]
) -> None:
    bound["probe.writer"] = "openai:gpt-x"
    start = len(fake_models.calls)

    response = admin.delete("/api/v1/models/providers/openai")

    assert response.status_code == httpx.codes.NO_CONTENT
    calls = _since(start)
    deleted = calls.index(("DELETE", "/providers/openai", b""))
    rebound = (
        "PUT",
        "/roles/probe.writer",
        {"variant": "tiny-q4", "origin": "auto"},
    )
    assert rebound in calls[deleted:]


def test_a_slot_made_local_only_loses_its_cloud_model(
    admin: httpx.Client, bound: dict[str, str]
) -> None:
    bound["probe.ears"] = "openai:gpt-x"
    bound["probe.writer"] = "openai:gpt-x"
    fake_models.unsatisfiable.add("probe.ears")
    start = len(fake_models.calls)

    admin.post("/api/v1/modules/probe/enable")

    deleted = [path for method, path, _ in _since(start) if method == "DELETE"]
    assert "/roles/probe.ears" in deleted
    assert "/roles/probe.writer" not in deleted


def _agent(client: httpx.Client, name: str, **args: object) -> dict:
    """Has the probe call a tool for the client's user."""
    response = client.post(
        f"/api/modules/probe/tools/{name}", json={"args": args}
    )
    assert response.status_code == httpx.codes.OK, response.text
    return response.json()


def _grant(client: httpx.Client, mode: str | None) -> None:
    grants = [{"permission": "models:choose", "mode": mode}] if mode else []
    response = client.put("/api/v1/agent/grants", json=grants)
    assert response.status_code == httpx.codes.OK, response.text


@pytest.fixture
def allowed(admin: httpx.Client) -> Iterator[None]:
    """Lets the assistant choose models without asking, then resets it."""
    _grant(admin, "allow")
    yield
    _grant(admin, None)


@pytest.mark.parametrize("mode", ["simple", "advanced"])
@pytest.mark.usefixtures("allowed")
def test_an_agent_binding_a_cloud_model_always_asks(
    admin: httpx.Client, mode: str
) -> None:
    _set_mode(admin, mode)
    start = len(fake_models.calls)

    cloud = _agent(
        admin,
        "core.models_put_role",
        role="probe.writer",
        variant="openai:gpt-x",
    )
    waiting = admin.get(f"/api/v1/tools/calls/{cloud['id']}").json()
    admin.post(f"/api/v1/tools/calls/{cloud['id']}/deny")
    local = _agent(
        admin, "core.models_put_role", role="probe.writer", variant="tiny-q4"
    )

    assert cloud["status"] == "awaiting_approval"
    assert cloud["risk"] == "destructive"
    assert "OpenAI (api.openai.test)" in cloud["description"]
    assert waiting["description"] == cloud["description"]
    assert local["status"] == "ok"
    puts = [body for method, path, body in _since(start) if method == "PUT"]
    assert puts == [{"variant": "tiny-q4"}]


def test_an_access_token_binds_a_cloud_model_only_by_asking(
    admin: httpx.Client,
) -> None:
    created = admin.post(
        "/api/v1/tokens", json={"name": "cli", "allow_write": True}
    )
    headers = {"Authorization": f"Bearer {created.json()['token']}"}
    body = {"variant": "openai:gpt-x"}

    with httpx.Client(base_url=conftest.CORE_URL, headers=headers) as token:
        direct = token.put("/api/v1/models/roles/probe.writer", json=body)
        local = token.put(
            "/api/v1/models/roles/probe.writer", json={"variant": "tiny-q4"}
        )
        tool = token.post(
            "/api/v1/tools/core.models_put_role/calls",
            json={"args": {"role": "probe.writer", **body}},
        )

    assert direct.status_code == httpx.codes.FORBIDDEN
    assert direct.json()["code"] == "token_not_allowed"
    assert local.status_code == httpx.codes.OK
    assert tool.status_code == httpx.codes.ACCEPTED
    assert tool.json()["status"] == "awaiting_approval"


def test_only_who_may_see_the_models_is_told_which_took_the_memory(
    admin: httpx.Client, member: httpx.Client
) -> None:
    chats_only = {"name": "C", "permissions": ["modules:use"], "modules": "*"}
    viewer = admin.post("/api/v1/roles", json=chats_only).json()
    with httpx.Client(base_url=conftest.CORE_URL) as other:
        conftest.invite(admin, other, "carol@example.com")
        me = other.get("/api/v1/auth/me").json()
        admin.patch(f"/api/v1/users/{me['id']}", json={"role_id": viewer["id"]})
        fake_models.unnamed.clear()
        body = {"model": "chat.default", "messages": []}
        member.post("/api/v1/inference/v1/chat/completions", json=body)
        other.post("/api/v1/inference/v1/chat/completions", json=body)
        # A module, for nobody, then for each of them.
        member.post("/api/modules/probe/chat")
        member.post("/api/modules/probe/chat-for")
        other.post("/api/modules/probe/chat-for")

    assert fake_models.unnamed == [None, "true", "true", None, "true"]
