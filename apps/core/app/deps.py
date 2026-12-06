"""Dependencies of the endpoints: the database, the caller, shared services.

A caller is a user, by session cookie or `Authorization: Bearer` token (a
browser session, a paired device or a personal access token), or a module
process, by the token core gave it.
"""

import datetime
import http
from typing import Annotated, Any
import urllib.parse

import fastapi
import httpx
import sqlalchemy
from sqlalchemy import orm

from app import config
from app import db
from app import events
from app import models
from app import permissions
from app import problems
from app import registry
from app import security
from app import supervisor

COOKIE_NAME = "bloom_session"
# The ASGI scope key with which core calls one of its own routes as a user
# (a tool call): the id of the session to act in. Only core can set it; it
# never comes from the network.
ACTING_SESSION = "bloom.acting_session"
# The ASGI scope key with the user id of the process at the other end of a
# request on core's Unix socket (see app/serve.py); never from the network.
PEER_UID = "bloom.peer_uid"
SESSION_TTL = datetime.timedelta(days=30)
# How stale `last_used_at` may get, so that requests rarely write. People
# read it for tokens, so theirs stays fresher.
_TOUCH_INTERVAL = datetime.timedelta(hours=1)
_TOKEN_TOUCH_INTERVAL = datetime.timedelta(minutes=1)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Closed when the endpoint returns, so that streaming responses do not hold a
# database connection while they stream.
DbSession = Annotated[
    orm.Session, fastapi.Depends(db.get_session, scope="function")
]
Settings = Annotated[config.Settings, fastapi.Depends(config.get_settings)]


def _supervisor(
    connection: fastapi.requests.HTTPConnection,
) -> supervisor.Supervisor:
    return connection.app.state.supervisor


def _registry(connection: fastapi.requests.HTTPConnection) -> registry.Registry:
    return connection.app.state.registry


def _broker(connection: fastapi.requests.HTTPConnection) -> events.Broker:
    return connection.app.state.broker


def _models_client(
    connection: fastapi.requests.HTTPConnection,
) -> httpx.AsyncClient:
    return connection.app.state.models_client


Supervisor = Annotated[supervisor.Supervisor, fastapi.Depends(_supervisor)]
Registry = Annotated[registry.Registry, fastapi.Depends(_registry)]
Broker = Annotated[events.Broker, fastapi.Depends(_broker)]
ModelsClient = Annotated[httpx.AsyncClient, fastapi.Depends(_models_client)]


def bearer_token(request: fastapi.Request) -> str | None:
    """Returns the bearer token of a request, if it has one."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        return token.strip()
    return None


def not_signed_in() -> problems.ApiError:
    """Returns the error for a caller who is not signed in."""
    return problems.ApiError(
        http.HTTPStatus.UNAUTHORIZED,
        "not_authenticated",
        "You are not signed in, or your session has ended. Sign in again.",
    )


def find_session(
    request: fastapi.requests.HTTPConnection, session: orm.Session
) -> models.Session | None:
    """Finds the user session a request presents, if it is valid.

    Args:
        request: The request, with a bearer token or a session cookie.
        session: The database session.

    Returns:
        The user session, or None.
    """
    acting = request.scope.get(ACTING_SESSION)
    if acting is not None:
        user_session = session.get(models.Session, acting)
    else:
        token = bearer_token(request) or request.cookies.get(COOKIE_NAME)
        if not token:
            return None
        user_session = session.scalar(
            sqlalchemy.select(models.Session).where(
                models.Session.token_hash == security.hash_token(token)
            )
        )
    if user_session is None:
        return None
    now = datetime.datetime.now(datetime.UTC)
    if user_session.expires_at is not None and user_session.expires_at < now:
        # A token stays listed, expired, until its owner removes it.
        if user_session.kind != "token":
            session.delete(user_session)
            session.commit()
        return None
    interval = (
        _TOKEN_TOUCH_INTERVAL
        if user_session.kind == "token"
        else _TOUCH_INTERVAL
    )
    last = user_session.last_used_at
    if last is None or now - last > interval:
        user_session.last_used_at = now
        session.commit()
    return user_session


def read_only_token() -> problems.ApiError:
    """Returns the error for a change asked with a read-only token."""
    return problems.ApiError(
        http.HTTPStatus.FORBIDDEN,
        "token_read_only",
        "This access token may only read. To let it change things, create "
        "a token with write access in Bloom, under Settings, Access tokens.",
    )


def get_session(request: fastapi.Request, session: DbSession) -> models.Session:
    """Returns the caller's user session.

    A personal access token without `allow_write` may only read: it is
    refused anything but GET. Core's own calls of its routes for a tool
    (`ACTING_SESSION`) were decided by the tool gateway already.

    Raises:
        problems.ApiError: The caller is not signed in, or a read-only
            token asks for a change.
    """
    user_session = find_session(request, session)
    if user_session is None:
        raise not_signed_in()
    if (
        not user_session.allow_write
        and request.method not in SAFE_METHODS
        and ACTING_SESSION not in request.scope
    ):
        raise read_only_token()
    return user_session


CurrentSession = Annotated[models.Session, fastapi.Depends(get_session)]


def get_signed_in_session(user_session: CurrentSession) -> models.Session:
    """Returns the caller's session, which must not be an access token.

    For what only the person themself may do, in the dashboard or the app:
    passwords, access tokens, pairing, roles, invitations, agent grants and
    approving the assistant's calls.

    Raises:
        problems.ApiError: The caller uses a personal access token.
    """
    if user_session.kind == "token":
        raise problems.ApiError(
            http.HTTPStatus.FORBIDDEN,
            "token_not_allowed",
            "A personal access token cannot do this. Sign in to Bloom and "
            "do it there.",
        )
    return user_session


SignedInSession = Annotated[
    models.Session, fastapi.Depends(get_signed_in_session)
]
# For a route's `dependencies`, when it needs no session itself.
NOT_A_TOKEN = fastapi.Depends(get_signed_in_session)


def get_user(user_session: CurrentSession) -> models.User:
    """Returns the signed-in user."""
    return user_session.user


CurrentUser = Annotated[models.User, fastapi.Depends(get_user)]


def permissions_of(role: models.Role) -> frozenset[str]:
    """Returns what a role allows; built-in roles are defined in code."""
    return frozenset(permissions.BUILTIN.get(role.id, role.permissions))


def can_open(role: models.Role, module_id: str) -> bool:
    """Says whether a role's users may open a module.

    Managing modules includes opening every one of them.
    """
    if "modules:manage" in permissions_of(role):
        return True
    if "modules:use" not in permissions_of(role):
        return False
    return role.modules == permissions.ALL_MODULES or module_id in role.modules


def forbidden(permission: str) -> problems.ApiError:
    """Returns the error for a user whose role lacks a permission."""
    return problems.ApiError(
        http.HTTPStatus.FORBIDDEN,
        "permission_denied",
        f"Your role does not allow this (it needs {permission!r}). Ask "
        "someone who manages people on this Bloom.",
    )


class Require:
    """A dependency that admits users whose role has a permission.

    Core reads it back from each route to document who may call it
    (`x-bloom-permission`) and to name the permission of a core tool.

    Attributes:
        permission: The permission, e.g. `modules:manage`.
    """

    def __init__(self, permission: str) -> None:
        assert permission in permissions.NAMES, permission
        self.permission = permission

    def __call__(self, user: CurrentUser) -> models.User:
        """Returns the signed-in user, who must have the permission.

        Raises:
            problems.ApiError: The user's role lacks it.
        """
        if self.permission not in permissions_of(user.role):
            raise forbidden(self.permission)
        return user


def require(permission: str) -> Any:
    """Declares that an endpoint needs a permission.

        def list_users(
            _: Annotated[models.User, deps.require("users:manage")],
        ) -> ...

    Args:
        permission: The permission, from `permissions.CATALOG`.

    Returns:
        The dependency, which yields the signed-in user.
    """
    return fastapi.Depends(Require(permission))


def tool(risk: str, about: str) -> dict[str, Any]:
    """Offers a route as a tool, `core.<operation id>`: its `openapi_extra`.

    Never offer routes that sign in or out, handle passwords, tokens,
    pairing or secrets, or change roles or agent grants.

    Args:
        risk: `read`, `write` or `destructive`; destructive tools always
            ask the user before the assistant may run them.
        about: What it lets the assistant do, in one sentence, for people
            (the route's docstring is for the model).

    Returns:
        The OpenAPI extension that marks the route.
    """
    assert risk in ("read", "write", "destructive"), risk
    assert about.endswith("."), about
    return {"x-bloom-tool": {"risk": risk, "about": about}}


def calling_module(
    request: fastapi.Request, module_supervisor: supervisor.Supervisor
) -> str | None:
    """Returns the module whose token a request carries, if it is valid.

    Sandboxed, a token is valid only on core's Unix socket, from its own
    module's user.
    """
    token = bearer_token(request)
    if not token:
        return None
    return module_supervisor.module_for_token(
        token, request.scope.get(PEER_UID)
    )


def get_calling_module(request: fastapi.Request, supervisor: Supervisor) -> str:
    """Returns the id of the module process making the request.

    Raises:
        problems.ApiError: The request has no valid module token.
    """
    module_id = calling_module(request, supervisor)
    if module_id is None:
        raise problems.ApiError(
            http.HTTPStatus.UNAUTHORIZED,
            "module_token_required",
            "Only a running module can call this, with the token in its "
            "BLOOM_MODULE_TOKEN environment variable.",
        )
    return module_id


CallingModule = Annotated[str, fastapi.Depends(get_calling_module)]


def identity_headers(user: models.User) -> dict[str, str]:
    """Returns the headers that tell a module who it serves.

    The name and email are percent-encoded UTF-8, since headers are ASCII.
    Only core can reach a module's socket, so the module trusts them.
    """
    return {
        "x-bloom-user-id": str(user.id),
        "x-bloom-user-name": urllib.parse.quote(user.name),
        "x-bloom-user-email": urllib.parse.quote(user.email),
        "x-bloom-user-role": user.role.name,
    }


def create_session(
    session: orm.Session, user: models.User, device_name: str | None = None
) -> tuple[str, models.Session]:
    """Signs a user in, on a browser or, with a device name, a device.

    Args:
        session: The database session; the caller commits.
        user: The user.
        device_name: The name of the paired device, if it is one.

    Returns:
        The new token, which is not stored, and the session.
    """
    token = security.new_token()
    now = datetime.datetime.now(datetime.UTC)
    user_session = models.Session(
        user=user,
        token_hash=security.hash_token(token),
        kind="device" if device_name else "browser",
        name=device_name,
        allow_write=True,
        last_used_at=now,
        expires_at=None if device_name else now + SESSION_TTL,
    )
    session.add(user_session)
    return token, user_session


def set_session_cookie(
    request: fastapi.Request, response: fastapi.Response, token: str
) -> None:
    """Sends the session cookie of a browser that just signed in."""
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
