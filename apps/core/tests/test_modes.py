"""Tests of Simple and Advanced: a view of each person's, never a permission."""

import httpx
import pytest


def _set_mode(client: httpx.Client, mode: str) -> httpx.Response:
    return client.patch("/api/v1/auth/me", json={"mode": mode})


def test_everyone_starts_in_simple(
    admin: httpx.Client, member: httpx.Client
) -> None:
    assert admin.get("/api/v1/auth/me").json()["mode"] == "simple"
    assert member.get("/api/v1/auth/me").json()["mode"] == "simple"


def test_people_set_their_own_mode(
    admin: httpx.Client, member: httpx.Client
) -> None:
    response = _set_mode(member, "advanced")

    assert response.status_code == httpx.codes.OK, response.text
    assert member.get("/api/v1/auth/me").json()["mode"] == "advanced"
    assert admin.get("/api/v1/auth/me").json()["mode"] == "simple"
    assert _set_mode(member, "simple").status_code == httpx.codes.OK
    assert member.get("/api/v1/auth/me").json()["mode"] == "simple"


def test_setting_the_mode_leaves_the_rest_of_the_profile(
    admin: httpx.Client,
) -> None:
    before = admin.get("/api/v1/auth/me").json()

    _set_mode(admin, "advanced")
    after = admin.get("/api/v1/auth/me").json()

    assert (after["name"], after["email"]) == (before["name"], before["email"])


def test_an_unknown_mode_is_refused(admin: httpx.Client) -> None:
    response = _set_mode(admin, "nerd")

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert admin.get("/api/v1/auth/me").json()["mode"] == "simple"


def test_only_admins_choose_models_by_default(
    admin: httpx.Client, member: httpx.Client
) -> None:
    catalog = [p["name"] for p in admin.get("/api/v1/permissions").json()]
    mine = admin.get("/api/v1/auth/me").json()["permissions"]
    theirs = member.get("/api/v1/auth/me").json()["permissions"]

    assert "models:choose" in catalog
    assert "models:choose" in mine
    assert "models:choose" not in theirs


# What Advanced reveals on the pages it changes, with what each needs. The
# mode only shows them: the endpoints decide, the same way in either mode.
_REVEALED = [
    ("POST", "/api/v1/modules", {"source": "/nowhere"}),
    ("GET", "/api/v1/modules/chat/logs", None),
    # Images' model chip, which rebinds its painter for everyone.
    ("PUT", "/api/v1/models/roles/images.painter", {"variant": "tiny-q4"}),
]


@pytest.mark.parametrize("mode", ["simple", "advanced"])
@pytest.mark.parametrize(("method", "path", "body"), _REVEALED)
def test_what_advanced_reveals_is_refused_without_permission_in_both_modes(
    member: httpx.Client,
    mode: str,
    method: str,
    path: str,
    body: dict | None,
) -> None:
    _set_mode(member, mode)

    response = member.request(method, path, json=body)

    assert response.status_code == httpx.codes.FORBIDDEN
    assert response.json()["code"] == "permission_denied"


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_a_new_token_needs_a_signed_in_session_in_both_modes(
    member: httpx.Client, mode: str
) -> None:
    _set_mode(member, mode)
    created = member.post(
        "/api/v1/tokens", json={"name": "Script", "allow_write": True}
    )
    assert created.status_code == httpx.codes.CREATED, created.text

    with httpx.Client(
        base_url=str(member.base_url),
        headers={"Authorization": f"Bearer {created.json()['token']}"},
    ) as token:
        refused = token.post("/api/v1/tokens", json={"name": "Another"})

    assert refused.status_code == httpx.codes.FORBIDDEN


def _manager_who_does_not_choose(
    admin: httpx.Client, member: httpx.Client
) -> None:
    role = admin.post(
        "/api/v1/roles",
        json={
            "name": "Keeper",
            "permissions": ["models:read", "models:manage"],
            "modules": "*",
        },
    )
    assert role.status_code == httpx.codes.CREATED, role.text
    me = member.get("/api/v1/auth/me").json()
    given = admin.patch(
        f"/api/v1/users/{me['id']}", json={"role_id": role.json()["id"]}
    )
    assert given.status_code == httpx.codes.OK, given.text


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_choosing_a_model_needs_models_choose_in_both_modes(
    admin: httpx.Client, member: httpx.Client, mode: str
) -> None:
    _manager_who_does_not_choose(admin, member)
    _set_mode(member, mode)
    _set_mode(admin, mode)
    body = {"variant": "tiny-q4"}

    refused = member.put("/api/v1/models/roles/chat.default", json=body)
    chosen = admin.put("/api/v1/models/roles/chat.default", json=body)

    assert refused.status_code == httpx.codes.FORBIDDEN
    assert refused.json()["code"] == "permission_denied"
    assert "models:choose" in refused.json()["detail"]
    assert chosen.status_code == httpx.codes.OK, chosen.text


@pytest.mark.parametrize("mode", ["simple", "advanced"])
def test_letting_bloom_choose_again_needs_only_models_manage(
    admin: httpx.Client, member: httpx.Client, mode: str
) -> None:
    _manager_who_does_not_choose(admin, member)
    _set_mode(member, mode)

    response = member.delete("/api/v1/models/roles/chat.default")

    assert response.status_code == httpx.codes.NO_CONTENT, response.text
