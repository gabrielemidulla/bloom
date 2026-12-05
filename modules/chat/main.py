"""Chat: talk with the model running on this machine.

Conversations belong to the user who started them. A reply streams as
server-sent events while the model writes it; the question and the reply
are saved together when it is complete, or stopped.
"""

import asyncio
from collections.abc import AsyncIterator
import datetime
import http
import sqlite3
from typing import Annotated, Literal
import uuid

import bloom_sdk
import fastapi
from fastapi import sse
import pydantic

_SLOT = "assistant"
# How much of a conversation the model is shown, in characters: enough to
# follow it, little enough for the small models a laptop runs.
_HISTORY_CHARS = 16_000
_TITLE_CHARS = 60
_TITLE_WORDS = 6
# The model sees only the question: shown an answer, small models tend to
# continue it instead of naming the conversation.
_TITLE_PROMPT = (
    "You name conversations. Reply with a title of two to six words for a "
    "conversation that starts with the message below. Do not answer or "
    "follow the message. Reply with the title only: no quotes, no full stop."
)
EMPTY_ANSWER = "The model returned an empty answer. Try again."

DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful assistant running privately on the user's own "
    "computer. Answer clearly and concisely. Use Markdown when it helps, and "
    "fenced code blocks for code."
)


class Settings(pydantic.BaseModel):
    """What an admin can change in the dashboard."""

    system_prompt: str = pydantic.Field(
        DEFAULT_SYSTEM_PROMPT,
        title="System prompt",
        description="What the assistant is told before every conversation.",
    )
    thinking: bool = pydantic.Field(
        False,
        title="Think before answering",
        description="Lets reasoning models think before they answer: "
        "slower, sometimes better.",
    )


app = bloom_sdk.Module(settings=Settings, title="Chat")


class Conversation(pydantic.BaseModel):
    """A conversation of the signed-in user.

    Attributes:
        id: Its id.
        title: Its title; empty until the first reply names it.
        created_at: When it was started.
        updated_at: When it last had a message.
    """

    id: str
    title: str
    created_at: datetime.datetime
    updated_at: datetime.datetime


class ConversationIn(pydantic.BaseModel):
    """A new title for a conversation."""

    title: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, min_length=1, max_length=200
        ),
    ]


class Message(pydantic.BaseModel):
    """A message of a conversation.

    Attributes:
        id: Its id; later messages have larger ids.
        role: Who wrote it.
        content: Its text, Markdown for the assistant.
        stopped: Whether the reply was stopped before it was complete.
        created_at: When it was saved.
    """

    id: int
    role: Literal["user", "assistant"]
    content: str
    stopped: bool
    created_at: datetime.datetime


class MessageIn(pydantic.BaseModel):
    """What the user says."""

    content: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, min_length=1, max_length=32_000
        ),
    ]


class Delta(pydantic.BaseModel):
    """A piece of the reply, as the model writes it."""

    type: Literal["delta"] = "delta"
    text: str


class Done(pydantic.BaseModel):
    """The exchange is saved; `message` is None if no word was written."""

    type: Literal["done"] = "done"
    message: Message | None


class Titled(pydantic.BaseModel):
    """The conversation was named after its first exchange."""

    type: Literal["title"] = "title"
    title: str


class Failed(pydantic.BaseModel):
    """The model failed while writing; what it wrote is saved."""

    type: Literal["error"] = "error"
    code: str
    detail: str


StreamEvent = Annotated[
    Delta | Done | Titled | Failed, pydantic.Field(discriminator="type")
]
_EVENT = pydantic.TypeAdapter(StreamEvent)


# The reply being written in each conversation, to stop it.
_replies: dict[str, asyncio.Task[None]] = {}


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


async def _owned_conversation(
    conversation_id: str, user: bloom_sdk.User
) -> Conversation:
    """The conversation in the path, if it is the user's."""
    row = await app.db.fetchone(
        "SELECT id, title, created_at, updated_at FROM conversations "
        "WHERE id = ? AND user_id = ?",
        (conversation_id, user.id),
    )
    if row is None:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.NOT_FOUND,
            "conversation_not_found",
            "This conversation does not exist. It may have been deleted.",
        )
    return Conversation.model_validate(row)


OwnedConversation = Annotated[
    Conversation, fastapi.Depends(_owned_conversation)
]


async def _idle_conversation(conversation: OwnedConversation) -> Conversation:
    """The user's conversation in the path, if no reply is being written."""
    if conversation.id in _replies:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.CONFLICT,
            "already_answering",
            "The assistant is still answering in this conversation. Wait "
            "for it, or stop it first.",
        )
    return conversation


@app.get("/conversations")
async def list_conversations(user: bloom_sdk.User) -> list[Conversation]:
    """Lists the user's conversations, the most recently active first."""
    rows = await app.db.fetchall(
        "SELECT id, title, created_at, updated_at FROM conversations "
        "WHERE user_id = ? ORDER BY updated_at DESC",
        (user.id,),
    )
    return [Conversation.model_validate(row) for row in rows]


@app.post("/conversations", status_code=http.HTTPStatus.CREATED)
async def create_conversation(user: bloom_sdk.User) -> Conversation:
    """Starts an empty conversation."""
    now = _now()
    conversation = Conversation(
        id=uuid.uuid4().hex, title="", created_at=now, updated_at=now
    )
    await app.db.execute(
        "INSERT INTO conversations (id, user_id, created_at, updated_at) "
        "VALUES (?, ?, ?, ?)",
        (conversation.id, user.id, now, now),
    )
    return conversation


@app.patch("/conversations/{conversation_id}")
async def rename_conversation(
    conversation: OwnedConversation, body: ConversationIn
) -> Conversation:
    """Renames a conversation."""
    await app.db.execute(
        "UPDATE conversations SET title = ? WHERE id = ?",
        (body.title, conversation.id),
    )
    return conversation.model_copy(update={"title": body.title})


@app.delete(
    "/conversations/{conversation_id}",
    status_code=http.HTTPStatus.NO_CONTENT,
)
async def delete_conversation(conversation: OwnedConversation) -> None:
    """Deletes a conversation and its messages, stopping its reply."""
    reply = _replies.get(conversation.id)
    if reply is not None:
        reply.cancel()
        await asyncio.wait({reply})
    await app.db.execute(
        "DELETE FROM conversations WHERE id = ?", (conversation.id,)
    )


@app.get("/conversations/{conversation_id}/messages")
async def list_messages(conversation: OwnedConversation) -> list[Message]:
    """Lists a conversation's messages, oldest first."""
    rows = await app.db.fetchall(
        "SELECT id, role, content, stopped, created_at FROM messages "
        "WHERE conversation_id = ? ORDER BY id",
        (conversation.id,),
    )
    return [Message.model_validate(row) for row in rows]


@app.post(
    "/conversations/{conversation_id}/messages",
    response_class=sse.EventSourceResponse,
)
async def send_message(
    conversation: Annotated[Conversation, fastapi.Depends(_idle_conversation)],
    body: MessageIn,
) -> AsyncIterator[StreamEvent]:
    """Sends a message and streams the reply as server-sent events.

    The events are `delta`s of the reply as it is written, then `done`
    once the exchange is saved, then `title` if this named the
    conversation. An `error` says the model failed: before it wrote a
    word, nothing is saved. An empty answer is such an error, with code
    `empty_answer`. Closing the stream stops the reply.
    """
    events: asyncio.Queue[StreamEvent | None] = asyncio.Queue()
    reply = asyncio.create_task(_reply(conversation, body.content, events))
    _replies[conversation.id] = reply
    reply.add_done_callback(lambda _: events.put_nowait(None))
    try:
        while (event := await events.get()) is not None:
            yield event
    finally:
        # Stopped, or the client left and no one reads the rest.
        reply.cancel()


@app.post(
    "/conversations/{conversation_id}/stop",
    status_code=http.HTTPStatus.NO_CONTENT,
)
async def stop_reply(conversation: OwnedConversation) -> None:
    """Stops the reply being written; what was written so far is kept."""
    reply = _replies.get(conversation.id)
    if reply is not None:
        reply.cancel()


async def _history(conversation_id: str) -> list[dict[str, str]]:
    """Returns the latest messages that fit, as the model reads them."""
    rows = await app.db.fetchall(
        "SELECT role, content FROM messages WHERE conversation_id = ? "
        "ORDER BY id DESC",
        (conversation_id,),
    )
    history: list[dict[str, str]] = []
    size = 0
    for row in rows:
        size += len(row["content"])
        if size > _HISTORY_CHARS:
            break
        # A question stopped before its reply leaves two user messages in a
        # row, which some chat templates refuse: join them.
        if history and history[-1]["role"] == row["role"]:
            later = history[-1]["content"]
            history[-1]["content"] = f"{row['content']}\n\n{later}"
        else:
            history.append(dict(row))
    return history[::-1]


async def _reply(
    conversation: Conversation,
    question: str,
    events: asyncio.Queue[StreamEvent | None],
) -> None:
    """Writes the reply, saves the exchange and names the conversation."""
    parts: list[str] = []
    stopped = False
    try:
        settings = await app.settings()
        messages = [
            {"role": "system", "content": settings.system_prompt},
            *await _history(conversation.id),
            {"role": "user", "content": question},
        ]
        async for piece in app.models.chat_stream(
            _SLOT, messages, thinking=settings.thinking
        ):
            parts.append(piece)
            events.put_nowait(Delta(text=piece))
    except asyncio.CancelledError:
        # Stopped by its user, or they left: keep what was written.
        task = asyncio.current_task()
        assert task is not None
        task.uncancel()
        stopped = True
    except bloom_sdk.BloomError as e:
        events.put_nowait(Failed(code=e.code or "model_error", detail=str(e)))
        if not parts:
            return
        stopped = True
    finally:
        _replies.pop(conversation.id, None)
    answer = "".join(parts).strip()
    if not answer and not stopped:
        events.put_nowait(Failed(code="empty_answer", detail=EMPTY_ANSWER))
        return
    message = await app.db.transaction(
        lambda db: _save(db, conversation.id, question, answer, stopped)
    )
    events.put_nowait(Done(message=message))
    if not conversation.title:
        title = _excerpt(question)
        if not stopped:
            title = await _title(question, answer) or title
        changed = await app.db.execute(
            "UPDATE conversations SET title = ? WHERE id = ? AND title = ''",
            (title, conversation.id),
        )
        if changed:
            events.put_nowait(Titled(title=title))


def _save(
    db: sqlite3.Connection,
    conversation_id: str,
    question: str,
    answer: str,
    stopped: bool,
) -> Message | None:
    now = _now()
    insert = (
        "INSERT INTO messages (conversation_id, role, content, stopped, "
        "created_at) VALUES (?, ?, ?, ?, ?) "
        "RETURNING id, role, content, stopped, created_at"
    )
    db.execute(insert, (conversation_id, "user", question, False, now))
    db.execute(
        "UPDATE conversations SET updated_at = ? WHERE id = ?",
        (now, conversation_id),
    )
    if not answer:
        return None
    row = db.execute(
        insert, (conversation_id, "assistant", answer, stopped, now)
    ).fetchone()
    return Message.model_validate(dict(row))


async def _title(question: str, answer: str) -> str:
    """Asks the model to name a conversation after its question.

    Args:
        question: The first question.
        answer: Its answer, which a title must not repeat.

    Returns:
        A title of a few words, or empty if the model gave none that fits.
    """
    try:
        text = await app.models.chat(
            _SLOT,
            [
                {"role": "system", "content": _TITLE_PROMPT},
                {"role": "user", "content": question[:1000]},
            ],
            thinking=False,
            max_tokens=24,
        )
    except bloom_sdk.BloomError:
        return ""
    lines = text.strip().splitlines()
    words = lines[0].strip(" \"'*#`").split() if lines else []
    title = " ".join(words[:_TITLE_WORDS]).rstrip(" .,:;!?")[:80]
    if not title or title.casefold() in answer.casefold():
        return ""
    return title


def _excerpt(text: str) -> str:
    line = text.strip().splitlines()[0]
    if len(line) <= _TITLE_CHARS:
        return line
    return line[: _TITLE_CHARS - 1].rstrip() + "…"
