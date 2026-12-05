"""To-do endpoints of the v1 API."""

from typing import Annotated

import fastapi
import sqlalchemy
from sqlalchemy import orm

from app import db
from app import models
from app import schemas

router = fastapi.APIRouter(prefix="/todos", tags=["todos"])

_Session = Annotated[orm.Session, fastapi.Depends(db.get_session)]
_NOT_FOUND = {fastapi.status.HTTP_404_NOT_FOUND: {"description": "Not found"}}


def _get_todo_or_404(session: orm.Session, todo_id: int) -> models.Todo:
    """Fetches a to-do by id.

    Args:
        session: The database session.
        todo_id: Id of the to-do.

    Returns:
        The to-do.

    Raises:
        fastapi.HTTPException: No to-do has this id.
    """
    todo = session.get(models.Todo, todo_id)
    if todo is None:
        raise fastapi.HTTPException(
            fastapi.status.HTTP_404_NOT_FOUND, "To-do not found."
        )
    return todo


@router.get("")
def list_todos(session: _Session) -> list[schemas.Todo]:
    """Lists every to-do, oldest first."""
    todos = session.scalars(
        sqlalchemy.select(models.Todo).order_by(models.Todo.id)
    )
    return [schemas.Todo.model_validate(todo) for todo in todos]


@router.post("", status_code=fastapi.status.HTTP_201_CREATED)
def create_todo(body: schemas.TodoIn, session: _Session) -> schemas.Todo:
    """Creates a to-do."""
    todo = models.Todo(text=body.text)
    session.add(todo)
    session.commit()
    session.refresh(todo)
    return schemas.Todo.model_validate(todo)


@router.put("/{todo_id}", responses=_NOT_FOUND)
def update_todo(
    todo_id: int, body: schemas.TodoIn, session: _Session
) -> schemas.Todo:
    """Replaces the text of a to-do."""
    todo = _get_todo_or_404(session, todo_id)
    todo.text = body.text
    session.commit()
    return schemas.Todo.model_validate(todo)


@router.delete(
    "/{todo_id}",
    status_code=fastapi.status.HTTP_204_NO_CONTENT,
    responses=_NOT_FOUND,
)
def delete_todo(todo_id: int, session: _Session) -> None:
    """Deletes a to-do."""
    session.delete(_get_todo_or_404(session, todo_id))
    session.commit()
