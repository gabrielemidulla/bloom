"""Roles and the permissions they are made of."""

import http
from typing import Annotated
import uuid

import fastapi
import sqlalchemy
from sqlalchemy import orm

from app import deps
from app import models
from app import permissions
from app import problems
from app import schemas
from app.api.v1 import people

router = fastapi.APIRouter(tags=["roles"])

PeopleManager = Annotated[models.User, deps.require("users:manage")]


def _view(session: orm.Session, role: models.Role) -> schemas.Role:
    users = session.scalar(
        sqlalchemy.select(sqlalchemy.func.count()).where(
            models.User.role_id == role.id
        )
    )
    return schemas.Role(
        id=role.id,
        name=role.name,
        builtin=role.builtin,
        permissions=sorted(deps.permissions_of(role)),
        modules=role.modules,
        users=users or 0,
    )


def _ensure_name_free(
    session: orm.Session, name: str, role_id: uuid.UUID | None = None
) -> None:
    taken = session.scalar(
        sqlalchemy.select(models.Role.id).where(
            sqlalchemy.func.lower(models.Role.name) == name.lower(),
            models.Role.id != role_id,
        )
    )
    if taken:
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "role_name_taken",
            f"A role named {name!r} already exists. Choose another name.",
        )


def _editable(session: orm.Session, role_id: uuid.UUID) -> models.Role:
    role = people.get_role(session, role_id)
    if role.builtin:
        raise problems.ApiError(
            http.HTTPStatus.CONFLICT,
            "builtin_role",
            f"The {role.name!r} role ships with Bloom and cannot be changed. "
            "Create a role of your own instead.",
        )
    return role


@router.get("/permissions")
def list_permissions(_: deps.CurrentUser) -> list[schemas.Permission]:
    """Lists every permission a role can have, to show in a role editor."""
    return [
        schemas.Permission(
            name=permission.name,
            title=permission.title,
            description=permission.description,
        )
        for permission in permissions.CATALOG
    ]


@router.get("/roles")
def list_roles(_: PeopleManager, session: deps.DbSession) -> list[schemas.Role]:
    """Lists the roles, built-in ones first."""
    roles = session.scalars(
        sqlalchemy.select(models.Role).order_by(
            models.Role.builtin.desc(), models.Role.name
        )
    )
    return [_view(session, role) for role in roles]


@router.post(
    "/roles",
    status_code=http.HTTPStatus.CREATED,
    dependencies=[deps.NOT_A_TOKEN],
)
def create_role(
    body: schemas.RoleCreate, _: PeopleManager, session: deps.DbSession
) -> schemas.Role:
    """Creates a role."""
    _ensure_name_free(session, body.name)
    role = models.Role(
        name=body.name,
        builtin=False,
        permissions=sorted(set(body.permissions)),
        modules=body.modules,
    )
    session.add(role)
    session.commit()
    return _view(session, role)


@router.patch("/roles/{role_id}", dependencies=[deps.NOT_A_TOKEN])
def update_role(
    role_id: uuid.UUID,
    body: schemas.RoleUpdate,
    _: PeopleManager,
    session: deps.DbSession,
) -> schemas.Role:
    """Renames a role or changes what it allows; its users get it at once."""
    role = _editable(session, role_id)
    if body.name is not None:
        _ensure_name_free(session, body.name, role.id)
        role.name = body.name
    if body.permissions is not None:
        role.permissions = sorted(set(body.permissions))
    if body.modules is not None:
        role.modules = body.modules
    session.commit()
    return _view(session, role)


@router.delete(
    "/roles/{role_id}",
    status_code=http.HTTPStatus.NO_CONTENT,
    dependencies=[deps.NOT_A_TOKEN],
)
def delete_role(
    role_id: uuid.UUID, _: PeopleManager, session: deps.DbSession
) -> None:
    """Deletes a role that no user or pending invitation has."""
    role = _editable(session, role_id)
    for model, what in (
        (models.User, "people have"),
        (models.Invitation, "pending invitations give"),
    ):
        if session.scalar(
            sqlalchemy.select(sqlalchemy.func.count()).where(
                model.role_id == role.id
            )
        ):
            raise problems.ApiError(
                http.HTTPStatus.CONFLICT,
                "role_in_use",
                f"Some {what} the {role.name!r} role. Give them another "
                "role first.",
            )
    session.delete(role)
    session.commit()
