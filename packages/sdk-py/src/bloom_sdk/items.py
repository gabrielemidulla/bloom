"""Items: a module's things that the dashboard lists outside its UI.

A module that declares them in its manifest,

    [tool.bloom.ui]
    items = { label = "Chats", icon = "message-square" }

serves them with `@app.items.list`. The dashboard shows them in its
sidebar, its search and an "All chats" dialog, also when the module's UI
is not open, and opens one at `/m/<module><path>`:

    @app.items.list
    async def chats(
        user: bloom_sdk.User, q: str, limit: int, cursor: str | None
    ) -> items.Page:
        \"\"\"The user's chats matching `q`, newest first.\"\"\"

People may also rename and delete items from the dashboard if the module
lets them:

    @app.items.rename
    async def rename_chat(user: bloom_sdk.User, item_id: str, title: str):
        ...

    @app.items.delete
    async def delete_chat(user: bloom_sdk.User, item_id: str):
        ...

Dashboards refetch the items after either. When items change otherwise (a
new one, a new title or state), tell the user's dashboards:

    await app.items.changed(user.id)
"""

from collections.abc import Awaitable, Callable
import datetime
import http
from typing import Annotated, Any, Literal

import fastapi
import pydantic

from bloom_sdk import core as core_lib
from bloom_sdk import users

State = Literal["working", "needs_you", "unread", "failed"]
"""What an item is waiting for, shown next to it: an agent is working on
it, it needs the user (an approval), it has a result the user has not
seen, or it failed. None when there is nothing to say."""


class Group(pydantic.BaseModel):
    """Who or what an item belongs to, e.g. the agent of a chat.

    Attributes:
        id: Its id.
        name: Its name, for people.
        seed: Seeds the art the dashboard draws for it.
    """

    id: str
    name: str
    seed: str


class Item(pydantic.BaseModel):
    """One of the module's things, as the dashboard lists it.

    Attributes:
        id: Its id within the module.
        title: Its title, one line.
        path: The module's own route that opens it, e.g. `/c/42`.
        updated_at: When it last changed; lists are newest first.
        snippet: A line of its content; when searching, the one that
            matched.
        state: What it is waiting for, if anything.
        group: Who or what it belongs to, if the module has such groups.
    """

    id: str
    title: str
    path: Annotated[str, pydantic.StringConstraints(pattern=r"^/")]
    updated_at: datetime.datetime
    snippet: str | None = None
    state: State | None = None
    group: Group | None = None


class Page(pydantic.BaseModel):
    """Some of the items, and where the next ones start.

    Attributes:
        items: The items, newest first, or best match first when
            searching.
        next_cursor: Pass it as `cursor` for the next page; None at the
            end.
        needs_you: How many of the user's items, on any page and whatever
            was searched for, are `needs_you`: the dashboard counts them
            in its tab's title.
    """

    items: list[Item]
    next_cursor: str | None = None
    needs_you: pydantic.NonNegativeInt = 0


class _Title(pydantic.BaseModel):
    title: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, min_length=1, max_length=200
        ),
    ]


Lister = Callable[..., Awaitable[Page]]
Changer = Callable[..., Awaitable[Any]]

# The most items a dashboard asks for at once.
MAX_LIMIT = 100


class Items:
    """Registers how the module lists, renames and deletes its items."""

    def __init__(self, core: core_lib.Core) -> None:
        self._core = core
        self._list: Lister | None = None
        self._rename: Changer | None = None
        self._delete: Changer | None = None

    def list[F: Lister](self, function: F) -> F:
        """Lists the user's items: `function(user, q=, limit=, cursor=)`.

        `q` is what the user typed, empty for all, and matches titles and
        content; `limit` is at most `MAX_LIMIT`; `cursor` is a page's
        `next_cursor`, or None for the first page.
        """
        self._list = function
        return function

    def rename[F: Changer](self, function: F) -> F:
        """Lets people rename an item: `function(user, item_id, title)`.

        Raise `bloom_sdk.ProblemError` (404) if the user has no such item.
        """
        self._rename = function
        return function

    def delete[F: Changer](self, function: F) -> F:
        """Lets people delete an item: `function(user, item_id)`.

        Raise `bloom_sdk.ProblemError` (404) if the user has no such item.
        """
        self._delete = function
        return function

    async def changed(self, user_id: str | None = None) -> None:
        """Tells dashboards that items changed, so they list them again.

        Args:
            user_id: Tell only this user's dashboards; everyone's if
                omitted.

        Raises:
            bloom_sdk.BloomError: Core refused or is unreachable.
        """
        if not self._core.connected:
            return
        await self._core.request(
            "POST", "/module/items/changed", json={"user_id": user_id}
        )

    def routes(self, app: fastapi.FastAPI) -> None:
        """Serves the items to core at `/_bloom/items`."""

        async def list_items(
            request: fastapi.Request,
            q: str = "",
            limit: Annotated[int, fastapi.Query(ge=1, le=MAX_LIMIT)] = 20,
            cursor: str | None = None,
        ) -> Any:
            if self._list is None:
                return _no_items()
            page = await self._list(
                users.current_user(request), q=q, limit=limit, cursor=cursor
            )
            actions = [
                name
                for name, handler in (
                    ("rename", self._rename),
                    ("delete", self._delete),
                )
                if handler is not None
            ]
            return {**page.model_dump(mode="json"), "actions": actions}

        async def rename_item(
            item_id: str, body: _Title, request: fastapi.Request
        ) -> fastapi.Response:
            if self._rename is None:
                return _not_allowed("renamed")
            await self._rename(users.current_user(request), item_id, body.title)
            return fastapi.Response(status_code=http.HTTPStatus.NO_CONTENT)

        async def delete_item(
            item_id: str, request: fastapi.Request
        ) -> fastapi.Response:
            if self._delete is None:
                return _not_allowed("deleted")
            await self._delete(users.current_user(request), item_id)
            return fastapi.Response(status_code=http.HTTPStatus.NO_CONTENT)

        app.add_api_route("/_bloom/items", list_items, include_in_schema=False)
        app.add_api_route(
            "/_bloom/items/{item_id}",
            rename_item,
            methods=["PATCH"],
            include_in_schema=False,
        )
        app.add_api_route(
            "/_bloom/items/{item_id}",
            delete_item,
            methods=["DELETE"],
            include_in_schema=False,
        )


def _problem(status: int, code: str, detail: str) -> fastapi.Response:
    return fastapi.responses.JSONResponse(
        {"status": status, "code": code, "detail": detail},
        status_code=status,
        media_type="application/problem+json",
    )


def _no_items() -> fastapi.Response:
    return _problem(
        http.HTTPStatus.NOT_FOUND,
        "no_items",
        "This module lists no items: it registers no @app.items.list.",
    )


def _not_allowed(done: str) -> fastapi.Response:
    return _problem(
        http.HTTPStatus.METHOD_NOT_ALLOWED,
        "not_allowed",
        f"This module's items cannot be {done} from the dashboard.",
    )
