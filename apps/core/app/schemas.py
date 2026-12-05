"""Request and response bodies of the API."""

import datetime
from typing import Annotated

import pydantic

from app import models

TodoText = Annotated[
    str,
    pydantic.StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=models.TODO_TEXT_MAX_LENGTH,
    ),
]


class TodoIn(pydantic.BaseModel):
    """Body used to create or edit a to-do."""

    text: TodoText


class Todo(pydantic.BaseModel):
    """A to-do as returned by the API."""

    model_config = pydantic.ConfigDict(from_attributes=True)

    id: int
    text: str
    created_at: datetime.datetime
