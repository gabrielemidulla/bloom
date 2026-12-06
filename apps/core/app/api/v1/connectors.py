"""Connectors: MCP servers whose tools Bloom offers.

A personal connector is its owner's (`connectors:use`); a shared one is for
everyone and needs `connectors:manage`, which is also needed to reach
addresses on this machine or a private network. The secret is write-only.
"""

import datetime
import http
from typing import Annotated
import uuid

import fastapi
from fastapi import concurrency
import sqlalchemy
from sqlalchemy import orm

from app import config
from app import connectors
from app import deps
from app import models
from app import problems
from app import schemas

router = fastapi.APIRouter(prefix="/connectors", tags=["connectors"])

User = Annotated[models.User, deps.require("connectors:use")]


def _manages(user: models.User) -> bool:
    return "connectors:manage" in deps.permissions_of(user.role)


def _view(connector: models.Connector) -> schemas.Connector:
    return schemas.Connector(
        id=connector.id,
        name=connector.name,
        url=connector.url,
        shared=connector.owner_user_id is None,
        owner_id=connector.owner_user_id,
        has_secret=connector.secret_encrypted is not None,
        enabled=connector.enabled,
        tools=[
            schemas.ConnectorTool(
                name=tool["name"],
                title=tool.get("title") or tool["name"],
                description=tool.get("description") or "",
                read=tool["name"] in connector.read_tools,
            )
            for tool in connector.tools
        ],
        status="error" if connector.last_error else "ok",
        error=connector.last_error,
        refreshed_at=connector.refreshed_at,
    )


def _get(
    session: orm.Session, connector_id: uuid.UUID, user: models.User
) -> models.Connector:
    """Returns a connector the user may change.

    Raises:
        problems.ApiError: There is none, or it is not theirs to change.
    """
    connector = session.get(models.Connector, connector_id)
    if connector is None or (
        connector.owner_user_id != user.id and not _manages(user)
    ):
        raise problems.ApiError(
            http.HTTPStatus.NOT_FOUND,
            "connector_not_found",
            "This connector does not exist, or it is not yours to change.",
        )
    return connector


def _secret(
    settings: config.Settings, connector: models.Connector
) -> str | None:
    if connector.secret_encrypted is None:
        return None
    return connectors.decrypt(settings.secret_key, connector.secret_encrypted)


async def _refresh(
    session: orm.Session,
    settings: config.Settings,
    connector: models.Connector,
    user: models.User,
    saving: bool = False,
) -> None:
    """Lists the connector's tools again; a failure is kept as its status.

    Args:
        session: The session that saves it.
        settings: Core's settings, for the secret's key.
        connector: The connector.
        user: Who asks.
        saving: The caller is saving a URL or secret: one whose server
            rejects the secret is not saved, since only they can fix it.

    Raises:
        problems.ApiError: Saving, and the server rejected the secret.
    """
    try:
        listed = await connectors.list_tools(
            connector.url,
            _secret(settings, connector),
            connector.owner_user_id is None or _manages(user),
        )
    except connectors.ConnectorError as e:
        if saving and e.rejected:
            await concurrency.run_in_threadpool(session.rollback)
            raise problems.ApiError(
                http.HTTPStatus.UNPROCESSABLE_CONTENT,
                "connector_secret_rejected",
                str(e),
            ) from e
        connector.last_error = str(e)
    else:
        connector.tools, connector.last_error = listed, None
        names = {tool["name"] for tool in listed}
        connector.read_tools = [
            name for name in connector.read_tools if name in names
        ]
    connector.refreshed_at = datetime.datetime.now(datetime.UTC)
    await concurrency.run_in_threadpool(session.commit)


async def _check(url: str, user: models.User) -> None:
    try:
        await connectors.check_address(url, _manages(user))
    except connectors.ConnectorError as e:
        raise problems.ApiError(
            http.HTTPStatus.UNPROCESSABLE_CONTENT, "connector_address", str(e)
        ) from e


@router.get(
    "",
    openapi_extra=deps.tool(
        "read", "Looks at the apps and services connected to Bloom."
    ),
)
def list_connectors(
    user: User, session: deps.DbSession
) -> list[schemas.Connector]:
    """Lists your connectors and the shared ones; managers see all."""
    query = sqlalchemy.select(models.Connector).order_by(models.Connector.name)
    if not _manages(user):
        query = query.where(
            sqlalchemy.or_(
                models.Connector.owner_user_id.is_(None),
                models.Connector.owner_user_id == user.id,
            )
        )
    return [_view(connector) for connector in session.scalars(query)]


@router.post("", status_code=http.HTTPStatus.CREATED)
async def create_connector(
    body: schemas.ConnectorCreate,
    user: User,
    session: deps.DbSession,
    settings: deps.Settings,
) -> schemas.Connector:
    """Adds a connector and lists its tools.

    It is added even if its server cannot be reached; `status` and
    `error` say why, and `POST /connectors/{id}/refresh` tries again. If
    the server rejects the secret (401 or 403), it is not added
    (`connector_secret_rejected`).
    """
    if body.shared and not _manages(user):
        raise deps.forbidden("connectors:manage")
    await _check(body.url, user)
    taken = await concurrency.run_in_threadpool(
        session.scalar,
        sqlalchemy.select(models.Connector.id).where(
            models.Connector.name == body.name
        ),
    )
    if taken:
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "connector_name_taken",
            f"A connector named {body.name!r} already exists. Choose another "
            "name.",
        )
    connector = models.Connector(
        owner_user_id=None if body.shared else user.id,
        name=body.name,
        url=body.url,
        secret_encrypted=connectors.encrypt(settings.secret_key, body.secret)
        if body.secret
        else None,
        enabled=True,
        tools=[],
        read_tools=[],
    )
    session.add(connector)
    await _refresh(session, settings, connector, user, saving=True)
    return _view(connector)


@router.patch("/{connector_id}")
async def update_connector(
    connector_id: uuid.UUID,
    body: schemas.ConnectorUpdate,
    user: User,
    session: deps.DbSession,
    settings: deps.Settings,
) -> schemas.Connector:
    """Changes a connector, or marks which of its tools only read.

    A new URL or secret the server rejects (401 or 403) is not saved
    (`connector_secret_rejected`).
    """
    connector = await concurrency.run_in_threadpool(
        _get, session, connector_id, user
    )
    if body.url is not None and body.url != connector.url:
        await _check(body.url, user)
        connector.url = body.url
    if body.secret is not None:
        connector.secret_encrypted = (
            connectors.encrypt(settings.secret_key, body.secret)
            if body.secret
            else None
        )
    if body.enabled is not None:
        connector.enabled = body.enabled
    if body.read_tools is not None:
        names = {tool["name"] for tool in connector.tools}
        unknown = sorted(set(body.read_tools) - names)
        if unknown:
            raise problems.ApiError(
                http.HTTPStatus.UNPROCESSABLE_CONTENT,
                "unknown_tool",
                f"The connector has no tool {unknown[0]!r}. Refresh its "
                "tools first.",
            )
        connector.read_tools = sorted(set(body.read_tools))
    if body.url is not None or body.secret is not None:
        await _refresh(session, settings, connector, user, saving=True)
    else:
        await concurrency.run_in_threadpool(session.commit)
    return _view(connector)


@router.post("/{connector_id}/refresh")
async def refresh_connector(
    connector_id: uuid.UUID,
    user: User,
    session: deps.DbSession,
    settings: deps.Settings,
) -> schemas.Connector:
    """Connects to the server again and lists its tools: a health check.

    `status` and `error` say whether it worked and, if not, why.
    """
    connector = await concurrency.run_in_threadpool(
        _get, session, connector_id, user
    )
    await _refresh(session, settings, connector, user)
    return _view(connector)


@router.delete("/{connector_id}", status_code=http.HTTPStatus.NO_CONTENT)
def delete_connector(
    connector_id: uuid.UUID, user: User, session: deps.DbSession
) -> None:
    """Removes a connector and its secret."""
    session.delete(_get(session, connector_id, user))
    session.commit()
