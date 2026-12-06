"""A conversation's log: its events, saved in order and handed to readers.

Every device shows a conversation from its log, and the model reads its
history from it. Text being written is handed to readers at once and saved
in pieces.
"""

import asyncio
import datetime
import time
from typing import Annotated, Literal

from bloom_sdk import agent
from bloom_sdk import db as db_lib
import pydantic

# Pieces of text are saved together, about this often: the log stays small,
# and a crash loses little of an answer.
SAVE_SECONDS = 1.0

RunStateName = Literal[
    "queued", "working", "waiting", "done", "stopped", "failed"
]
StopReason = Literal["person", "interrupted", "authority"]
QueueReason = Literal["yours", "busy"]


class UserMessage(pydantic.BaseModel):
    """A message of the user, read by the assistant at this point.

    Attributes:
        id: Its id; a `queued` event with the same id came first if it was
            sent while the assistant worked.
        text: What they said.
        thinking: Whether a reasoning model may think first.
    """

    type: Literal["message"] = "message"
    id: str
    text: str
    thinking: bool | None = None


class Queued(pydantic.BaseModel):
    """A message the user sent while the assistant worked: it reads it next.

    Attributes:
        id: Its id, as in the `message` event once it is read.
        text: What they said.
        thinking: Whether a reasoning model may think first: a run that
            reads it before its first step (Continue) answers with it.
    """

    type: Literal["queued"] = "queued"
    id: str
    text: str
    thinking: bool | None = None


class Rewind(pydantic.BaseModel):
    """The events from `to` on are taken back.

    The last question was asked again, or edited.

    Attributes:
        to: The first event taken back.
    """

    type: Literal["rewind"] = "rewind"
    to: int


class RunState(pydantic.BaseModel):
    """Where the conversation's run is.

    Attributes:
        state: `queued` (waiting for a turn), `working`, `waiting` (for
            the user's approval), `done`, `stopped` or `failed` (the
            `error` before it says why).
        reason: Why it is `stopped`: `person` (its user stopped it),
            `interrupted` (the module stopped while it worked) or
            `authority` (its permission to act for the user ran out); or
            why it is `queued`: `yours` (another of the user's chats
            works) or `busy` (other people's chats do).
    """

    type: Literal["state"] = "state"
    state: RunStateName
    reason: StopReason | QueueReason | None = None


class Titled(pydantic.BaseModel):
    """The conversation has a new title."""

    type: Literal["title"] = "title"
    title: str


ThreadEvent = Annotated[
    UserMessage
    | Queued
    | Rewind
    | RunState
    | Titled
    | agent.Delta
    | agent.Reasoning
    | agent.Loading
    | agent.ToolCall
    | agent.ApprovalRequired
    | agent.ToolResult
    | agent.Done
    | agent.Error,
    pydantic.Field(discriminator="type"),
]
_THREAD_EVENT = pydantic.TypeAdapter(ThreadEvent)


class Entry(pydantic.BaseModel):
    """An event of a conversation's log.

    Attributes:
        seq: Its place in the log, from 1.
        at: When it happened.
        partial: A piece of a `delta` or `reasoning` not saved yet: the
            saved event with the same `seq` replaces the pieces.
        event: What happened.
    """

    seq: int
    at: datetime.datetime
    partial: bool = False
    event: ThreadEvent


def now() -> datetime.datetime:
    """The time, for an event."""
    return datetime.datetime.now(datetime.UTC)


class Log:
    """A conversation's events: saved in order, handed to readers live."""

    def __init__(
        self, db: db_lib.Database, conversation_id: str, last: int
    ) -> None:
        self.db = db
        self.conversation_id = conversation_id
        self.last = last
        self.lock = asyncio.Lock()
        # Taken while a message is checked and saved, so that one sent
        # twice is saved once.
        self.sending = asyncio.Lock()
        self.readers: set[asyncio.Queue[Entry | None]] = set()
        # The text being written, saved as one event once it is long
        # enough: `seq` is the one it will have.
        self.pending: Entry | None = None
        self.pending_since = 0.0
        # The conversation was deleted: nothing more is sent to it.
        self.gone = False

    async def append(self, event: pydantic.BaseModel) -> Entry:
        """Saves an event after what is pending, and hands it to readers."""
        async with self.lock:
            await self._flush()
            entry = Entry(seq=self.last + 1, at=now(), event=event)
            await self._save(entry)
            return entry

    async def write(self, piece: agent.Delta | agent.Reasoning) -> None:
        """Hands readers a piece of text at once, and saves it soon."""
        async with self.lock:
            pending = self.pending
            if pending is not None and (
                pending.event.type != piece.type
                or time.monotonic() - self.pending_since >= SAVE_SECONDS
            ):
                await self._flush()
            if self.pending is None:
                self.pending = Entry(
                    seq=self.last + 1,
                    at=now(),
                    event=type(piece)(text=""),
                )
                self.pending_since = time.monotonic()
            self.pending.event.text += piece.text
            self._publish(
                Entry(seq=self.pending.seq, at=now(), partial=True, event=piece)
            )

    async def flush(self) -> None:
        """Saves the text being written, if any."""
        async with self.lock:
            await self._flush()

    async def _flush(self) -> None:
        if self.pending is not None:
            pending, self.pending = self.pending, None
            await self._save(pending)

    async def _save(self, entry: Entry) -> None:
        await self.db.execute(
            "INSERT INTO events (conversation_id, seq, type, data, at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                self.conversation_id,
                entry.seq,
                entry.event.type,
                entry.event.model_dump_json(),
                entry.at.isoformat(),
            ),
        )
        self.last = entry.seq
        self._publish(entry)

    def _publish(self, entry: Entry | None) -> None:
        for reader in [*self.readers]:
            try:
                reader.put_nowait(entry)
            except asyncio.QueueFull:
                # Too far behind: its stream ends, and it resumes from
                # what it has.
                while not reader.empty():
                    reader.get_nowait()
                reader.put_nowait(None)
                self.readers.discard(reader)

    def close(self) -> None:
        """Ends every reader's stream: the conversation is gone."""
        self.gone = True
        self._publish(None)
        self.readers.clear()


# Kept for the life of the process, so that every request and run of a
# conversation shares one: without readers or text being written, a log is
# a few hundred bytes.
async def entries(
    db: db_lib.Database, conversation_id: str, after: int = 0
) -> list[Entry]:
    """A conversation's saved events after `after`."""
    rows = await db.fetchall(
        "SELECT seq, at, data FROM events WHERE conversation_id = ? "
        "AND seq > ? ORDER BY seq",
        (conversation_id, after),
    )
    return [
        Entry(
            seq=row["seq"],
            at=row["at"],
            event=_THREAD_EVENT.validate_json(row["data"]),
        )
        for row in rows
    ]
