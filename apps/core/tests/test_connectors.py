"""Tests of connectors: MCP servers whose tools Bloom offers."""

import httpx
import pytest
import sqlalchemy

from app import connectors
from app import db
from app import models
from tests import conftest


def _add(client: httpx.Client, url: str, **fields: object) -> httpx.Response:
    return client.post(
        "/api/v1/connectors", json={"name": "fake", "url": url, **fields}
    )


def test_secrets_are_encrypted_and_bound_to_the_key() -> None:
    sealed = connectors.encrypt("key-1", "s3cret")

    assert b"s3cret" not in sealed
    assert connectors.decrypt("key-1", sealed) == "s3cret"
    with pytest.raises(connectors.ConnectorError):
        connectors.decrypt("key-2", sealed)


def test_a_manager_adds_a_local_connector_and_its_tools(
    admin: httpx.Client, mcp_url: str
) -> None:
    conftest.mcp_authorizations.clear()

    created = _add(admin, mcp_url, secret="s3cret", shared=True)

    assert created.status_code == httpx.codes.CREATED, created.text
    connector = created.json()
    assert connector["shared"] is True
    assert connector["has_secret"] is True
    assert "secret" not in connector
    assert connector["status"] == "ok"
    assert {t["name"]: t["read"] for t in connector["tools"]} == {
        "weather": False,
        "post_note": False,
    }
    assert "Bearer s3cret" in conftest.mcp_authorizations
    with db.get_engine().connect() as connection:
        stored = connection.scalar(
            sqlalchemy.select(models.Connector.secret_encrypted)
        )
    assert b"s3cret" not in stored


def test_members_reach_only_public_addresses_and_only_for_themselves(
    member: httpx.Client, mcp_url: str
) -> None:
    local = _add(member, mcp_url)
    shared = _add(member, "https://example.com/mcp", shared=True)

    assert local.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert local.json()["code"] == "connector_address"
    assert shared.status_code == httpx.codes.FORBIDDEN
    assert shared.json()["code"] == "permission_denied"


def test_names_are_unique_and_urls_must_be_http(
    admin: httpx.Client, mcp_url: str
) -> None:
    _add(admin, mcp_url)

    again = _add(admin, mcp_url)
    ftp = admin.post(
        "/api/v1/connectors", json={"name": "ftp", "url": "ftp://x/mcp"}
    )

    assert again.json()["code"] == "connector_name_taken"
    assert ftp.json()["code"] == "connector_address"


def test_owner_marks_tools_read_and_changes_the_secret(
    admin: httpx.Client, mcp_url: str
) -> None:
    connector = _add(admin, mcp_url, secret="old").json()
    url = f"/api/v1/connectors/{connector['id']}"

    marked = admin.patch(url, json={"read_tools": ["weather"]})
    unknown = admin.patch(url, json={"read_tools": ["nope"]})
    cleared = admin.patch(url, json={"secret": ""})
    tools = {
        t["name"]: t["risk"]
        for t in admin.get("/api/v1/tools", params={"q": "mcp"}).json()
        if t["source"] == "connector"
    }

    assert [t["read"] for t in marked.json()["tools"]] == [True, False]
    assert unknown.json()["code"] == "unknown_tool"
    assert cleared.json()["has_secret"] is False
    assert tools == {"mcp.fake.weather": "read", "mcp.fake.post_note": "write"}


def test_a_connector_tool_is_called_for_the_user(
    admin: httpx.Client, mcp_url: str
) -> None:
    _add(admin, mcp_url)

    response = admin.post(
        "/api/v1/tools/mcp.fake.weather/calls",
        json={"args": {"city": "Rome"}},
    )

    assert response.status_code == httpx.codes.OK, response.text
    assert response.json()["status"] == "ok"
    assert "Sunny in Rome." in str(response.json()["result"])


def test_personal_connectors_are_their_owners_only(
    admin: httpx.Client, member: httpx.Client, mcp_url: str
) -> None:
    connector = _add(admin, mcp_url).json()

    listed = member.get("/api/v1/connectors").json()
    tools = member.get("/api/v1/tools", params={"q": "weather"}).json()
    changed = member.patch(
        f"/api/v1/connectors/{connector['id']}", json={"enabled": False}
    )

    assert listed == []
    assert not [t for t in tools if t["source"] == "connector"]
    assert changed.json()["code"] == "connector_not_found"


def test_an_unreachable_connector_says_why_and_can_be_refreshed(
    admin: httpx.Client, mcp_url: str
) -> None:
    connector = _add(admin, mcp_url).json()
    url = f"/api/v1/connectors/{connector['id']}"
    admin.patch(url, json={"url": "http://127.0.0.1:9/mcp"})

    broken = admin.post(f"{url}/refresh")
    admin.patch(url, json={"url": mcp_url})
    fixed = admin.post(f"{url}/refresh")
    deleted = admin.delete(url)

    assert broken.json()["status"] == "error"
    assert broken.json()["error"]
    assert fixed.json()["status"] == "ok"
    assert deleted.status_code == httpx.codes.NO_CONTENT


def test_a_rejected_secret_says_so_and_is_not_saved(
    admin: httpx.Client, mcp_url: str
) -> None:
    rejected = _add(admin, mcp_url, secret="wrong")
    connector = _add(admin, mcp_url, secret="s3cret").json()
    url = f"/api/v1/connectors/{connector['id']}"
    changed = admin.patch(url, json={"secret": "wrong"})
    kept = admin.post(f"{url}/refresh")

    assert rejected.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert rejected.json()["code"] == "connector_secret_rejected"
    assert "rejected the secret (401)" in rejected.json()["detail"]
    assert changed.json()["code"] == "connector_secret_rejected"
    assert kept.json()["status"] == "ok"
    assert [c["id"] for c in admin.get("/api/v1/connectors").json()] == [
        connector["id"]
    ]
    admin.delete(url)
