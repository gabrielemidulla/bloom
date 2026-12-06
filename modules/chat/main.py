"""The assistant: talk with the model running on this machine.

Conversations belong to the user who started them. Each is a log of
events, saved as they happen: what its user said, what the assistant
thought, wrote and called, and where its run is. Every device shows a
conversation from that log (`stream_events`), and a reader that loses its
connection resumes after the last event it has.

Sending a message starts a run, owned by this process rather than by the
request: the reply goes on when the page that asked is closed. A message
sent while the assistant works is saved at once and read at its next step
boundary. Stopping ends the run at once, except that a tool call core has
started is let finish; Continue starts a new run from the log. The model
may call tools on the user's behalf, within what the user may do and lets
the assistant do; core asks the user before calls that change something.

One run works at a time per person, two in all (one GPU); later ones wait
their turn, and a person may have only a few waiting.

Conversations are the module's items: the dashboard lists, searches,
renames and deletes them in its sidebar, with their state.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import dataclasses
import datetime
import http
import logging
from typing import Annotated, Any
import uuid

import bloom_sdk
from bloom_sdk import agent
from bloom_sdk import items
import fastapi
from fastapi import sse
import pydantic

import eventlog
import listing
import thread

_SLOT = "assistant"
# Offered on every turn: what people most often ask a home server about.
_PINNED = ("core.list_modules", "core.get_system_info")
# How long a conversation without a message is kept: it may still get one.
_EMPTY_KEPT = datetime.timedelta(days=1)
EMPTY_ANSWER = "The model returned an empty answer. Try again."
# Runs at once: one per person, two in all, since one GPU answers them in
# turn anyway. A person may have this many more waiting for a turn.
_RUNNING_PER_USER = 1
_RUNNING = 2
_WAITING_PER_USER = 3
# How many events a reader may fall behind by before its stream ends; it
# then resumes from the last one it has.
_READER_BACKLOG = 1000
# Said to the model when a run goes on after its answer was cut short.
_CONTINUE = "Continue."
# Idempotency keys and message ids.
_ID = r"^[A-Za-z0-9_-]{1,64}$"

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


class Conversation(pydantic.BaseModel):
    """A conversation of the signed-in user.

    Attributes:
        id: Its id.
        title: Its title: the start of its first question until the model
            or its user names it; empty before its first message.
        created_at: When it was started.
        updated_at: When its last run started or ended.
        state: Where its last run is: `queued` (waiting for a turn),
            `working`, `waiting` (for the user's approval), `done`,
            `stopped` or `failed`; None before the first.
        reason: Why it was stopped or queued; see `RunState`.
        read_seq: The last event its user has seen.
        last_seq: Its last event.
    """

    id: str
    title: str
    created_at: datetime.datetime
    updated_at: datetime.datetime
    state: eventlog.RunStateName | None = None
    reason: eventlog.StopReason | eventlog.QueueReason | None = None
    read_seq: int = 0
    last_seq: int = 0


class MessageIn(pydantic.BaseModel):
    """What the user says.

    Attributes:
        content: The message.
        thinking: Whether a reasoning model may think first; the admin's
            setting if omitted.
        replace_last: Ask this instead of the last question, which goes
            with everything after it. Editing the last question and asking
            it again both do this; not while the assistant works.
    """

    content: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, min_length=1, max_length=32_000
        ),
    ]
    thinking: bool | None = None
    replace_last: bool = False


class Sent(pydantic.BaseModel):
    """A message was saved.

    Attributes:
        message_id: Its id: the idempotency key, if one was sent.
        seq: Its event.
        queued: The assistant was working: it reads the message after its
            current step.
    """

    message_id: str
    seq: int
    queued: bool


class Read(pydantic.BaseModel):
    """How far the user has seen a conversation.

    Attributes:
        seq: The last event they have seen.
    """

    seq: Annotated[int, pydantic.Field(ge=0)]


_logger = logging.getLogger(__name__)


_logs: dict[str, eventlog.Log] = {}


async def _log(conversation_id: str) -> eventlog.Log:
    """The log of a conversation."""
    log = _logs.get(conversation_id)
    if log is None:
        row = await app.db.fetchone(
            "SELECT coalesce(max(seq), 0) AS seq FROM events "
            "WHERE conversation_id = ?",
            (conversation_id,),
        )
        assert row is not None
        log = _logs.setdefault(
            conversation_id, eventlog.Log(app.db, conversation_id, row["seq"])
        )
    return log


@dataclasses.dataclass(eq=False)
class _Run:
    """The assistant working in a conversation, for its user.

    Attributes:
        log: The conversation's log.
        user: Its user, as of their latest request: their delegation
            authorizes its tool calls.
        continuing: It goes on from the log rather than from a new message.
        asked: The message that started it, whose `thinking` its first
            answer uses; None for Continue (see `thread.thinking`).
        admitted: It has its turn.
        ending: It is ending: a message sent now waits for it to end, and
            starts a new run.
        ended: Set once it has ended.
        waiting: It waits for the user's approval: it leaves its turn to
            others, though it still counts as its user's one run.
        open_calls: Tool calls it made that have not ended.
        stop_reason: Why it stops, if it is cancelled.
        task: What runs it.
    """

    log: eventlog.Log
    user: bloom_sdk.UserInfo
    continuing: bool = False
    asked: str | None = None
    admitted: bool = False
    ending: bool = False
    ended: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)
    waiting: bool = False
    open_calls: set[str] = dataclasses.field(default_factory=set)
    stop_reason: eventlog.StopReason = "person"
    task: asyncio.Task[None] | None = None


_runs: dict[str, _Run] = {}
# Runs wait here for their turn.
_turns = asyncio.Condition()


@contextlib.asynccontextmanager
async def _lifespan(_: fastapi.FastAPI) -> AsyncIterator[None]:
    """Settles runs the module left when it stopped; stops its own at exit."""
    global _turns  # noqa: PLW0603 (bound to the event loop that serves)
    _turns = asyncio.Condition()
    _logs.clear()
    rows = await app.db.fetchall(
        "SELECT id, user_id FROM conversations "
        "WHERE state IN ('queued', 'working', 'waiting')"
    )
    for row in rows:
        log = await _log(row["id"])
        # Core denied what still waited for approval when the module stopped.
        await _end_calls(
            log, thread.open_calls(await eventlog.entries(app.db, row["id"]))
        )
        await _set_state(log, row["user_id"], "stopped", "interrupted")
    yield
    for run in [*_runs.values()]:
        if not run.ending:
            run.stop_reason = "interrupted"
            assert run.task is not None
            run.task.cancel()
    await asyncio.gather(
        *(run.task for run in [*_runs.values()] if run.task),
        return_exceptions=True,
    )


app = bloom_sdk.Module(settings=Settings, title="Assistant", lifespan=_lifespan)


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
        "SELECT c.id, c.title, c.created_at, c.updated_at, c.state, "
        "c.reason, c.read_seq, (SELECT coalesce(max(seq), 0) FROM events "
        "WHERE conversation_id = c.id) AS last_seq "
        "FROM conversations c WHERE c.id = ? AND c.user_id = ?",
        (conversation_id, user.id),
    )
    if row is None:
        raise _not_found()
    return Conversation.model_validate(row)


OwnedConversation = Annotated[
    Conversation, fastapi.Depends(_owned_conversation)
]


@app.post("/conversations", status_code=http.HTTPStatus.CREATED)
async def create_conversation(user: bloom_sdk.User) -> Conversation:
    """Starts an empty conversation.

    It is listed once its first message is sent. The user's conversations
    left empty for a day are deleted.
    """
    now = eventlog.now()
    conversation = Conversation(
        id=uuid.uuid4().hex, title="", created_at=now, updated_at=now
    )
    abandoned = now - _EMPTY_KEPT

    def create(db: Any) -> None:
        db.execute(
            "DELETE FROM conversations WHERE user_id = ? AND created_at < ? "
            "AND id NOT IN (SELECT conversation_id FROM events)",
            (user.id, abandoned.isoformat()),
        )
        db.execute(
            "INSERT INTO conversations (id, user_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (conversation.id, user.id, now.isoformat(), now.isoformat()),
        )

    await app.db.transaction(create)
    return conversation


@app.get("/conversations/{conversation_id}")
async def get_conversation(conversation: OwnedConversation) -> Conversation:
    """Returns one of the user's conversations, with where its run is."""
    return conversation


@app.get(
    "/conversations/{conversation_id}/events",
    response_class=sse.EventSourceResponse,
)
async def stream_events(
    conversation: OwnedConversation,
    user: bloom_sdk.User,
    after: Annotated[int | None, fastapi.Query(ge=0)] = None,
    last_event_id: Annotated[
        str | None, fastapi.Header(alias="Last-Event-ID")
    ] = None,
) -> AsyncIterator[eventlog.Entry]:
    """Streams a conversation's events, as server-sent events.

    First those after `after` (or the `Last-Event-ID` header; all without
    either), then each as it happens, until the client leaves. Each saved
    event has its `seq` as its id. While the assistant writes, `partial`
    pieces of text come at once; the saved event with the same `seq`
    replaces them, so a client that reconnects drops pieces it has after
    its last saved event and asks for what follows that.
    """
    if after is None:
        after = int(last_event_id) if (last_event_id or "").isdigit() else 0
    log = await _log(conversation.id)
    if log.gone:
        return
    run = _runs.get(conversation.id)
    if run is not None and user.delegation:
        # The user is here: their newer delegation keeps the run's tool
        # calls going.
        run.user = user
    reader: asyncio.Queue[eventlog.Entry | None] = asyncio.Queue(
        _READER_BACKLOG
    )
    log.readers.add(reader)
    pending = (
        log.pending.model_copy(update={"partial": True}, deep=True)
        if log.pending
        else None
    )
    # The events are typed as `Entry` in the schema; each is sent as a
    # `ServerSentEvent` to carry its id.
    try:
        last = after
        for entry in await eventlog.entries(app.db, conversation.id, after):
            last = entry.seq
            yield _sent(entry)
        if pending is not None and pending.seq > last:
            yield _sent(pending)
        while (entry := await reader.get()) is not None:
            if entry.seq <= last:
                continue
            if not entry.partial:
                last = entry.seq
            yield _sent(entry)
    finally:
        log.readers.discard(reader)


def _sent(entry: eventlog.Entry) -> sse.ServerSentEvent:
    return sse.ServerSentEvent(
        data=entry, id=None if entry.partial else str(entry.seq)
    )


@app.post(
    "/conversations/{conversation_id}/messages",
    status_code=http.HTTPStatus.ACCEPTED,
)
async def send_message(
    conversation: OwnedConversation,
    body: MessageIn,
    user: bloom_sdk.User,
    idempotency_key: Annotated[
        str | None, fastapi.Header(alias="Idempotency-Key", pattern=_ID)
    ] = None,
) -> Sent:
    """Sends a message; the assistant answers in the conversation's events.

    While the assistant works the message is queued: it reads it after its
    current step, and answers it in the same run. Otherwise a run starts,
    or waits for its turn (`queued`): one per person, two in all. Sent
    again with the same `Idempotency-Key`, a message is saved once, and the
    answer is the same. 429 `too_many_waiting` if the user's chats already
    wait for turns; 409 `already_answering` for `replace_last` while the
    assistant works.
    """
    message_id = idempotency_key or uuid.uuid4().hex
    log = await _log(conversation.id)
    async with log.sending:
        if log.gone:
            raise _not_found()
        row = await app.db.fetchone(
            "SELECT seq, type FROM events WHERE conversation_id = ? "
            "AND type IN ('message', 'queued') "
            "AND json_extract(data, '$.id') = ? ORDER BY seq LIMIT 1",
            (conversation.id, message_id),
        )
        if row is not None:
            return Sent(
                message_id=message_id,
                seq=row["seq"],
                queued=row["type"] == "queued",
            )
        message = eventlog.UserMessage(
            id=message_id, text=body.content, thinking=body.thinking
        )
        run = await _current_run(conversation.id)
        if run is not None:
            if body.replace_last:
                raise bloom_sdk.ProblemError(
                    http.HTTPStatus.CONFLICT,
                    "already_answering",
                    "The assistant is still working in this conversation. "
                    "Stop it first, then edit your message.",
                )
            run.user = user
            entry = await log.append(
                eventlog.Queued(
                    id=message_id, text=body.content, thinking=body.thinking
                )
            )
            return Sent(message_id=message_id, seq=entry.seq, queued=True)
        _check_waiting(user)
        if not conversation.title:
            await app.db.execute(
                "UPDATE conversations SET title = ? WHERE id = ?",
                (listing.excerpt(body.content), conversation.id),
            )
        entries = await eventlog.entries(app.db, conversation.id)
        # Sent while the assistant worked, before it was stopped: they come
        # before this one, or after the question it replaces.
        unread = thread.unread(entries)
        said = [*unread, message]
        last = thread.last_message(entries) if body.replace_last else None
        if last is not None:
            await log.append(eventlog.Rewind(to=last))
            said = [message, *unread]
        saved = [await log.append(each) for each in said]
        entry = saved[said.index(message)]
        _start(log, user, asked=message_id)
    return Sent(message_id=message_id, seq=entry.seq, queued=False)


@app.post(
    "/conversations/{conversation_id}/continue",
    status_code=http.HTTPStatus.ACCEPTED,
)
async def continue_reply(
    conversation: OwnedConversation, user: bloom_sdk.User
) -> None:
    """Lets the assistant go on where its last run ended.

    After it was stopped, interrupted, or failed: it starts from the
    conversation's events, its unfinished answer and the tools it called
    included. Nothing happens while it works. 409 `nothing_to_continue` in
    a conversation without a message.
    """
    log = await _log(conversation.id)
    async with log.sending:
        if log.gone:
            raise _not_found()
        if await _current_run(conversation.id) is not None:
            return
        if (
            thread.last_message(await eventlog.entries(app.db, conversation.id))
            is None
        ):
            raise bloom_sdk.ProblemError(
                http.HTTPStatus.CONFLICT,
                "nothing_to_continue",
                "There is nothing to continue: ask something first.",
            )
        _check_waiting(user)
        _start(log, user, continuing=True)


@app.post(
    "/conversations/{conversation_id}/stop",
    status_code=http.HTTPStatus.NO_CONTENT,
)
async def stop_reply(conversation: OwnedConversation) -> None:
    """Stops the assistant; what it wrote and did so far is kept.

    A tool call core has started is let finish first; one waiting for the
    user's approval is taken back. The run's `state` event says when it
    has stopped.
    """
    run = _runs.get(conversation.id)
    if run is not None and run.task is not None and not run.ending:
        run.stop_reason = "person"
        run.ending = True
        run.task.cancel()


async def _current_run(conversation_id: str) -> _Run | None:
    """The run of a conversation, once one that is ending has ended."""
    run = _runs.get(conversation_id)
    if run is not None and run.ending:
        await run.ended.wait()
        run = _runs.get(conversation_id)
    return run


@app.post(
    "/conversations/{conversation_id}/read",
    status_code=http.HTTPStatus.NO_CONTENT,
)
async def mark_read(
    conversation: OwnedConversation, body: Read, user: bloom_sdk.User
) -> None:
    """Records that the user has seen the conversation up to an event.

    A conversation with events they have not seen is listed as `unread`.
    """
    seen = min(body.seq, conversation.last_seq)
    changed = await app.db.execute(
        "UPDATE conversations SET read_seq = ? WHERE id = ? AND read_seq < ?",
        (seen, conversation.id, seen),
    )
    if changed:
        await _changed(user.id)


@app.items.list
async def list_chats(
    user: bloom_sdk.UserInfo, q: str, limit: int, cursor: str | None
) -> items.Page:
    """Lists the user's conversations, the most recently active first.

    A conversation is listed once it has a message. With `q`, only those
    whose title or messages have all of its words, those with the words in
    their title first.
    """
    return await listing.page(app.db, user.id, q, limit, cursor)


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
    """Deletes one of the user's conversations, stopping its run."""
    conversation = await _owned_conversation(item_id, user)
    log = await _log(conversation.id)
    async with log.sending:
        # No message or run starts from now on; one that started before
        # is stopped.
        log.close()
    run = _runs.get(conversation.id)
    if run is not None and run.task is not None:
        if not run.ending:
            run.task.cancel()
        # Cancelled once it is ending, it would skip its cleanup.
        await run.ended.wait()
        run.task.cancel()  # It may still be naming the conversation.
        await asyncio.wait({run.task})
    await app.db.execute(
        "DELETE FROM conversations WHERE id = ?", (conversation.id,)
    )


async def _changed(user_id: str) -> None:
    """Tells the user's dashboards that their chats changed, if it can.

    Their sidebar is told as a courtesy: failing to tell it must never stop
    or change a run.
    """
    try:
        await app.items.changed(user_id)
    except Exception:
        _logger.warning(
            "Could not tell %s's dashboards", user_id, exc_info=True
        )


async def _set_state(
    log: eventlog.Log,
    user_id: str,
    state: eventlog.RunStateName,
    reason: eventlog.StopReason | eventlog.QueueReason | None = None,
    *,
    touch: bool = True,
) -> None:
    """Records where a conversation's run is, in its log and its listing.

    Args:
        log: The conversation's log.
        user_id: Its user, whose dashboards are told.
        state: Where its run is.
        reason: Why, for `stopped` and `queued`.
        touch: It starts or ends a run, which moves the chat up the list.
    """
    await log.append(eventlog.RunState(state=state, reason=reason))
    await app.db.execute(
        "UPDATE conversations SET state = ?, reason = ?, "
        "updated_at = CASE WHEN ? THEN ? ELSE updated_at END WHERE id = ?",
        (state, reason, touch, eventlog.now().isoformat(), log.conversation_id),
    )
    await _changed(user_id)


def _check_waiting(user: bloom_sdk.UserInfo) -> None:
    """Refuses a run beyond what the user may have waiting."""
    waiting = [
        run
        for run in _runs.values()
        if run.user.id == user.id and not run.admitted
    ]
    if len(waiting) >= _WAITING_PER_USER:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.TOO_MANY_REQUESTS,
            "too_many_waiting",
            f"{len(waiting)} of your chats are already waiting for their "
            "turn. Wait for one to finish, or stop one, then try again.",
        )


def _start(
    log: eventlog.Log,
    user: bloom_sdk.UserInfo,
    *,
    continuing: bool = False,
    asked: str | None = None,
) -> None:
    run = _Run(log, user, continuing=continuing, asked=asked)
    _runs[log.conversation_id] = run
    run.task = asyncio.create_task(_drive(run))


def _fits(run: _Run) -> bool:
    """Whether a run may have its turn now."""
    admitted = [other for other in _runs.values() if other.admitted]
    mine = [other for other in admitted if other.user.id == run.user.id]
    working = [other for other in admitted if not other.waiting]
    return len(working) < _RUNNING and len(mine) < _RUNNING_PER_USER


async def _admit(run: _Run) -> None:
    """Waits for the run's turn, saying so while it waits."""
    async with _turns:
        if _fits(run):
            run.admitted = True
            return
        mine = any(
            other.admitted and other.user.id == run.user.id
            for other in _runs.values()
        )
    # Said without holding the turns: other runs need not wait for core.
    await _set_state(
        run.log, run.user.id, "queued", "yours" if mine else "busy"
    )
    async with _turns:
        await _turns.wait_for(lambda: _fits(run))
        run.admitted = True


async def _wait_for_approval(run: _Run, waiting: bool) -> None:
    """Records that a run waits for its user, letting others have a turn."""
    run.waiting = waiting
    async with _turns:
        _turns.notify_all()


async def _drive(run: _Run) -> None:
    """Runs the assistant until it is done or stopped; the module stays up."""
    async with app.busy():
        await _work(run)


async def _work(run: _Run) -> None:
    """Runs the assistant in a conversation until it is done or stopped."""
    log = run.log
    state: eventlog.RunStateName = "done"
    reason: eventlog.StopReason | None = None
    answered = False
    try:
        await _admit(run)
        await _set_state(log, run.user.id, "working")
        while True:
            ended = await _answer(run)
            if not isinstance(ended, str):
                state, reason = ended
                break
            answered = True
            async with log.sending:
                # Sent as it answered: answered in the same run.
                if not thread.unread(
                    await eventlog.entries(app.db, log.conversation_id)
                ):
                    run.ending = True
                    break
            run.continuing = False
            run.asked = None
    except asyncio.CancelledError:
        task = asyncio.current_task()
        assert task is not None
        task.uncancel()
        state, reason = "stopped", run.stop_reason
    except Exception:
        _logger.exception("The assistant failed in %s", log.conversation_id)
        state, reason = "failed", None
        await log.append(
            agent.Error(
                code="assistant_failed",
                detail="Something went wrong, and the assistant stopped. "
                "Continue to try again.",
            )
        )
    finally:
        run.ending = True
        try:
            if run.admitted:
                run.admitted = False
                async with _turns:
                    _turns.notify_all()
            await log.flush()
            await _end_calls(log, run.open_calls, run.user)
            await _set_state(log, run.user.id, state, reason)
        finally:
            # However the logging went, the run is gone: nothing waits on
            # it, and it holds no turn.
            run.admitted = False
            if _runs.get(log.conversation_id) is run:
                del _runs[log.conversation_id]
            run.ended.set()
    if answered and state == "done":
        await _name(log.conversation_id)


async def _end_calls(
    log: eventlog.Log, calls: set[str], user: bloom_sdk.UserInfo | None = None
) -> None:
    """Records how the calls a run left when it stopped ended: unknown.

    Those still waiting for approval are taken back first, if `user` can:
    approved later, they would run for a run that has stopped.
    """
    for call in sorted(calls):
        if user is not None:
            # Not waiting, answered meanwhile, or core is gone (which then
            # denies it): nothing to take back.
            with contextlib.suppress(bloom_sdk.BloomError):
                await app.tools.withdraw(user, call)
        await log.append(
            agent.ToolResult(
                id=call,
                status="stopped",
                summary="Stopped before it finished.",
                content=thread.UNFINISHED,
            )
        )
    calls.clear()


async def _answer(
    run: _Run,
) -> str | tuple[eventlog.RunStateName, eventlog.StopReason | None]:
    """Has the agent answer once, from the log, and records what it does.

    Returns:
        Its answer; or how the run ends instead: `failed`, or `stopped`
        for `authority`.
    """
    log = run.log
    entries = await eventlog.entries(app.db, log.conversation_id)
    history = thread.history(entries)
    if run.continuing and history and history[-1]["role"] == "assistant":
        history.append({"role": "user", "content": _CONTINUE})
    settings = await app.settings()
    thinking = thread.thinking(entries, run.asked)
    assistant = agent.Agent(
        _SLOT,
        settings.system_prompt,
        _PINNED,
        app=app,
        thinking=settings.thinking if thinking is None else thinking,
    )
    called = False

    async def steer() -> agent.Steering:
        async with log.sending:
            read = thread.unread(
                await eventlog.entries(app.db, log.conversation_id)
            )
            for message in read:
                await log.append(message)
        return agent.Steering(
            [{"role": "user", "content": message.text} for message in read],
            user=run.user,
        )

    async for event in assistant.run(
        history, run.user, run_id=log.conversation_id, steer=steer
    ):
        match event:
            case agent.Delta() | agent.Reasoning():
                await log.write(event)
                continue
            case agent.ToolCall():
                called = True
                run.open_calls.add(event.id)
            case agent.ToolResult():
                run.open_calls.discard(event.id)
        await log.append(event)
        match event:
            case agent.ApprovalRequired():
                await _wait_for_approval(run, True)
                await _set_state(log, run.user.id, "waiting", touch=False)
            case agent.ToolResult() if run.waiting:
                await _wait_for_approval(run, False)
                await _set_state(log, run.user.id, "working", touch=False)
            case agent.Done() if not event.message.strip() and not called:
                await log.append(
                    agent.Error(code="empty_answer", detail=EMPTY_ANSWER)
                )
                return "failed", None
            case agent.Done():
                return event.message
            case agent.Error(code="tools_unavailable"):
                pass
            case agent.Error(code=agent.DELEGATION_INVALID):
                return "stopped", "authority"
            case agent.Error():
                return "failed", None
    return ""


async def _name(conversation_id: str) -> None:
    """Has the model title a conversation, unless it is named already."""
    row = await app.db.fetchone(
        "SELECT named, user_id FROM conversations WHERE id = ?",
        (conversation_id,),
    )
    if row is None or row["named"]:
        return
    visible = thread.visible(await eventlog.entries(app.db, conversation_id))
    question = next(
        (
            e.event.text
            for e in visible
            if isinstance(e.event, eventlog.UserMessage)
        ),
        "",
    )
    answer = next(
        (e.event.message for e in visible if isinstance(e.event, agent.Done)),
        "",
    )
    title = await listing.title(app.models, _SLOT, question, answer)
    if not title:
        return
    # Its user may have renamed it while the model was naming it.
    changed = await app.db.execute(
        "UPDATE conversations SET title = ?, named = 1 "
        "WHERE id = ? AND named = 0",
        (title, conversation_id),
    )
    if changed:
        # A new run may have its log by now.
        log = await _log(conversation_id)
        await log.append(eventlog.Titled(title=title))
        await _changed(row["user_id"])
