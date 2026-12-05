"""Tests of personal access tokens: what they may do on the API."""

import datetime
import time

import httpx
import pytest

from tests import conftest


def create_token(client: httpx.Client, **fields: object) -> dict:
    """Creates an access token for the client's user."""
    response = client.post("/api/v1/tokens", json={"name": "cli", **fields})
    assert response.status_code == httpx.codes.CREATED, response.text
    return response.json()


def bearer(token: str) -> httpx.Client:
    """Returns a client that presents a token and no cookie."""
    return httpx.Client(
        base_url=conftest.CORE_URL,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )


def test_a_token_is_shown_once_and_listed_without_its_secret(
    member: httpx.Client,
) -> None:
    created = create_token(member, name="Laptop")

    listed = member.get("/api/v1/tokens").json()

    assert created["token"]
    assert created["access_token"]["name"] == "Laptop"
    assert created["access_token"]["allow_write"] is False
    assert created["access_token"]["last_used_at"] is None
    assert listed == [created["access_token"]]
    assert created["token"] not in str(listed)


def test_a_token_reads_as_its_user_and_notes_its_use(
    member: httpx.Client,
) -> None:
    token = create_token(member)["token"]

    with bearer(token) as client:
        me = client.get("/api/v1/auth/me")

    assert me.json()["email"] == "bob@example.com"
    assert member.get("/api/v1/tokens").json()[0]["last_used_at"]


def test_a_read_only_token_changes_nothing(member: httpx.Client) -> None:
    token = create_token(member)["token"]

    with bearer(token) as client:
        renamed = client.patch("/api/v1/auth/me", json={"name": "Eve"})
        modules = client.get("/api/v1/modules")

    assert renamed.status_code == httpx.codes.FORBIDDEN
    assert renamed.json()["code"] == "token_read_only"
    assert modules.status_code == httpx.codes.OK
    assert member.get("/api/v1/auth/me").json()["name"] == "Bob Müller"


def test_a_token_with_write_access_changes_things(
    member: httpx.Client,
) -> None:
    token = create_token(member, allow_write=True)["token"]

    with bearer(token) as client:
        renamed = client.patch("/api/v1/auth/me", json={"name": "Eve"})

    assert renamed.status_code == httpx.codes.OK
    assert member.get("/api/v1/auth/me").json()["name"] == "Eve"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        (
            "POST",
            "/api/v1/auth/password",
            {"current_password": conftest.PASSWORD, "new_password": "x" * 9},
        ),
        ("GET", "/api/v1/tokens", None),
        ("POST", "/api/v1/tokens", {"name": "another"}),
        ("POST", "/api/v1/roles", {"name": "Helpers"}),
        ("PUT", "/api/v1/agent/grants", []),
        ("POST", "/api/v1/invitations", {}),
        ("POST", "/api/v1/devices/pairings", None),
    ],
)
def test_a_token_never_manages_access(
    admin: httpx.Client, method: str, path: str, body: object
) -> None:
    token = create_token(admin, allow_write=True)["token"]

    with bearer(token) as client:
        response = client.request(method, path, json=body)

    assert response.status_code == httpx.codes.FORBIDDEN, response.text
    assert response.json()["code"] == "token_not_allowed"


def test_a_token_carries_its_users_permissions_as_they_change(
    admin: httpx.Client, member: httpx.Client
) -> None:
    token = create_token(member)["token"]
    me = member.get("/api/v1/auth/me").json()
    role = admin.post("/api/v1/roles", json={"name": "Guests"}).json()

    with bearer(token) as client:
        before = client.get("/api/v1/modules")
        users = client.get("/api/v1/users")
        admin.patch(f"/api/v1/users/{me['id']}", json={"role_id": role["id"]})
        after = client.get("/api/v1/modules")

    assert before.status_code == httpx.codes.OK
    assert users.json()["code"] == "permission_denied"
    assert after.json()["code"] == "permission_denied"


def test_only_its_owner_revokes_a_token(
    admin: httpx.Client, member: httpx.Client
) -> None:
    created = create_token(member)
    url = f"/api/v1/tokens/{created['access_token']['id']}"

    by_admin = admin.delete(url)
    by_owner = member.delete(url)
    with bearer(created["token"]) as client:
        used = client.get("/api/v1/auth/me")

    assert by_admin.json()["code"] == "token_not_found"
    assert by_owner.status_code == httpx.codes.NO_CONTENT
    assert used.status_code == httpx.codes.UNAUTHORIZED
    assert member.get("/api/v1/tokens").json() == []


def test_an_expired_token_stops_working_and_stays_listed(
    member: httpx.Client,
) -> None:
    soon = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=1)
    created = create_token(member, expires_at=soon.isoformat())
    past = member.post(
        "/api/v1/tokens",
        json={"name": "old", "expires_at": "2020-01-01T00:00:00Z"},
    )

    time.sleep(1.1)
    with bearer(created["token"]) as client:
        used = client.get("/api/v1/auth/me")

    assert past.json()["code"] == "validation_failed"
    assert used.status_code == httpx.codes.UNAUTHORIZED
    assert len(member.get("/api/v1/tokens").json()) == 1


def test_tokens_outlive_a_password_change(member: httpx.Client) -> None:
    token = create_token(member)["token"]

    changed = member.post(
        "/api/v1/auth/password",
        json={"current_password": conftest.PASSWORD, "new_password": "y" * 9},
    )
    with bearer(token) as client:
        used = client.get("/api/v1/auth/me")

    assert changed.status_code == httpx.codes.NO_CONTENT
    assert used.status_code == httpx.codes.OK
