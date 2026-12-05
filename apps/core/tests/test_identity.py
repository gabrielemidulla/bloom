"""Tests of setup, signing in and out, and profiles."""

import concurrent.futures

import httpx
import pytest

from app import config
from tests import conftest

_ADA = {"name": "Ada", "email": "Ada@Example.com", "password": "long enough"}


def test_setup_status_before_and_after_setup(client: httpx.Client) -> None:
    before = client.get("/api/v1/setup/status").json()
    conftest.sign_up_admin(client)
    after = client.get("/api/v1/setup/status").json()

    assert before == {"needs_setup": True, "requires_token": False}
    assert after["needs_setup"] is False


def test_setup_creates_signed_in_admin(client: httpx.Client) -> None:
    response = client.post("/api/v1/setup", json=_ADA)

    assert response.status_code == httpx.codes.CREATED
    assert response.json()["role"] == "admin"
    assert response.json()["email"] == "ada@example.com"
    assert "httponly" in response.headers["set-cookie"].lower()
    assert client.get("/api/v1/auth/me").json()["name"] == "Ada"


def test_setup_accepts_home_network_email(client: httpx.Client) -> None:
    response = client.post(
        "/api/v1/setup", json={**_ADA, "email": " Ada@Home.LAN "}
    )

    assert response.status_code == httpx.codes.CREATED
    assert response.json()["email"] == "ada@home.lan"


def test_setup_rejects_email_without_domain(client: httpx.Client) -> None:
    response = client.post("/api/v1/setup", json={**_ADA, "email": "ada"})

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY


def test_setup_works_once_even_when_racing(client: httpx.Client) -> None:
    def attempt(index: int) -> int:
        body = {**_ADA, "email": f"admin{index}@example.com"}
        with httpx.Client(base_url=conftest.CORE_URL) as racer:
            return racer.post("/api/v1/setup", json=body).status_code

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        codes = sorted(pool.map(attempt, range(8)))

    assert codes == [201] + [409] * 7


def test_setup_requires_configured_token(
    client: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config.get_settings(), "setup_token", "s3cret")

    wrong = client.post("/api/v1/setup", json={**_ADA, "setup_token": "no"})
    right = client.post("/api/v1/setup", json={**_ADA, "setup_token": "s3cret"})

    assert wrong.status_code == httpx.codes.FORBIDDEN
    assert wrong.json()["code"] == "invalid_setup_token"
    assert wrong.headers["content-type"] == "application/problem+json"
    assert right.status_code == httpx.codes.CREATED


def test_setup_rejects_short_password(client: httpx.Client) -> None:
    response = client.post("/api/v1/setup", json={**_ADA, "password": "short"})

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "validation_failed"
    assert response.json()["errors"][0]["loc"] == ["body", "password"]


def test_login_and_logout(admin: httpx.Client, client: httpx.Client) -> None:
    with httpx.Client(base_url=conftest.CORE_URL) as browser:
        login = browser.post(
            "/api/v1/auth/login",
            json={"email": "ADA@example.com", "password": conftest.PASSWORD},
        )
        me = browser.get("/api/v1/auth/me")
        logout = browser.post("/api/v1/auth/logout")
        after = browser.get("/api/v1/auth/me")

    assert login.status_code == httpx.codes.OK
    assert me.json()["email"] == "ada@example.com"
    assert logout.status_code == httpx.codes.NO_CONTENT
    assert after.status_code == httpx.codes.UNAUTHORIZED
    assert after.json()["code"] == "not_authenticated"


def test_login_rejects_wrong_password(admin: httpx.Client) -> None:
    with httpx.Client(base_url=conftest.CORE_URL) as browser:
        response = browser.post(
            "/api/v1/auth/login",
            json={"email": "ada@example.com", "password": "wrong password"},
        )

    assert response.status_code == httpx.codes.UNAUTHORIZED
    assert response.json()["code"] == "invalid_credentials"


def test_login_is_limited_after_repeated_failures(
    admin: httpx.Client,
) -> None:
    body = {"email": "ada@example.com", "password": "wrong password"}
    with httpx.Client(base_url=conftest.CORE_URL) as browser:
        codes = [
            browser.post("/api/v1/auth/login", json=body).status_code
            for _ in range(11)
        ]
        right = browser.post(
            "/api/v1/auth/login",
            json={**body, "password": conftest.PASSWORD},
        )

    assert codes == [401] * 10 + [429]
    assert right.status_code == httpx.codes.TOO_MANY_REQUESTS
    assert int(right.headers["retry-after"]) > 0


def test_update_me_changes_name_and_email(admin: httpx.Client) -> None:
    response = admin.patch(
        "/api/v1/auth/me", json={"name": " Ada L. ", "email": "a@x.org"}
    )

    assert response.json()["name"] == "Ada L."
    assert response.json()["email"] == "a@x.org"


def test_update_me_rejects_taken_email(
    admin: httpx.Client, member: httpx.Client
) -> None:
    response = member.patch(
        "/api/v1/auth/me", json={"email": "ada@example.com"}
    )

    assert response.status_code == httpx.codes.CONFLICT
    assert response.json()["code"] == "email_taken"


def test_change_password_signs_out_other_browsers(
    admin: httpx.Client,
) -> None:
    with httpx.Client(base_url=conftest.CORE_URL) as other:
        other.post(
            "/api/v1/auth/login",
            json={"email": "ada@example.com", "password": conftest.PASSWORD},
        )
        wrong = admin.post(
            "/api/v1/auth/password",
            json={"current_password": "nope", "new_password": "new password"},
        )
        right = admin.post(
            "/api/v1/auth/password",
            json={
                "current_password": conftest.PASSWORD,
                "new_password": "new password",
            },
        )
        other_me = other.get("/api/v1/auth/me")

    assert wrong.status_code == httpx.codes.FORBIDDEN
    assert right.status_code == httpx.codes.NO_CONTENT
    assert admin.get("/api/v1/auth/me").status_code == httpx.codes.OK
    assert other_me.status_code == httpx.codes.UNAUTHORIZED


def test_unknown_api_path_is_a_problem(client: httpx.Client) -> None:
    response = client.get("/api/v1/nothing-here")

    assert response.status_code == httpx.codes.NOT_FOUND
    assert response.json()["code"] == "not_found"
