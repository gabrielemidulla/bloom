"""Dependencies of the endpoints: the database, the caller, shared services.

A caller is a user, by session cookie or `Authorization: Bearer` token (a
browser session or a paired device), or a module process, by the token core
gave it.
"""

import datetime
import http
from typing import Annotated

import fastapi
import httpx
import sqlalchemy
from sqlalchemy import orm

from app import config
from app import db
from app import events
from app import models
from app import problems
from app import registry
from app import security
from app import supervisor

COOKIE_NAME = "bloom_session"
SESSION_TTL = datetime.timedelta(days=30)
# How stale `last_used_at` may get, so that requests rarely write.
_TOUCH_INTERVAL = datetime.timedelta(hours=1)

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
        session.delete(user_session)
        session.commit()
        return None
    if now - user_session.last_used_at > _TOUCH_INTERVAL:
        user_session.last_used_at = now
        session.commit()
    return user_session


def get_session(request: fastapi.Request, session: DbSession) -> models.Session:
    """Returns the caller's user session.

    Raises:
        problems.ApiError: The caller is not signed in.
    """
    user_session = find_session(request, session)
    if user_session is None:
        raise not_signed_in()
    return user_session


CurrentSession = Annotated[models.Session, fastapi.Depends(get_session)]


def get_user(user_session: CurrentSession) -> models.User:
    """Returns the signed-in user."""
    return user_session.user


CurrentUser = Annotated[models.User, fastapi.Depends(get_user)]


def require_admin(user: CurrentUser) -> models.User:
    """Returns the signed-in user, who must be an admin.

    Raises:
        problems.ApiError: The user is not an admin.
    """
    if user.role != models.Role.ADMIN:
        raise problems.ApiError(
            http.HTTPStatus.FORBIDDEN,
            "admin_required",
            "Only an admin can do this. Ask an admin of this Bloom.",
        )
    return user


AdminUser = Annotated[models.User, fastapi.Depends(require_admin)]


def get_calling_module(request: fastapi.Request, supervisor: Supervisor) -> str:
    """Returns the id of the module process making the request.

    Raises:
        problems.ApiError: The request has no valid module token.
    """
    token = bearer_token(request)
    module_id = supervisor.module_for_token(token) if token else None
    if module_id is None:
        raise problems.ApiError(
            http.HTTPStatus.UNAUTHORIZED,
            "module_token_required",
            "Only a running module can call this, with the token in its "
            "BLOOM_MODULE_TOKEN environment variable.",
        )
    return module_id


CallingModule = Annotated[str, fastapi.Depends(get_calling_module)]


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
        device_name=device_name,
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
