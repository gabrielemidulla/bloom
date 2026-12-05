"""Who is calling: the user core vouches for in `X-Bloom-User-*` headers."""

import dataclasses
import http
from typing import Annotated
import urllib.parse

import fastapi


@dataclasses.dataclass(frozen=True)
class UserInfo:
    """The signed-in user a request is made for.

    Attributes:
        id: Stable id; key per-user data by it.
        name: Display name.
        email: Email address.
        role: The name of their role: `admin`, `member` or one an admin
            made.
        delegation: The token with which the module may call tools for
            this user while serving their request; empty unless the
            module has the `tools` permission. Keep it out of logs.
    """

    id: str
    name: str
    email: str
    role: str
    delegation: str = dataclasses.field(default="", repr=False)

    @property
    def is_admin(self) -> bool:
        """Whether the user is an admin of this Bloom."""
        return self.role == "admin"


def current_user(request: fastapi.Request) -> UserInfo:
    """Returns the user of a request, from the headers core adds.

    Only core can reach a module's socket, so the headers are trusted.

    Raises:
        fastapi.HTTPException: The request did not come through core.
    """
    headers = request.headers
    user_id = headers.get("x-bloom-user-id")
    if not user_id:
        raise fastapi.HTTPException(
            http.HTTPStatus.UNAUTHORIZED,
            "No Bloom user: call this module through Bloom core, or run it "
            "with `bloom-module dev`.",
        )
    return UserInfo(
        id=user_id,
        name=urllib.parse.unquote(headers.get("x-bloom-user-name", "")),
        email=urllib.parse.unquote(headers.get("x-bloom-user-email", "")),
        role=headers.get("x-bloom-user-role", "member"),
        delegation=headers.get("x-bloom-delegation", ""),
    )


User = Annotated[UserInfo, fastapi.Depends(current_user)]
"""The calling user, as an endpoint parameter: `user: bloom_sdk.User`."""
