"""Tests of `bloom_sdk.items`: what a module lists in the dashboard."""

import datetime
import http

from fastapi import testclient
import httpx

import bloom_sdk
from bloom_sdk import items
from tests import conftest

_NOW = datetime.datetime(2026, 12, 5, 9, 30, tzinfo=datetime.UTC)


def _note(number: int) -> items.Item:
    return items.Item(
        id=str(number),
        title=f"Note {number}",
        path=f"/n/{number}",
        updated_at=_NOW,
    )


def test_lists_items_for_the_user_with_their_actions(
    module: bloom_sdk.Module[conftest.Settings],
    client: testclient.TestClient,
) -> None:
    asked = {}

    @module.items.list
    async def notes(
        user: bloom_sdk.UserInfo, q: str, limit: int, cursor: str | None
    ) -> items.Page:
        asked.update(user=user.id, q=q, limit=limit, cursor=cursor)
        return items.Page(items=[_note(1)], next_cursor="2", needs_you=3)

    @module.items.delete
    async def delete_note(user: bloom_sdk.UserInfo, item_id: str) -> None:
        del user, item_id

    page = client.get(
        "/_bloom/items",
        params={"q": "milk", "limit": 5, "cursor": "1"},
        headers=conftest.USER_HEADERS,
    ).json()

    assert asked == {"user": "u-1", "q": "milk", "limit": 5, "cursor": "1"}
    assert page == {
        "items": [
            {
                "id": "1",
                "title": "Note 1",
                "path": "/n/1",
                "updated_at": "2026-12-05T09:30:00Z",
                "snippet": None,
                "state": None,
                "group": None,
            }
        ],
        "next_cursor": "2",
        "needs_you": 3,
        "actions": ["delete"],
    }


def test_renames_and_deletes_through_the_module(
    module: bloom_sdk.Module[conftest.Settings],
    client: testclient.TestClient,
) -> None:
    done: list[tuple[str, ...]] = []

    @module.items.rename
    async def rename_note(
        user: bloom_sdk.UserInfo, item_id: str, title: str
    ) -> None:
        done.append((user.id, item_id, title))

    @module.items.delete
    async def delete_note(user: bloom_sdk.UserInfo, item_id: str) -> None:
        if item_id == "9":
            raise bloom_sdk.ProblemError(404, "note_not_found", "No note 9.")
        done.append((user.id, item_id))

    renamed = client.patch(
        "/_bloom/items/1",
        json={"title": "  Shopping  "},
        headers=conftest.USER_HEADERS,
    )
    deleted = client.delete("/_bloom/items/2", headers=conftest.USER_HEADERS)
    missing = client.delete("/_bloom/items/9", headers=conftest.USER_HEADERS)
    empty = client.patch(
        "/_bloom/items/1", json={"title": " "}, headers=conftest.USER_HEADERS
    )

    assert (
        renamed.status_code == deleted.status_code == http.HTTPStatus.NO_CONTENT
    )
    assert done == [("u-1", "1", "Shopping"), ("u-1", "2")]
    assert missing.json()["code"] == "note_not_found"
    assert empty.status_code == http.HTTPStatus.UNPROCESSABLE_ENTITY


def test_without_handlers_says_what_is_missing(
    client: testclient.TestClient,
) -> None:
    listed = client.get("/_bloom/items", headers=conftest.USER_HEADERS)
    renamed = client.patch(
        "/_bloom/items/1", json={"title": "A"}, headers=conftest.USER_HEADERS
    )

    assert listed.json()["code"] == "no_items"
    assert renamed.status_code == http.HTTPStatus.METHOD_NOT_ALLOWED
    assert "/_bloom/items" not in client.get("/openapi.json").text


def test_changed_tells_core_for_one_user(
    core: conftest.FakeCore,
    module: bloom_sdk.Module[conftest.Settings],
    client: testclient.TestClient,
) -> None:
    core.on(
        "POST",
        "/module/items/changed",
        lambda _: httpx.Response(http.HTTPStatus.NO_CONTENT),
    )

    @module.post("/touch")
    async def touch(user: bloom_sdk.User) -> None:
        await module.items.changed(user.id)

    client.post("/touch", headers=conftest.USER_HEADERS)

    assert conftest.json_body(core.requests[-1]) == {"user_id": "u-1"}
