"""The assistant: talk with the model running on this machine.

Conversations belong to the user who started them. A reply streams as
server-sent events while the model writes it. The model may call tools on
the user's behalf, within what the user may do and lets the assistant do;
core asks the user before calls that change something. The question, the
reply and the tools it called are saved together when it is complete, or
stopped.

Conversations are the module's items: the dashboard lists, searches,
renames and deletes them in its sidebar, so the UI shows only one at a
time.
"""

import asyncio
from collections.abc import AsyncIterator
import datetime
import http
import json
import re
import sqlite3
import time
from typing import Annotated, Literal
import uuid

import bloom_sdk
from bloom_sdk import agent
from bloom_sdk import items
from bloom_sdk import tools
import fastapi
from fastapi import sse
import pydantic

_SLOT = "assistant"
# Offered on every turn: what people most often ask a home server about.
_PINNED = ("core.list_modules", "core.get_system_info")
# How much of a conversation the model is shown, in characters: enough to
# follow it, little enough for the small models a laptop runs.
_HISTORY_CHARS = 16_000
# A conversation is titled with the start of its first question until the
# model names it.
_TITLE_CHARS = 40
# How long a conversation without a message is kept: it may still get one.
_EMPTY_KEPT = datetime.timedelta(days=1)
_TITLE_WORDS = 6
# The model sees only the question: shown an answer, small models tend to
# continue it instead of naming the conversation. The prompt stays short and
# free of formatting rules, which small models repeat back as the title.
_TITLE_PROMPT = "Name the topic of the user's message in three to six words."
# How much of a message a search result shows, in characters.
_SNIPPET_CHARS = 120
# Markdown, which a one-line snippet shows as plain text: headings go (the
# title says as much), then the marks that start a line (quotes, lists,
# rules) and those inside one.
_HEADINGS = re.compile(r"^\s*#{1,6}\s.*$", re.M)
_BLOCK_MARKS = re.compile(r"^\s*(?:[-*_]{3,}\s*$|(?:>|[-+*]|\d+\.)\s+)", re.M)
_INLINE_MARKS = re.compile(r"\*\*?|`+|~~|\|")
_LINKS = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
EMPTY_ANSWER = "The model returned an empty answer. Try again."

DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful assistant running privately on the user's own "
    "computer. Answer clearly and concisely. Use Markdown when it helps, and "
    "fenced code blocks for code. Use your tools to look things up or act "
    "on Bloom when the user asks; never guess what a tool would return."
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
        description="Whether reasoning models think before they answer "
        "unless people choose otherwise: slower, sometimes better.",
    )


app = bloom_sdk.Module(settings=Settings, title="Assistant")


class Conversation(pydantic.BaseModel):
    """A conversation of the signed-in user.

    Attributes:
        id: Its id.
        title: Its title: the start of its first question until the model
            or its user names it; empty before its first message.
        created_at: When it was started.
        updated_at: When it last had a message.
    """

    id: str
    title: str
    created_at: datetime.datetime
    updated_at: datetime.datetime


class ToolStep(pydantic.BaseModel):
    """A tool the assistant called while writing a reply.

    Attributes:
        id: Core's id of the call.
        name: The tool's name.
        title: The tool's title.
        args: Its arguments, with secret-looking values redacted.
        risk: `read`, `write` or `destructive`.
        status: How it ended; `stopped` if the reply was stopped first.
        summary: The start of its result or error.
        preview: What it made for people to see, e.g. a picture.
    """

    id: str
    name: str
    title: str
    args: dict
    risk: tools.Risk
    status: Literal["ok", "denied", "expired", "error", "stopped"]
    summary: str
    preview: agent.Preview | None = None


class Message(pydantic.BaseModel):
    """A message of a conversation.

    Attributes:
        id: Its id; later messages have larger ids.
        role: Who wrote it.
        content: Its text, Markdown for the assistant.
        stopped: Whether the reply was stopped before it was complete.
        created_at: When it was saved.
        tools: The tools the assistant called for it, in order.
        reasoning: What a reasoning model thought before answering.
        thought_seconds: How long it thought, if it did.
    """

    id: int
    role: Literal["user", "assistant"]
    content: str
    stopped: bool
    created_at: datetime.datetime
    tools: list[ToolStep] = []
    reasoning: str = ""
    thought_seconds: int | None = None


class MessageIn(pydantic.BaseModel):
    """What the user says.

    Attributes:
        content: The message.
        thinking: Whether a reasoning model may think first; the admin's
            setting if omitted.
        replace_last: Ask this instead of the last question: its exchange
            is replaced once the reply is saved. Editing the last question
            and asking it again both do this.
    """

    content: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, min_length=1, max_length=32_000
        ),
    ]
    thinking: bool | None = None
    replace_last: bool = False


class Done(pydantic.BaseModel):
    """The exchange is saved; `message` is None if no word was written."""

    type: Literal["done"] = "done"
    message: Message | None


class Titled(pydantic.BaseModel):
    """The conversation has a new title."""

    type: Literal["title"] = "title"
    title: str


StreamEvent = Annotated[
    agent.Delta
    | agent.Reasoning
    | agent.ToolCall
    | agent.ApprovalRequired
    | agent.ToolResult
    | Done
    | Titled
    | agent.Error,
    pydantic.Field(discriminator="type"),
]
_EVENT = pydantic.TypeAdapter(StreamEvent)


# The reply being written in each conversation, to stop it.
_replies: dict[str, asyncio.Task[None]] = {}
# Conversations whose reply waits for the user to approve a tool call.
_waiting: set[str] = set()
# Conversations whose last question got no answer.
_failed: set[str] = set()


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def _not_found() -> bloom_sdk.ProblemError:
    return bloom_sdk.ProblemError(
        http.HTTPStatus.NOT_FOUND,
        "conversation_not_found",
        "This conversation does not exist. It may have been deleted.",
    )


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
        raise _not_found()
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


@app.post("/conversations", status_code=http.HTTPStatus.CREATED)
async def create_conversation(user: bloom_sdk.User) -> Conversation:
    """Starts an empty conversation.

    It is listed once its first message is sent. The user's conversations
    left empty for a day are deleted.
    """
    now = _now()
    conversation = Conversation(
        id=uuid.uuid4().hex, title="", created_at=now, updated_at=now
    )
    abandoned = datetime.datetime.now(datetime.UTC) - _EMPTY_KEPT

    def create(db: sqlite3.Connection) -> None:
        db.execute(
            "DELETE FROM conversations WHERE user_id = ? AND created_at < ? "
            "AND id NOT IN (SELECT conversation_id FROM messages)",
            (user.id, abandoned.isoformat()),
        )
        db.execute(
            "INSERT INTO conversations (id, user_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (conversation.id, user.id, now, now),
        )

    await app.db.transaction(create)
    return conversation


@app.get("/conversations/{conversation_id}")
async def get_conversation(conversation: OwnedConversation) -> Conversation:
    """Returns one of the user's conversations."""
    return conversation


@app.get("/conversations/{conversation_id}/messages")
async def list_messages(conversation: OwnedConversation) -> list[Message]:
    """Lists a conversation's messages, oldest first, with their tools."""
    rows = await app.db.fetchall(
        "SELECT id, role, content, stopped, created_at, reasoning, "
        "thought_seconds FROM messages WHERE conversation_id = ? ORDER BY id",
        (conversation.id,),
    )
    steps = await app.db.fetchall(
        "SELECT s.message_id, s.call_id AS id, s.name, s.title, s.args, "
        "s.risk, s.status, s.summary, s.preview FROM tool_steps s "
        "JOIN messages m ON m.id = s.message_id "
        "WHERE m.conversation_id = ? ORDER BY s.id",
        (conversation.id,),
    )
    by_message: dict[int, list[ToolStep]] = {}
    for step in steps:
        by_message.setdefault(step["message_id"], []).append(
            ToolStep.model_validate(
                {
                    **step,
                    "args": json.loads(step["args"]),
                    "preview": json.loads(step["preview"] or "null"),
                }
            )
        )
    return [
        Message.model_validate({**row, "tools": by_message.get(row["id"], [])})
        for row in rows
    ]


@app.post(
    "/conversations/{conversation_id}/messages",
    response_class=sse.EventSourceResponse,
)
async def send_message(
    conversation: Annotated[Conversation, fastapi.Depends(_idle_conversation)],
    body: MessageIn,
    user: bloom_sdk.User,
) -> AsyncIterator[StreamEvent]:
    """Sends a message and streams the reply as server-sent events.

    The events are `reasoning` while a reasoning model thinks and `delta`s
    of the reply as it is written; `tool_call`, `approval_required` and
    `tool_result` as the assistant calls tools; then `done` once the
    exchange is saved, then `title` if this named the conversation. An
    `error` says the model failed: if it neither wrote a word nor called a
    tool, nothing is saved. An empty answer is such an error, with code
    `empty_answer`. An `error` with code `tools_unavailable` is only a
    notice: the reply goes on without tools. Closing the stream stops the
    reply.
    """
    events: asyncio.Queue[StreamEvent | None] = asyncio.Queue()
    if not conversation.title:
        conversation = conversation.model_copy(
            update={"title": _excerpt(body.content)}
        )
    await app.db.execute(
        "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
        (conversation.title, _now(), conversation.id),
    )
    reply = asyncio.create_task(_reply(conversation, body, user, events))
    _replies[conversation.id] = reply
    # Normally `_end` does this first; this covers a reply that crashed.
    reply.add_done_callback(lambda _: _replies.pop(conversation.id, None))
    _failed.discard(conversation.id)
    await app.items.changed(user.id)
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


@app.items.list
async def list_chats(
    user: bloom_sdk.UserInfo, q: str, limit: int, cursor: str | None
) -> items.Page:
    """Lists the user's conversations, the most recently active first.

    A conversation is listed once it has a message or a reply is being
    written in it. With `q`, only those whose title or messages have all
    of its words, those with the words in their title first.
    """
    words = q.split()
    patterns = [f"%{_escape(word)}%" for word in words]
    offset = int(cursor) if cursor and cursor.isdigit() else 0
    replying = [*_replies]
    holes = ", ".join("?" * len(replying))
    # Those with more of the words in their title first.
    in_title = "".join("(c.title LIKE ? ESCAPE '\\') + " for _ in words)
    if words:
        in_title += "0 DESC, "
    matches = "".join(
        " AND (c.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM messages "
        "m WHERE m.conversation_id = c.id AND m.content LIKE ? ESCAPE '\\'))"
        for _ in words
    )
    latest = (
        "(SELECT content FROM messages m WHERE m.conversation_id = c.id {}"
        "ORDER BY m.id DESC LIMIT 1)"
    )
    # With a query, the latest message with its first word, if one has it.
    found = latest.format("AND m.content LIKE ? ESCAPE '\\' ")
    snippet = (
        f"coalesce({found}, {latest.format('')})"
        if words
        else latest.format("")
    )
    rows = await app.db.fetchall(
        f"SELECT c.id, c.title, c.updated_at, {snippet} AS snippet "
        "FROM conversations c WHERE c.user_id = ? AND c.title != '' AND "
        "(EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id) "
        f"OR c.id IN ({holes})){matches} "
        f"ORDER BY {in_title}c.updated_at DESC, c.id "
        "LIMIT ? OFFSET ?",
        (
            *patterns[:1],
            user.id,
            *replying,
            *[pattern for pattern in patterns for _ in range(2)],
            *patterns,
            limit + 1,
            offset,
        ),
    )
    return items.Page(
        items=[
            items.Item(
                id=row["id"],
                title=row["title"],
                path=f"/c/{row['id']}",
                updated_at=row["updated_at"],
                # A question alone says no more than the title it gave.
                snippet=None
                if row["snippet"] == row["title"]
                else _snippet(row["snippet"] or "", words),
                state=_state(row["id"]),
            )
            for row in rows[:limit]
        ],
        next_cursor=str(offset + limit) if len(rows) > limit else None,
    )


@app.items.rename
async def rename_chat(
    user: bloom_sdk.UserInfo, item_id: str, title: str
) -> None:
    """Renames one of the user's conversations; it keeps the new title."""
    conversation = await _owned_conversation(item_id, user)
    await app.db.execute(
        "UPDATE conversations SET title = ?, named = 1 WHERE id = ?",
        (title, conversation.id),
    )


@app.items.delete
async def delete_chat(user: bloom_sdk.UserInfo, item_id: str) -> None:
    """Deletes one of the user's conversations, stopping its reply."""
    conversation = await _owned_conversation(item_id, user)
    reply = _replies.get(conversation.id)
    if reply is not None:
        reply.cancel()
        await asyncio.wait({reply})
    await app.db.execute(
        "DELETE FROM conversations WHERE id = ?", (conversation.id,)
    )


def _state(conversation_id: str) -> items.State | None:
    if conversation_id in _waiting:
        return "needs_you"
    if conversation_id in _replies:
        return "working"
    if conversation_id in _failed:
        return "failed"
    return None


def _escape(word: str) -> str:
    return re.sub(r"([\\%_])", r"\\\1", word)


def _snippet(text: str, words: list[str]) -> str | None:
    """A line of a message as plain text, around the first word sought."""
    text = _BLOCK_MARKS.sub("", _HEADINGS.sub("", text))
    text = _LINKS.sub(r"\1", _INLINE_MARKS.sub("", text))
    line = " ".join(text.split())
    if not line:
        return None
    start = line.casefold().find(words[0].casefold()) if words else -1
    if start > _SNIPPET_CHARS // 3:
        line = "…" + line[start - _SNIPPET_CHARS // 4 :].lstrip()
    if len(line) > _SNIPPET_CHARS:
        line = line[: _SNIPPET_CHARS - 1].rstrip() + "…"
    return line


async def _history(
    conversation_id: str, before: int | None
) -> list[dict[str, str]]:
    """Returns the latest messages that fit, as the model reads them.

    Args:
        conversation_id: The conversation.
        before: Only messages before this id, the question being replaced.
    """
    rows = await app.db.fetchall(
        "SELECT role, content FROM messages WHERE conversation_id = ? "
        "AND id < ? ORDER BY id DESC",
        (conversation_id, before or 2**62),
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


class _Draft:
    """What the reply has written and called so far, to save it."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.reasoning: list[str] = []
        self.steps: dict[str, ToolStep] = {}
        self.thinking_since: float | None = None
        self.thought: float = 0

    def track(self, event: agent.Event) -> None:
        if isinstance(event, agent.Reasoning):
            self.reasoning.append(event.text)
            if self.thinking_since is None:
                self.thinking_since = time.monotonic()
            return
        if self.thinking_since is not None:
            self.thought += time.monotonic() - self.thinking_since
            self.thinking_since = None
        match event:
            case agent.Delta():
                self.parts.append(event.text)
            case agent.ToolCall():
                self.steps[event.id] = ToolStep(
                    **event.model_dump(exclude={"type"}),
                    status="stopped",
                    summary="",
                )
            case agent.ToolResult():
                self.steps[event.id] = self.steps[event.id].model_copy(
                    update={
                        "status": event.status,
                        "summary": event.summary,
                        "preview": event.preview,
                    }
                )

    @property
    def empty(self) -> bool:
        return not self.parts and not self.steps


async def _reply(
    conversation: Conversation,
    body: MessageIn,
    user: bloom_sdk.User,
    events: asyncio.Queue[StreamEvent | None],
) -> None:
    """Writes the reply, saves the exchange and names the conversation."""
    draft = _Draft()
    stopped = False
    replaced = None
    if body.replace_last:
        row = await app.db.fetchone(
            "SELECT max(id) AS id FROM messages WHERE conversation_id = ? "
            "AND role = 'user'",
            (conversation.id,),
        )
        replaced = row["id"] if row else None
    try:
        settings = await app.settings()
        assistant = agent.Agent(
            _SLOT,
            settings.system_prompt,
            _PINNED,
            app=app,
            thinking=settings.thinking
            if body.thinking is None
            else body.thinking,
        )
        messages = [
            *await _history(conversation.id, replaced),
            {"role": "user", "content": body.content},
        ]
        async for event in assistant.run(messages, user):
            if isinstance(event, agent.Done):
                continue
            if isinstance(event, agent.Error):
                if event.code != "tools_unavailable":
                    raise bloom_sdk.BloomError(event.detail, code=event.code)
            else:
                draft.track(event)
            events.put_nowait(event)
            await _note_waiting(conversation.id, event, user)
    except asyncio.CancelledError:
        # Stopped by its user, or they left: keep what was written.
        task = asyncio.current_task()
        assert task is not None
        task.uncancel()
        stopped = True
    except bloom_sdk.BloomError as e:
        events.put_nowait(
            agent.Error(code=e.code or "model_error", detail=str(e))
        )
        if draft.empty:
            await _end(conversation.id, user, failed=True)
            return
        stopped = True
    finally:
        _waiting.discard(conversation.id)
    answer = "".join(draft.parts).strip()
    if not answer and not draft.steps and not stopped:
        events.put_nowait(agent.Error(code="empty_answer", detail=EMPTY_ANSWER))
        await _end(conversation.id, user, failed=True)
        return
    message = await app.db.transaction(
        lambda db: _save(
            db,
            conversation.id,
            body.content,
            draft,
            stopped=stopped,
            replaced=replaced,
        )
    )
    events.put_nowait(Done(message=message))
    if not stopped:
        await _name(conversation.id, body.content, answer, events)
    await _end(conversation.id, user, failed=False)


async def _note_waiting(
    conversation_id: str, event: agent.Event, user: bloom_sdk.UserInfo
) -> None:
    """Shows in the dashboard's list that a call waits for the user."""
    if isinstance(event, agent.ApprovalRequired):
        _waiting.add(conversation_id)
    elif isinstance(event, agent.ToolResult) and conversation_id in _waiting:
        _waiting.discard(conversation_id)
    else:
        return
    await app.items.changed(user.id)


async def _end(
    conversation_id: str, user: bloom_sdk.UserInfo, *, failed: bool
) -> None:
    """Marks the reply as over, in this module and in the dashboard."""
    _replies.pop(conversation_id, None)
    if failed:
        _failed.add(conversation_id)
    await app.items.changed(user.id)


async def _name(
    conversation_id: str,
    question: str,
    answer: str,
    events: asyncio.Queue[StreamEvent | None],
) -> None:
    """Has the model title a conversation, unless it is named already."""
    row = await app.db.fetchone(
        "SELECT named FROM conversations WHERE id = ?", (conversation_id,)
    )
    if row is None or row["named"]:
        return
    title = await _title(question, answer)
    if not title:
        return
    # Its user may have renamed it while the model was naming it.
    changed = await app.db.execute(
        "UPDATE conversations SET title = ?, named = 1 "
        "WHERE id = ? AND named = 0",
        (title, conversation_id),
    )
    if changed:
        events.put_nowait(Titled(title=title))


def _save(  # noqa: PLR0913 (one exchange, saved whole)
    db: sqlite3.Connection,
    conversation_id: str,
    question: str,
    draft: _Draft,
    *,
    stopped: bool,
    replaced: int | None,
) -> Message | None:
    now = _now()
    if replaced is not None:
        db.execute(
            "DELETE FROM messages WHERE conversation_id = ? AND id >= ?",
            (conversation_id, replaced),
        )
    insert = (
        "INSERT INTO messages (conversation_id, role, content, stopped, "
        "created_at, reasoning, thought_seconds) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "RETURNING id, role, content, stopped, created_at, reasoning, "
        "thought_seconds"
    )
    db.execute(
        insert, (conversation_id, "user", question, False, now, "", None)
    )
    db.execute(
        "UPDATE conversations SET updated_at = ? WHERE id = ?",
        (now, conversation_id),
    )
    answer = "".join(draft.parts).strip()
    if not answer and not draft.steps:
        return None
    reasoning = "".join(draft.reasoning).strip()
    row = db.execute(
        insert,
        (
            conversation_id,
            "assistant",
            answer,
            stopped,
            now,
            reasoning,
            max(1, round(draft.thought)) if reasoning else None,
        ),
    ).fetchone()
    steps = [*draft.steps.values()]
    db.executemany(
        "INSERT INTO tool_steps (message_id, call_id, name, title, args, "
        "risk, status, summary, preview) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                row["id"],
                step.id,
                step.name,
                step.title,
                json.dumps(step.args),
                step.risk,
                step.status,
                step.summary,
                step.preview.model_dump_json() if step.preview else None,
            )
            for step in steps
        ],
    )
    return Message.model_validate({**dict(row), "tools": steps})


async def _title(question: str, answer: str) -> str:
    """Asks the model to name a conversation after its question.

    Args:
        question: The first question.
        answer: Its answer, which a title must not repeat.

    Returns:
        A title of a few words in sentence case, or empty if the model gave
        none that fits.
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
    words = lines[0].strip(" \"'*#`“”").split() if lines else []
    title = " ".join(words[:_TITLE_WORDS]).rstrip(" .,:;!?")[:80]
    echoed = (answer.casefold(), _TITLE_PROMPT.casefold())
    if not title or any(title.casefold() in text for text in echoed):
        return ""
    return title[0].upper() + title[1:]


def _excerpt(text: str) -> str:
    line = text.strip().splitlines()[0]
    if len(line) <= _TITLE_CHARS:
        return line
    return line[: _TITLE_CHARS - 1].rstrip() + "…"
