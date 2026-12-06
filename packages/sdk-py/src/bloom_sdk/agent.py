"""An agent: a chat model that calls tools, within the user's authority.

    agent = bloom_sdk.agent.Agent(
        "assistant",
        "You are a helpful assistant.",
        tools=["core.list_modules"],
        app=app,
    )

    @app.post("/ask", response_class=sse.EventSourceResponse)
    async def ask(body: Question, user: bloom_sdk.User):
        async for event in agent.run([{"role": "user", "content": body.text}],
                                     user):
            yield event

A run can outlive the request that started it: run it in a task of its
own, keep its events, and pass `steer` to hand it what the person says
while it works (see `Steering`). Cancelling the task stops the run at once,
except that a tool call core has started is let finish and reported, and a
call still waiting for approval is withdrawn.

The loop is Bloom's own, on the OpenAI tool-calling API of the inference
gateway, and made for small local models: few tools per turn (the pinned
ones, the best matches of the conversation and `find_tools` to look for
more), one call at a time, arguments checked by core with one chance to
repair them (also when they are not JSON at all), an empty answer asked
to go on once, results cut short, and a cap on steps. Every
call goes through core, which decides, asks the user when it must, and
audits.

Its module needs `permissions = ["tools"]`, and its slot a model with the
`tools` feature; with a model without it, the agent answers as plain chat
and its first event says so.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
import contextlib
import dataclasses
import datetime
import json
import re
from typing import Annotated, Any, Literal
import uuid

import pydantic

from bloom_sdk import app as app_lib
from bloom_sdk import core as core_lib
from bloom_sdk import tools as tools_lib
from bloom_sdk import users

FIND_TOOLS = "find_tools"
# The least the model is shown of a tool's result, in characters: about a
# thousand tokens, of which Bloom's default 8,192-token window holds a few.
# A larger window is shown more, as much as lets a whole run of maximal
# results fill half of it at three characters a token (JSON and code are
# that dense): the other half holds the conversation and the answer.
RESULT_CHARS = 4_000
# Said to a model that ended a step with nothing, once per run.
_EMPTY_ANSWER = (
    "You stopped without a word. If the task is not done, go on with it; "
    "if it is, tell the user what you did or found."
)
SUMMARY_CHARS = 200
# A preview's picture, as a data URL; enough for a 512-pixel WebP.
PREVIEW_BYTES = 256 * 1024
_PREVIEW_IMAGE = re.compile(
    r"data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+"
)
# A path on the dashboard: never `//host`, which leaves it.
_PREVIEW_HREF = re.compile(r"/(?!/)[A-Za-z0-9/_.~?=&%-]*")
_FIND_TOOLS = {
    "type": "function",
    "function": {
        "name": FIND_TOOLS,
        "description": "Looks for more tools by what they do. Call it when "
        "none of your tools fits the task; the tools it finds are yours to "
        "call on your next turn.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "A few words about the task.",
                }
            },
            "required": ["query"],
        },
    },
}


class Delta(pydantic.BaseModel):
    """A piece of the answer, as the model writes it."""

    type: Literal["delta"] = "delta"
    text: str


class Note(pydantic.BaseModel):
    """Something people should know about the model, said for them.

    Attributes:
        code: Stable, e.g. `reloaded` (it loads again after it was unloaded
            for another model) or `restarted` (to run faster).
        message: A sentence saying what and why.
    """

    code: str
    message: str


class Loading(pydantic.BaseModel):
    """The model loads before it can answer, which takes a while.

    Attributes:
        model: Its name.
        notes: Why it loads again, if it does.
    """

    type: Literal["loading"] = "loading"
    model: str
    notes: list[Note] = []


class Reasoning(pydantic.BaseModel):
    """A piece of a reasoning model's thinking, before or between answers.

    People may read it; it is not the answer, and it is never given back
    to the model.
    """

    type: Literal["reasoning"] = "reasoning"
    text: str


class ToolCall(pydantic.BaseModel):
    """The model calls a tool; title and risk are core's, not the model's.

    Attributes:
        id: Core's id of the call; for a call core refused outright, an id
            of this run only.
        name: The tool's name.
        title: The tool's title.
        args: The arguments, with secret-looking values redacted.
        risk: `read`, `write` or `destructive`.
    """

    type: Literal["tool_call"] = "tool_call"
    id: str
    name: str
    title: str
    args: dict[str, Any]
    risk: tools_lib.Risk


class ApprovalRequired(pydantic.BaseModel):
    """The last tool call waits for the user's approval.

    Approve or deny it with `POST /api/v1/tools/calls/{id}/approve` or
    `/deny`, signed in as the user, and show it with
    `GET /api/v1/tools/calls/{id}`: never with what the model wrote.

    Attributes:
        id: The call's id.
        expires_at: When it expires if nobody answers.
        target: What it acts on, in people's words, from core.
        about: What the tool does, one sentence for people, from core.
    """

    type: Literal["approval_required"] = "approval_required"
    id: str
    expires_at: datetime.datetime | None
    target: str | None = None
    about: str = ""


class Preview(pydantic.BaseModel):
    """Something for people to see that a tool made, e.g. a picture.

    Attributes:
        image: A PNG, JPEG or WebP data URL of at most `PREVIEW_BYTES`.
        href: A dashboard path that opens what it shows, e.g.
            `/m/images/g/<id>`.
    """

    image: str | None = None
    href: str | None = None

    @pydantic.field_validator("image")
    @classmethod
    def _small_picture(cls, image: str | None) -> str | None:
        if image is not None and (
            not _PREVIEW_IMAGE.fullmatch(image) or len(image) > PREVIEW_BYTES
        ):
            raise ValueError("not a small PNG, JPEG or WebP data URL")
        return image

    @pydantic.field_validator("href")
    @classmethod
    def _dashboard_path(cls, href: str | None) -> str | None:
        if href is not None and not _PREVIEW_HREF.fullmatch(href):
            raise ValueError("not a dashboard path")
        return href


class ToolResult(pydantic.BaseModel):
    """How a tool call ended.

    Attributes:
        id: The call's id, as in its `tool_call`.
        status: `ok`, `denied` (refused, or the user said no), `expired`
            (nobody approved it in time) or `error`. The agent never sends
            `stopped`; a module records it for a call its run left when
            it stopped.
        summary: The start of its result or error, for people.
        content: What the model was told of it: the result, cut in the
            middle to `RESULT_CHARS`, or more for a larger window, or why
            there is none.
        preview: What the result's `preview` shows, never given to the
            model.
    """

    type: Literal["tool_result"] = "tool_result"
    id: str
    status: Literal["ok", "denied", "expired", "error", "stopped"]
    summary: str
    content: str = ""
    preview: Preview | None = None


class Done(pydantic.BaseModel):
    """The run ended with an answer.

    Attributes:
        message: The whole text of the final answer.
    """

    type: Literal["done"] = "done"
    message: str


class Error(pydantic.BaseModel):
    """Something went wrong; with `tools_unavailable`, only a notice.

    Attributes:
        code: Stable, e.g. `tools_unavailable` (the run goes on as plain
            chat), `invalid_tool_arguments` or a model error's code.
        detail: What happened, for people.
    """

    type: Literal["error"] = "error"
    code: str
    detail: str


Event = Annotated[
    Delta
    | Reasoning
    | Loading
    | ToolCall
    | ApprovalRequired
    | ToolResult
    | Done
    | Error,
    pydantic.Field(discriminator="type"),
]


@dataclasses.dataclass(frozen=True)
class Steering:
    """What the person said while the agent worked, read between steps.

    Attributes:
        messages: Their new messages, OpenAI-style, added to the
            conversation before the next request to the model.
        user: The user as of their latest request to the module, whose
            newer delegation the run's next tool calls use; None keeps the
            one it has.
    """

    messages: Sequence[dict[str, Any]] = ()
    user: users.UserInfo | None = None


Steer = Callable[[], Awaitable[Steering]]
"""Called at every step boundary: before each request to the model, and
before an answer without tool calls ends the run, which then goes on if
there are new messages."""

# Refused with this, a tool call shows that the delegation ran out: nobody
# may act for the user until they use the module again.
DELEGATION_INVALID = "delegation_invalid"


def _split_preview(value: Any) -> tuple[Any, Preview | None]:
    """Takes a result's `preview` out, keeping it only when valid."""
    if not isinstance(value, dict) or "preview" not in value:
        return value, None
    rest = {key: item for key, item in value.items() if key != "preview"}
    try:
        return rest, Preview.model_validate(value["preview"])
    except pydantic.ValidationError:
        return rest, None


def _summary(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value)
    if len(text) > SUMMARY_CHARS and isinstance(value, list):
        # Too long to show whole: what each entry is called still says
        # how many there are and which, e.g. "5 modules: Assistant, …".
        text = json.dumps([_name(entry) for entry in value])
    if len(text) <= SUMMARY_CHARS:
        return text
    return text[: SUMMARY_CHARS - 1] + "…"


def _name(entry: Any) -> Any:
    """A list entry by its name, title or id, when it has one."""
    if isinstance(entry, dict):
        for key in ("name", "title", "id"):
            if isinstance(entry.get(key), str | int):
                return {key: entry[key]}
    return entry


def _for_model(value: Any, limit: int) -> str:
    """A result as the model reads it: cut in the middle past `limit`."""
    text = value if isinstance(value, str) else json.dumps(value)
    if len(text) <= limit:
        return text
    # The end is kept too, since tools say there how to get the rest (a
    # `next_cursor`, "continue from line N").
    end = limit // 4
    cut = len(text) - limit
    return (
        f"{text[: limit - end]}\n[{cut:,} characters of this result were "
        "cut here. To read them, ask the tool for less at a time.]\n"
        f"{text[-end:]}"
    )


def _last_user_text(messages: Sequence[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user" and isinstance(
            message.get("content"), str
        ):
            return message["content"]
    return ""


class Agent:
    """A chat model with tools, run for one user at a time.

    Attributes:
        slot: The model slot it talks with.
        instructions: Its system prompt.
        tools: Names of the tools it is always offered.
        max_steps: The most turns that may call tools; then it must answer.
        max_tools: The most tools offered per turn, `find_tools` included.
        thinking: Whether a reasoning model may think first; None leaves it
            to the model.
    """

    def __init__(  # noqa: PLR0913 (options of one agent, by keyword)
        self,
        slot: str,
        instructions: str,
        tools: Sequence[str] = (),
        *,
        app: app_lib.Module,
        max_steps: int = 8,
        max_tools: int = 10,
        thinking: bool | None = None,
    ) -> None:
        """Creates an agent.

        Args:
            slot: The model slot, declared in `[[tool.bloom.models]]`.
            instructions: Its system prompt.
            tools: Tools to offer on every turn, by name.
            app: The module, whose models and tools it uses.
            max_steps: See the attribute.
            max_tools: See the attribute.
            thinking: See the attribute.
        """
        self.slot = slot
        self.instructions = instructions
        self.tools = list(tools)
        self.max_steps = max_steps
        self.max_tools = max_tools
        self.thinking = thinking
        self._app = app

    async def run(
        self,
        messages: Sequence[dict[str, Any]],
        user: users.UserInfo,
        *,
        run_id: str | None = None,
        steer: Steer | None = None,
    ) -> AsyncIterator[Event]:
        """Runs the agent on a conversation, for a user.

        Args:
            messages: The conversation so far, OpenAI-style, without the
                system prompt; usually ending with the user's message.
            user: The user being served; their delegation authorizes the
                tool calls.
            run_id: An id for this run; a new one if None.
            steer: Asked at each step boundary for what the person said
                meanwhile; see `Steer`.

        Yields:
            `delta`s of the text, `tool_call`, `approval_required` and
            `tool_result` as tools are called, then `done`; or `error`.
            An `error` with code `delegation_invalid` means the user's
            delegation ran out: the run needs them to go on.
        """
        run = _Run(self, user, run_id or uuid.uuid4().hex, steer)
        async for event in run.go(messages):
            yield event


class _Run:
    """One run of an agent: its conversation and the tools it was shown."""

    def __init__(
        self,
        agent: Agent,
        user: users.UserInfo,
        run_id: str,
        steer: Steer | None,
    ) -> None:
        self.agent = agent
        self.user = user
        self.run_id = run_id
        self.steer = steer
        self.app = agent._app
        self.repaired = False
        self.reply: str | Error = ""
        # What the model wrote in the step being taken.
        self.text = ""
        self.calls: list[dict[str, str]] = []
        self.pinned = tools_lib.ToolList()
        self.found = tools_lib.ToolList()
        # Every tool this run has seen, by the name the model knows.
        self.known: dict[str, tools_lib.Tool] = {}
        self.result_chars = RESULT_CHARS

    async def go(
        self, messages: Sequence[dict[str, Any]]
    ) -> AsyncIterator[Event]:
        conversation: list[dict[str, Any]] = [
            {"role": "system", "content": self.agent.instructions},
            *messages,
        ]
        self.result_chars = await self._result_chars()
        with_tools = await self._first_tools(messages)
        if isinstance(with_tools, Error):
            yield with_tools
            if with_tools.code == DELEGATION_INVALID:
                return
            with_tools = False
        nudged = False
        for step in range(self.agent.max_steps + 1):
            await self._read_steering(conversation)
            offered = self._offer(with_tools and step < self.agent.max_steps)
            try:
                async for event in self._ask(conversation, offered):
                    yield event
            except core_lib.BloomError as e:
                if e.code == "tools_unsupported" and offered and not self.text:
                    yield Error(
                        code="tools_unavailable",
                        detail="The model for this slot cannot call tools, "
                        "so the assistant answers without them. An admin "
                        "can bind a model with the tools feature.",
                    )
                    with_tools = False
                    continue
                yield Error(code=e.code or "model_error", detail=str(e))
                return
            text, calls = self.text, self.calls
            if not calls:
                # Said while it answered: read before the run ends.
                if step < self.agent.max_steps and await self._read_steering(
                    conversation, answer=text
                ):
                    continue
                # Small models sometimes stop halfway through a task with
                # nothing to say. An empty answer is the one sign of that
                # read without guessing, so only it is asked to go on.
                if not (nudged or text.strip()) and step < self.agent.max_steps:
                    nudged = True
                    # Said after the empty answer: the model sees it was
                    # its own, and the person's question stays theirs.
                    conversation.append({"role": "assistant", "content": ""})
                    _add_user(conversation, _EMPTY_ANSWER)
                    continue
                yield Done(message=text.strip())
                return
            conversation.append(
                {
                    "role": "assistant",
                    "content": text or None,
                    "tool_calls": [
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {
                                "name": call["name"],
                                "arguments": _readable(call["arguments"]),
                            },
                        }
                        for call in calls
                    ],
                }
            )
            for call in calls:
                async for event in self._call(call):
                    yield event
                content = self.reply
                if isinstance(content, Error):
                    yield content
                    return
                conversation.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": content,
                    }
                )

    async def _result_chars(self) -> int:
        """How much of a tool's result the model reads, for its window."""
        try:
            window = await self.app.models.context(self.agent.slot)
        except core_lib.BloomError:
            window = None
        # An agent without steps reads no results; it must still start.
        steps = max(1, self.agent.max_steps)
        return max(RESULT_CHARS, (window or 0) * 3 // (2 * steps))

    async def _ask(
        self, conversation: list[dict[str, Any]], offered: dict[str, Any]
    ) -> AsyncIterator[Event]:
        """Asks the model for its next step; leaves it in `text`, `calls`.

        Raises:
            bloom_sdk.BloomError: The model failed.
        """
        self.text, self.calls = "", []
        async for delta in self.app.models.chat_deltas(
            self.agent.slot,
            conversation,
            thinking=self.agent.thinking,
            user=self.user,
            **offered,
        ):
            if delta.get("loading"):
                yield Loading.model_validate(delta["loading"])
            if delta.get("reasoning_content"):
                yield Reasoning(text=delta["reasoning_content"])
            if delta.get("content"):
                self.text += delta["content"]
                yield Delta(text=delta["content"])
            _gather(self.calls, delta.get("tool_calls") or [])

    async def _read_steering(
        self, conversation: list[dict[str, Any]], answer: str = ""
    ) -> bool:
        """Adds what the person said since the last step; says if they did.

        Args:
            conversation: The conversation, which gets their messages.
            answer: An answer the model just ended with, which comes
                before them.
        """
        if self.steer is None:
            return False
        steering = await self.steer()
        if steering.user is not None:
            self.user = steering.user
        if not steering.messages:
            return False
        if answer:
            conversation.append({"role": "assistant", "content": answer})
        for message in steering.messages:
            if message.get("role") == "user":
                _add_user(conversation, message.get("content", ""))
            else:
                conversation.append(dict(message))
        return True

    async def _first_tools(
        self, messages: Sequence[dict[str, Any]]
    ) -> bool | Error:
        """Fetches the pinned tools and the best matches of the question."""
        try:
            if self.agent.tools:
                every = await self.app.tools.search(self.user, "", limit=500)
                self.pinned = tools_lib.ToolList(
                    tool for tool in every if tool.name in self.agent.tools
                )
            await self._find(_last_user_text(messages))
        except core_lib.BloomError as e:
            if e.code == DELEGATION_INVALID:
                return _expired()
            return Error(
                code="tools_unavailable",
                detail=f"The assistant answers without tools: {e}",
            )
        return bool(self.pinned or self.found)

    async def _find(self, query: str) -> tools_lib.ToolList:
        room = max(0, self.agent.max_tools - 1 - len(self.pinned))
        found = await self.app.tools.search(self.user, query, limit=room)
        pinned = {tool.name for tool in self.pinned}
        self.found = tools_lib.ToolList(
            tool for tool in found if tool.name not in pinned
        )
        for tool in (*self.pinned, *self.found):
            self.known[tools_lib.openai_name(tool.name)] = tool
        return self.found

    def _offer(self, with_tools: bool) -> dict[str, Any]:
        if not with_tools:
            return {}
        offered = tools_lib.ToolList([*self.pinned, *self.found])
        return {
            "tools": [*offered.as_openai(), _FIND_TOOLS],
            "parallel_tool_calls": False,
        }

    async def _call(self, call: dict[str, str]) -> AsyncIterator[Event]:
        """Makes one tool call through core, waiting for approval if asked.

        Yields:
            Its events. What the model is told of it, or an error that
            ends the run, is left in `reply`.
        """
        try:
            args = json.loads(call["arguments"] or "{}")
            if not isinstance(args, dict):
                raise ValueError("the arguments must be a JSON object")
        except ValueError as e:
            self.reply = self._repair(
                f"Your arguments are not valid JSON ({e}), so the call was "
                "not made. Send it again. If an argument was long, split the "
                "work into smaller calls."
            )
            return
        if call["name"] == FIND_TOOLS:
            self.reply = await self._find_for_model(str(args.get("query", "")))
            return
        tool = self.known.get(call["name"])
        if tool is None:
            self.reply = self._repair(
                f"There is no tool {call['name']!r}. Use one you were given, "
                f"or {FIND_TOOLS}."
            )
            return
        async for event in self._use(tool, args):
            yield event

    async def _use(
        self, tool: tools_lib.Tool, args: dict[str, Any]
    ) -> AsyncIterator[Event]:
        """Calls a tool the model chose and reports it, as `_call` says."""
        try:
            made, stopped = await self._make(tool, args)
        except core_lib.BloomError as e:
            async for event in self._refused(tool, args, e):
                yield event
            return
        yield ToolCall(
            id=made.id,
            name=made.tool,
            title=made.title,
            args=made.args,
            risk=made.risk,
        )
        if stopped and made.status == "awaiting_approval":
            await self._withdraw(made)
        else:
            async for event in self._settle(made):
                yield event
        if stopped:
            raise asyncio.CancelledError

    async def _make(
        self, tool: tools_lib.Tool, args: dict[str, Any]
    ) -> tuple[tools_lib.Call, bool]:
        """Asks core to make a call; says whether the run was stopped.

        Core may be running the tool once asked, so a stop waits for its
        answer: what ran is never left out of the run's events.

        Raises:
            bloom_sdk.BloomError: Core refused the call.
            asyncio.CancelledError: Stopped, and core refused it.
        """
        calling = asyncio.ensure_future(
            self.app.tools.call(self.user, tool.name, args, run_id=self.run_id)
        )
        try:
            return await asyncio.shield(calling), False
        except asyncio.CancelledError:
            try:
                return await calling, True
            except core_lib.BloomError as e:
                raise asyncio.CancelledError from e

    async def _refused(
        self,
        tool: tools_lib.Tool,
        args: dict[str, Any],
        error: core_lib.BloomError,
    ) -> AsyncIterator[Event]:
        """Reports a call core refused, and what the model is told."""
        if error.code == DELEGATION_INVALID:
            self.reply = _expired()
        elif error.code == "invalid_arguments":
            self.reply = self._repair(str(error))
        elif error.status not in (403, 404):
            self.reply = Error(
                code=error.code or "tool_error", detail=str(error)
            )
        else:
            local = uuid.uuid4().hex
            yield ToolCall(
                id=local,
                name=tool.name,
                title=tool.title,
                args=args,
                risk=tool.risk,
            )
            self.reply = f"Refused: {error}"
            yield ToolResult(
                id=local,
                status="denied",
                summary=str(error),
                content=self.reply,
            )

    async def _withdraw(self, made: tools_lib.Call) -> None:
        """Takes back a call that waits for approval: the run stopped."""
        # Answered meanwhile, or core is gone: then it expires anyway.
        with contextlib.suppress(core_lib.BloomError):
            await self.app.tools.withdraw(self.user, made.id)

    async def _settle(self, made: tools_lib.Call) -> AsyncIterator[Event]:
        """Waits for a call's approval if it needs one, and reports it."""
        if made.status in ("awaiting_approval", "running"):
            if made.status == "awaiting_approval":
                yield ApprovalRequired(
                    id=made.id,
                    expires_at=made.expires_at,
                    target=made.target,
                    about=made.about,
                )
            try:
                made = await self.app.tools.wait(self.user, made)
            except asyncio.CancelledError:
                if made.status == "awaiting_approval":
                    await self._withdraw(made)
                raise
            except core_lib.BloomError as e:
                self.reply = (
                    _expired()
                    if e.code == DELEGATION_INVALID
                    else Error(code=e.code or "tool_error", detail=str(e))
                )
                return
        if made.status == "ok":
            result, preview = _split_preview(made.result)
            self.reply = _for_model(result, self.result_chars)
            yield ToolResult(
                id=made.id,
                status="ok",
                summary=_summary(result),
                content=self.reply,
                preview=preview,
            )
            return
        status = (
            made.status if made.status in ("denied", "expired") else "error"
        )
        error = made.error or status
        self.reply = {
            "denied": f"The user did not allow this call: {error}",
            "expired": "Nobody approved this call in time, so it did not run.",
        }.get(status, f"The tool failed: {error}")
        yield ToolResult(
            id=made.id,
            status=status,
            summary=_summary(error),
            content=self.reply,
        )

    async def _find_for_model(self, query: str) -> str:
        try:
            found = await self._find(query)
        except core_lib.BloomError as e:
            return f"Looking for tools failed: {e}"
        if not found:
            return "No tool matches. Answer without one."
        return json.dumps(
            [
                {"name": tools_lib.openai_name(tool.name), "does": tool.title}
                for tool in found
            ]
        )

    def _repair(self, problem: str) -> str | Error:
        """Gives the model one chance per run to fix a call."""
        if self.repaired:
            return Error(
                code="invalid_tool_arguments",
                detail=f"The model could not call a tool correctly: {problem}",
            )
        self.repaired = True
        return f"Error: {problem} Fix the call and try again."


def _readable(arguments: str) -> str:
    """A call's arguments as the engine may be sent them again.

    Engines parse the arguments of every call in the history (llama-server
    answers 500 when one is not JSON), so arguments the model broke go back
    as none; the tool's reply tells the model what was wrong.
    """
    try:
        json.loads(arguments or "{}")
    except ValueError:
        return "{}"
    return arguments


def _add_user(conversation: list[dict[str, Any]], content: Any) -> None:
    """Adds a user message, joined to one it would follow.

    Some chat templates refuse two user messages in a row.
    """
    last = conversation[-1]
    if last["role"] != "user":
        conversation.append({"role": "user", "content": content})
    elif isinstance(last["content"], str) and isinstance(content, str):
        conversation[-1] = {
            **last,
            "content": f"{last['content']}\n\n{content}",
        }
    else:
        parts = [*_parts(last["content"]), *_parts(content)]
        conversation[-1] = {**last, "content": parts}


def _parts(content: Any) -> list[Any]:
    """Message content as a list of parts, OpenAI-style."""
    if isinstance(content, list):
        return content
    return [{"type": "text", "text": content}]


def _expired() -> Error:
    return Error(
        code=DELEGATION_INVALID,
        detail="The assistant may act for you only for a while after you "
        "last used it, and that time ran out. Continue to let it go on.",
    )


def _gather(calls: list[dict[str, str]], pieces: list[dict[str, Any]]) -> None:
    """Adds streamed pieces of tool calls to the calls being written."""
    for piece in pieces:
        index = piece.get("index", len(calls))
        while len(calls) <= index:
            calls.append({"id": uuid.uuid4().hex, "name": "", "arguments": ""})
        call = calls[index]
        if piece.get("id"):
            call["id"] = piece["id"]
        function = piece.get("function") or {}
        call["name"] += function.get("name") or ""
        call["arguments"] += function.get("arguments") or ""
