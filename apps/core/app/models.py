"""ORM models."""

import datetime

import sqlalchemy
from sqlalchemy import orm

from app import db

TODO_TEXT_MAX_LENGTH = 500


class Todo(db.Base):
    """A single to-do item."""

    __tablename__ = "todos"

    id: orm.Mapped[int] = orm.mapped_column(primary_key=True)
    text: orm.Mapped[str] = orm.mapped_column(
        sqlalchemy.String(TODO_TEXT_MAX_LENGTH)
    )
    created_at: orm.Mapped[datetime.datetime] = orm.mapped_column(
        sqlalchemy.DateTime(timezone=True),
        server_default=sqlalchemy.func.now(),
    )
