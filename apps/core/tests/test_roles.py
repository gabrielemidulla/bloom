"""Tests of roles: the permissions they grant, and editing them."""

import httpx

from app import permissions
from tests import conftest


def _role(admin: httpx.Client, name: str, granted: list[str]) -> dict:
    response = admin.post(
        "/api/v1/roles",
        json={"name": name, "permissions": granted, "modules": "*"},
    )
    assert response.status_code == httpx.codes.CREATED, response.text
    return response.json()


def _give(admin: httpx.Client, client: httpx.Client, role_id: str) -> None:
    me = client.get("/api/v1/auth/me").json()
    response = admin.patch(
        f"/api/v1/users/{me['id']}", json={"role_id": role_id}
    )
    assert response.status_code == httpx.codes.OK, response.text


def test_every_signed_in_user_can_read_the_permission_catalog(
    member: httpx.Client,
) -> None:
    listed = member.get("/api/v1/permissions").json()
    with httpx.Client(base_url=conftest.CORE_URL) as anonymous:
        refused = anonymous.get("/api/v1/permissions")

    assert [p["name"] for p in listed] == [p.name for p in permissions.CATALOG]
    assert all(p["title"] and p["description"] for p in listed)
    assert refused.status_code == httpx.codes.UNAUTHORIZED


def test_builtin_roles_are_listed_first_and_cannot_change(
    admin: httpx.Client,
) -> None:
    _role(admin, "Viewer", ["modules:read"])

    roles = admin.get("/api/v1/roles").json()
    builtin = str(permissions.ADMIN_ROLE_ID)
    renamed = admin.patch(f"/api/v1/roles/{builtin}", json={"name": "Boss"})
    deleted = admin.delete(f"/api/v1/roles/{builtin}")

    assert [(r["name"], r["builtin"]) for r in roles] == [
        ("admin", True),
        ("member", True),
        ("Viewer", False),
    ]
    assert roles[0]["permissions"] == sorted(permissions.NAMES)
    assert roles[0]["users"] == 1
    assert renamed.json()["code"] == deleted.json()["code"] == "builtin_role"


def test_roles_are_created_renamed_and_deleted(admin: httpx.Client) -> None:
    role = _role(admin, "Viewer", ["modules:read", "modules:read"])

    taken = admin.post(
        "/api/v1/roles", json={"name": "viewer", "permissions": []}
    )
    unknown = admin.post(
        "/api/v1/roles", json={"name": "Odd", "permissions": ["root"]}
    )
    renamed = admin.patch(
        f"/api/v1/roles/{role['id']}",
        json={"name": "Watcher", "modules": ["images"]},
    )
    deleted = admin.delete(f"/api/v1/roles/{role['id']}")
    missing = admin.delete(f"/api/v1/roles/{role['id']}")

    assert role["permissions"] == ["modules:read"]
    assert taken.json()["code"] == "role_name_taken"
    assert unknown.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert renamed.json()["name"] == "Watcher"
    assert renamed.json()["modules"] == ["images"]
    assert deleted.status_code == httpx.codes.NO_CONTENT
    assert missing.json()["code"] == "user_role_not_found"


def test_a_role_in_use_cannot_be_deleted(
    admin: httpx.Client, member: httpx.Client
) -> None:
    role = _role(admin, "Viewer", ["modules:read"])
    _give(admin, member, role["id"])

    response = admin.delete(f"/api/v1/roles/{role['id']}")

    assert response.status_code == httpx.codes.CONFLICT
    assert response.json()["code"] == "role_in_use"


def test_only_people_managers_edit_roles(member: httpx.Client) -> None:
    listed = member.get("/api/v1/roles")
    created = member.post(
        "/api/v1/roles", json={"name": "Mine", "permissions": []}
    )

    assert listed.status_code == created.status_code == httpx.codes.FORBIDDEN
    assert created.json()["code"] == "permission_denied"


def test_a_role_change_applies_at_once(
    admin: httpx.Client, member: httpx.Client
) -> None:
    before = member.get("/api/v1/system/info")
    role = _role(admin, "Viewer", ["modules:read"])
    _give(admin, member, role["id"])

    after = member.get("/api/v1/system/info")
    me = member.get("/api/v1/auth/me").json()

    assert before.status_code == httpx.codes.OK
    assert after.status_code == httpx.codes.FORBIDDEN
    assert after.json()["code"] == "permission_denied"
    assert "settings:read" in after.json()["detail"]
    assert me["role"] == "Viewer"
    assert me["permissions"] == ["modules:read"]
    assert me["modules"] == "*"


def test_me_lists_the_permissions_of_the_role(
    admin: httpx.Client, member: httpx.Client
) -> None:
    mine = admin.get("/api/v1/auth/me").json()
    theirs = member.get("/api/v1/auth/me").json()

    assert mine["role"] == "admin"
    assert mine["permissions"] == sorted(permissions.NAMES)
    assert theirs["permissions"] == sorted(
        permissions.BUILTIN[permissions.MEMBER_ROLE_ID]
    )


def test_a_second_admin_role_holder_lets_the_first_step_down(
    admin: httpx.Client, member: httpx.Client
) -> None:
    _give(admin, member, str(permissions.ADMIN_ROLE_ID))
    me = admin.get("/api/v1/auth/me").json()

    demoted = admin.patch(
        f"/api/v1/users/{me['id']}",
        json={"role_id": str(permissions.MEMBER_ROLE_ID)},
    )

    assert demoted.status_code == httpx.codes.OK, demoted.text
    assert demoted.json()["role"] == permissions.MEMBER
