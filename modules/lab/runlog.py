"""A run's events: saved in order, handed to readers as they happen.

The log has the shape of a conversation's in the Assistant: `seq` from 1,
replay after a `seq`, then the live tail. Progress, and the preview of a
picture being sampled, are live only, never saved: a reader gets the
latest of each node's when it joins, and the node's next saved event
replaces it.
"""

import asyncio
import datetime
from typing import Annotated, Literal

from bloom_sdk import db as db_lib
import pydantic

RunState = Literal[
    "queued", "running", "done", "failed", "cancelled", "interrupted"
]
NodeState = Literal[
    "running", "waiting", "cached", "done", "failed", "skipped", "cancelled"
]
# Run states after which nothing more happens.
ENDED = ("done", "failed", "cancelled", "interrupted")
# How many events a reader may fall behind by before its stream ends; it
# then resumes from the last one it has.
_READER_BACKLOG = 1000
# How far behind a reader may be and still be handed previews: each is up
# to 64 KiB, so a stalled reader holds at most half a megabyte of them.
_PREVIEWS_BEHIND = 8
# The most characters of a node's text the stream carries, made or being
# written: its first, which the page shows under the node. The log keeps
# it whole, for `GET .../text`.
SHOWN_TEXT = 10_000


class Failure(pydantic.BaseModel):
    """Why a node or a run failed.

    Attributes:
        code: A stable code, e.g. `model_not_downloaded`.
        detail: What happened and what to do, for people.
    """

    code: str
    detail: str


class TextOutput(pydantic.BaseModel):
    """Text a node made.

    Attributes:
        value: The text; in the stream, at most its first `SHOWN_TEXT`
            characters.
        length: Its whole length in characters, when the stream has only
            its start: the nodes it feeds, and the log, have all of it.
    """

    type: Literal["text"] = "text"
    value: str
    length: int | None = pydantic.Field(
        default=None, exclude_if=lambda length: length is None
    )


class NumberOutput(pydantic.BaseModel):
    """A number a node made."""

    type: Literal["number"] = "number"
    value: float


class ImageOutput(pydantic.BaseModel):
    """A picture a node made or read: `GET /pictures/{id}` serves it.

    Attributes:
        id: Its id, the SHA-256 of its PNG.
        width: Width in pixels.
        height: Height in pixels.
    """

    type: Literal["image"] = "image"
    id: str
    width: int
    height: int


Output = Annotated[
    TextOutput | NumberOutput | ImageOutput,
    pydantic.Field(discriminator="type"),
]


class Preview(pydantic.BaseModel):
    """A look at a picture while a node samples it; never saved.

    Attributes:
        data: A `data:` URL of a small WebP, at most 256 pixels a side.
        step: The sampling step it shows.
        total_steps: The steps of the node's pass.
    """

    data: str
    step: int
    total_steps: int


class RunEvent(pydantic.BaseModel):
    """The run moved on.

    Attributes:
        state: Where it is now.
        error: Why it failed, when no node's failure says why.
    """

    type: Literal["run"] = "run"
    state: RunState
    error: Failure | None = None


class NodeEvent(pydantic.BaseModel):
    """A node moved on.

    Attributes:
        node: The node's id.
        state: `running`, or `waiting` while its model is busy with other
            work; then `done`, `cached` (an earlier result, the same
            inputs), `failed`, `cancelled`, or `skipped` (a node it needs
            failed).
        progress: How far it is, from 0 to 1, when it says.
        text: The text it has written so far, while a model writes; in
            the stream, at most its first `SHOWN_TEXT` characters.
        preview: The picture so far, while it samples one: live only.
        outputs: What it made, once `done` or `cached`; in the stream, its
            text cut as `sent` cuts it.
        notes: What its model gave up or changed to make it, once `done`,
            for people: a hires fix drawn smaller than asked, say.
        error: Why it failed.
    """

    type: Literal["node"] = "node"
    node: str
    state: NodeState
    progress: float | None = None
    text: str | None = None
    preview: Preview | None = None
    outputs: dict[str, Output] | None = None
    notes: list[str] | None = None
    error: Failure | None = None


Event = Annotated[RunEvent | NodeEvent, pydantic.Field(discriminator="type")]
_EVENT = pydantic.TypeAdapter(Event)


class Entry(pydantic.BaseModel):
    """An event of a run's log.

    Attributes:
        seq: Its place in the log, from 1. A live entry has the `seq` of
            the last saved one.
        at: When it happened.
        live: Progress, not saved: the node's next saved event replaces
            it.
        event: What happened.
    """

    seq: int
    at: datetime.datetime
    live: bool = False
    event: Event


def _cut(output: Output) -> Output:
    if not isinstance(output, TextOutput) or len(output.value) <= SHOWN_TEXT:
        return output
    return output.model_copy(
        update={"value": output.value[:SHOWN_TEXT], "length": len(output.value)}
    )


def sent(entry: Entry) -> Entry:
    """An entry as the stream carries it: each text cut to `SHOWN_TEXT`.

    A node's text may be up to `workflow.MAX_MADE_TEXT` characters, and a
    run has up to 200 nodes: each page that follows a run gets only what
    a person reads under a node, and asks for the rest of one text when
    they want it.
    """
    event = entry.event
    if not isinstance(event, NodeEvent):
        return entry
    cut = {}
    if event.text and len(event.text) > SHOWN_TEXT:
        cut["text"] = event.text[:SHOWN_TEXT]
    if event.outputs and any(
        isinstance(o, TextOutput) and len(o.value) > SHOWN_TEXT
        for o in event.outputs.values()
    ):
        cut["outputs"] = {k: _cut(o) for k, o in event.outputs.items()}
    if not cut:
        return entry
    return entry.model_copy(update={"event": event.model_copy(update=cut)})


async def made_text(
    db: db_lib.Database, run_id: str, node: str, output: str
) -> str | None:
    """The whole text a node of a run made at `output`, if it made one."""
    row = await db.fetchone(
        "SELECT data FROM run_events WHERE run_id = ? AND type = 'node' "
        "AND json_extract(data, '$.node') = ? "
        "AND json_extract(data, '$.outputs') IS NOT NULL "
        "ORDER BY seq DESC LIMIT 1",
        (run_id, node),
    )
    event = row and _EVENT.validate_json(row["data"])
    made = event.outputs.get(output) if isinstance(event, NodeEvent) else None
    return made.value if isinstance(made, TextOutput) else None


def now() -> datetime.datetime:
    """The time, for an event."""
    return datetime.datetime.now(datetime.UTC)


class Log:
    """A run's events, saved and handed to its readers."""

    def __init__(self, db: db_lib.Database, run_id: str, last: int) -> None:
        self.db = db
        self.run_id = run_id
        self.last = last
        self.lock = asyncio.Lock()
        self.readers: set[asyncio.Queue[Entry | None]] = set()
        # The latest progress of each node running, for readers who join.
        self.progress: dict[str, Entry] = {}
        self.ended = False

    async def append(self, event: RunEvent | NodeEvent) -> Entry:
        """Saves an event and hands it to readers."""
        async with self.lock:
            entry = Entry(seq=self.last + 1, at=now(), event=event)
            await self.db.execute(
                "INSERT INTO run_events (run_id, seq, type, data, at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    self.run_id,
                    entry.seq,
                    event.type,
                    event.model_dump_json(),
                    entry.at.isoformat(),
                ),
            )
            self.last = entry.seq
            if isinstance(event, NodeEvent):
                self.progress.pop(event.node, None)
            if isinstance(event, RunEvent) and event.state in ENDED:
                self.ended = True
            self._publish(entry)
            if self.ended:
                self._publish(None)
            return entry

    def tell(self, event: NodeEvent) -> None:
        """Hands readers a node's progress or preview, without saving it.

        A reader who joins later gets the latest of each at once.
        """
        entry = Entry(seq=self.last, at=now(), live=True, event=event)
        before = self.progress.get(event.node)
        kept = entry
        if before is not None:
            told = {
                name: value
                for name in ("progress", "text", "preview")
                if (value := getattr(event, name)) is not None
            }
            kept = entry.model_copy(
                update={"event": before.event.model_copy(update=told)}
            )
        self.progress[event.node] = kept
        self._publish(entry)

    def _publish(self, entry: Entry | None) -> None:
        bare = None
        if entry is not None and entry.live and entry.event.preview:
            unseen = entry.event.model_copy(update={"preview": None})
            bare = entry.model_copy(update={"event": unseen})
        for reader in [*self.readers]:
            try:
                # A reader far behind gets no previews until it catches up,
                # so it holds a few at most, not a backlog's worth.
                behind = reader.qsize() >= _PREVIEWS_BEHIND
                reader.put_nowait(bare if bare and behind else entry)
            except asyncio.QueueFull:
                # Too far behind: its stream ends, and it resumes from
                # what it has.
                while not reader.empty():
                    reader.get_nowait()
                reader.put_nowait(None)
                self.readers.discard(reader)

    def reader(self) -> asyncio.Queue[Entry | None]:
        """A queue that gets each entry from now on; None ends it."""
        queue: asyncio.Queue[Entry | None] = asyncio.Queue(_READER_BACKLOG)
        self.readers.add(queue)
        return queue

    def close(self) -> None:
        """Ends every reader's stream: the run is gone."""
        self.ended = True
        self._publish(None)
        self.readers.clear()


async def entries(
    db: db_lib.Database, run_id: str, after: int = 0
) -> list[Entry]:
    """A run's saved events after `after`."""
    rows = await db.fetchall(
        "SELECT seq, at, data FROM run_events WHERE run_id = ? AND seq > ? "
        "ORDER BY seq",
        (run_id, after),
    )
    return [
        Entry(
            seq=row["seq"],
            at=row["at"],
            event=_EVENT.validate_json(row["data"]),
        )
        for row in rows
    ]
