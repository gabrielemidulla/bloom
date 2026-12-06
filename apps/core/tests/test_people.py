"""Tests of users, invitations and paired devices."""

from collections.abc import Iterable
from concurrent import futures
import json
import threading

import httpx
import pytest
import sqlalchemy
from sqlalchemy import orm

from app import config
from app import db
from app import main
from app import permissions
from app import security
from app.api.v1 import identity
from app.api.v1 import people
from tests import conftest

ADMIN = str(permissions.ADMIN_ROLE_ID)
MEMBER = str(permissions.MEMBER_ROLE_ID)


def test_users_are_listed_for_admins_only(
    admin: httpx.Client, member: httpx.Client
) -> None:
    listed = admin.get("/api/v1/users")
    refused = member.get("/api/v1/users")

    assert [user["email"] for user in listed.json()] == [
        "ada@example.com",
        "bob@example.com",
    ]
    assert refused.status_code == httpx.codes.FORBIDDEN
    assert refused.json()["code"] == "permission_denied"


def test_admin_promotes_and_renames_member(
    admin: httpx.Client, member: httpx.Client
) -> None:
    bob = member.get("/api/v1/auth/me").json()

    response = admin.patch(
        f"/api/v1/users/{bob['id']}", json={"role_id": ADMIN, "name": "Rob"}
    )

    assert response.json()["role"] == "admin"
    assert response.json()["name"] == "Rob"
    assert member.get("/api/v1/users").status_code == httpx.codes.OK


def test_last_admin_cannot_be_demoted_or_deleted(admin: httpx.Client) -> None:
    ada = admin.get("/api/v1/auth/me").json()

    demote = admin.patch(f"/api/v1/users/{ada['id']}", json={"role_id": MEMBER})
    delete = admin.delete(f"/api/v1/users/{ada['id']}")

    assert demote.json()["code"] == "last_admin"
    assert delete.json()["code"] == "last_admin"


def test_deleting_user_ends_their_sessions(
    admin: httpx.Client, member: httpx.Client
) -> None:
    bob = member.get("/api/v1/auth/me").json()

    deleted = admin.delete(f"/api/v1/users/{bob['id']}")

    assert deleted.status_code == httpx.codes.NO_CONTENT
    gone = member.get("/api/v1/auth/me")
    again = admin.delete(f"/api/v1/users/{bob['id']}")

    assert gone.status_code == httpx.codes.UNAUTHORIZED
    assert again.status_code == httpx.codes.NOT_FOUND


def test_invitation_lifecycle(admin: httpx.Client) -> None:
    created = admin.post(
        "/api/v1/invitations", json={"role_id": ADMIN, "note": "For Grace"}
    ).json()
    token = created["token"]

    listed = admin.get("/api/v1/invitations").json()
    lookup = admin.get(f"/api/v1/invitations/lookup/{token}").json()
    with httpx.Client(base_url=conftest.CORE_URL) as grace:
        accepted = grace.post(
            "/api/v1/invitations/accept",
            json={
                "token": token,
                "name": "Grace",
                "email": "grace@example.com",
                "password": conftest.PASSWORD,
            },
        )
        me = grace.get("/api/v1/auth/me").json()
    reused = admin.get(f"/api/v1/invitations/lookup/{token}")

    assert created["url"].endswith(f"/invite/{token}")
    assert [i["note"] for i in listed] == ["For Grace"]
    assert lookup["role"] == "admin"
    assert lookup["invited_by"] == "Ada"
    assert lookup["instance_name"] == "Bloom"
    assert accepted.status_code == httpx.codes.CREATED
    assert me["role"] == "admin"
    assert reused.json()["code"] == "invitation_invalid"
    assert admin.get("/api/v1/invitations").json() == []


def test_invitation_cannot_take_existing_email(admin: httpx.Client) -> None:
    token = admin.post("/api/v1/invitations", json={}).json()["token"]

    response = admin.post(
        "/api/v1/invitations/accept",
        json={
            "token": token,
            "name": "Ada again",
            "email": "ada@example.com",
            "password": conftest.PASSWORD,
        },
    )

    assert response.json()["code"] == "email_taken"
    assert admin.get(f"/api/v1/invitations/lookup/{token}").is_success


def _check_emails_together(monkeypatch: pytest.MonkeyPatch) -> None:
    """Makes two requests both find an email free before either takes it."""
    both_checked = threading.Barrier(2, timeout=10)
    check = identity.ensure_email_free

    def check_together(session: orm.Session, email: str) -> None:
        check(session, email)
        both_checked.wait()

    monkeypatch.setattr(identity, "ensure_email_free", check_together)


def _one_took_it(responses: Iterable[httpx.Response], status: int) -> None:
    done, refused = sorted(responses, key=lambda r: r.status_code)
    assert done.status_code == status
    assert refused.status_code == httpx.codes.CONFLICT
    assert refused.headers["content-type"] == "application/problem+json"
    assert refused.json()["code"] == "email_taken"


def test_racing_invitations_cannot_share_an_email(
    admin: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens = [
        admin.post("/api/v1/invitations", json={}).json()["token"]
        for _ in range(2)
    ]
    _check_emails_together(monkeypatch)

    def accept(token: str) -> httpx.Response:
        with httpx.Client(base_url=conftest.CORE_URL, timeout=30) as client:
            return client.post(
                "/api/v1/invitations/accept",
                json={
                    "token": token,
                    "name": "Grace",
                    "email": "grace@example.com",
                    "password": conftest.PASSWORD,
                },
            )

    with futures.ThreadPoolExecutor(2) as pool:
        _one_took_it(pool.map(accept, tokens), httpx.codes.CREATED)


def test_two_people_cannot_change_to_one_email_at_once(
    admin: httpx.Client, member: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _check_emails_together(monkeypatch)

    def change(person: httpx.Client) -> httpx.Response:
        return person.patch(
            "/api/v1/auth/me", json={"email": "grace@example.com"}
        )

    with futures.ThreadPoolExecutor(2) as pool:
        _one_took_it(pool.map(change, [admin, member]), httpx.codes.OK)


def test_deleted_invitation_stops_working(admin: httpx.Client) -> None:
    created = admin.post("/api/v1/invitations", json={}).json()

    deleted = admin.delete(f"/api/v1/invitations/{created['invitation']['id']}")
    lookup = admin.get(f"/api/v1/invitations/lookup/{created['token']}")

    assert deleted.status_code == httpx.codes.NO_CONTENT
    assert lookup.status_code == httpx.codes.NOT_FOUND


def test_invitation_outlives_its_inviter(admin: httpx.Client) -> None:
    with httpx.Client(base_url=conftest.CORE_URL) as grace:
        token = admin.post("/api/v1/invitations", json={"role_id": ADMIN})
        grace_user = grace.post(
            "/api/v1/invitations/accept",
            json={
                "token": token.json()["token"],
                "name": "Grace",
                "email": "grace@example.com",
                "password": conftest.PASSWORD,
            },
        ).json()
        created = grace.post("/api/v1/invitations", json={}).json()
    admin.delete(f"/api/v1/users/{grace_user['id']}")

    lookup = admin.get(f"/api/v1/invitations/lookup/{created['token']}")

    assert lookup.json()["invited_by"] is None


def test_members_cannot_invite(member: httpx.Client) -> None:
    response = member.post("/api/v1/invitations", json={})

    assert response.status_code == httpx.codes.FORBIDDEN


def _pair(client: httpx.Client, code: str) -> httpx.Response:
    return client.post(
        "/api/v1/devices/pair", json={"code": code, "name": "Ada's phone"}
    )


def test_device_pairing_lifecycle(
    admin: httpx.Client, client: httpx.Client
) -> None:
    pairing = admin.post("/api/v1/devices/pairings").json()
    qr = json.loads(pairing["qr"])

    with httpx.Client(base_url=conftest.CORE_URL) as phone:
        paired = _pair(phone, qr["code"])
        token = paired.json()["token"]
        phone.headers["Authorization"] = f"Bearer {token}"
        me = phone.get("/api/v1/auth/me")
        reused = _pair(phone, qr["code"])
        devices = admin.get("/api/v1/devices").json()
        revoked = admin.delete(f"/api/v1/devices/{devices[0]['id']}")
        after = phone.get("/api/v1/auth/me")

    assert qr["v"] == 1
    assert qr["name"] == "Bloom"
    assert qr["urls"] == [conftest.CORE_URL]
    assert pairing["url"] == f"{conftest.CORE_URL}/pair?code={qr['code']}"
    assert paired.status_code == httpx.codes.CREATED
    assert paired.json()["user"]["email"] == "ada@example.com"
    assert me.json()["email"] == "ada@example.com"
    assert reused.json()["code"] == "pairing_invalid"
    assert [device["name"] for device in devices] == ["Ada's phone"]
    assert revoked.status_code == httpx.codes.NO_CONTENT
    assert after.status_code == httpx.codes.UNAUTHORIZED


def test_pairing_link_uses_the_public_url(admin: httpx.Client) -> None:
    public = config.get_settings().model_copy(
        update={"public_url": "https://bloom.example.com/"}
    )
    main.app.dependency_overrides[config.get_settings] = lambda: public
    try:
        pairing = admin.post("/api/v1/devices/pairings").json()
    finally:
        main.app.dependency_overrides.clear()

    code = pairing["code"]
    assert pairing["url"] == f"https://bloom.example.com/pair?code={code}"
    assert json.loads(pairing["qr"])["urls"] == [
        "https://bloom.example.com",
        conftest.CORE_URL,
    ]


def test_pairing_code_can_be_typed(admin: httpx.Client) -> None:
    code = admin.post("/api/v1/devices/pairings").json()["code"]
    typed = f" {code[:4].lower()}-{code[4:].lower()} "

    response = _pair(admin, typed)

    assert len(code) == security.PAIRING_CODE_LENGTH
    assert set(code) <= set(security.PAIRING_CODE_ALPHABET)
    assert response.status_code == httpx.codes.CREATED


def test_wrong_pairing_codes_lock_the_client_out(admin: httpx.Client) -> None:
    code = admin.post("/api/v1/devices/pairings").json()["code"]

    wrong = [_pair(admin, "AAAA-AAAA") for _ in range(5)]
    locked = _pair(admin, code)

    assert {r.json()["code"] for r in wrong} == {"pairing_invalid"}
    assert locked.status_code == httpx.codes.TOO_MANY_REQUESTS
    assert locked.json()["code"] == "too_many_attempts"
    assert int(locked.headers["retry-after"]) > 0


def test_wrong_pairing_codes_lock_everyone_out(admin: httpx.Client) -> None:
    code = admin.post("/api/v1/devices/pairings").json()["code"]
    for _ in range(30):
        people._pair_global_limiter.fail("all")

    response = _pair(admin, code)

    assert response.json()["code"] == "too_many_attempts"


def test_expired_pairing_code_is_refused(admin: httpx.Client) -> None:
    code = admin.post("/api/v1/devices/pairings").json()["code"]
    with db.get_engine().begin() as connection:
        connection.execute(
            sqlalchemy.text(
                "UPDATE pairings SET expires_at = now() - interval '1 second'"
            )
        )

    response = _pair(admin, code)

    assert response.status_code == httpx.codes.NOT_FOUND


def test_devices_of_others_cannot_be_revoked(
    admin: httpx.Client, member: httpx.Client
) -> None:
    code = admin.post("/api/v1/devices/pairings").json()["code"]
    device = _pair(admin, code).json()["device"]

    response = member.delete(f"/api/v1/devices/{device['id']}")

    assert response.json()["code"] == "device_not_found"
    assert len(admin.get("/api/v1/devices").json()) == 1
