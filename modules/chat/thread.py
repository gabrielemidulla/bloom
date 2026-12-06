"""A conversation's thread as the assistant reads it, from its log.

Pure: what was said and read, what is left unread, and what the model is
shown.
"""

from collections.abc import Sequence
import json
from typing import Any

from bloom_sdk import agent
from bloom_sdk import tools

import eventlog

# How much of a conversation the model is shown, in characters: enough to
# follow it, little enough for the small models a laptop runs.
_HISTORY_CHARS = 16_000
# What the model is told for a call the run left when it stopped.
UNFINISHED = "This call was stopped before it finished; it may have run."


def visible(entries: Sequence[eventlog.Entry]) -> list[eventlog.Entry]:
    """The events not taken back by a `rewind`."""
    kept: list[eventlog.Entry] = []
    for entry in entries:
        if isinstance(entry.event, eventlog.Rewind):
            to = entry.event.to
            kept = [other for other in kept if other.seq < to]
        else:
            kept.append(entry)
    return kept


def last_message(entries: Sequence[eventlog.Entry]) -> int | None:
    """The `seq` of the last message the assistant read, if any."""
    return next(
        (
            entry.seq
            for entry in reversed(visible(entries))
            if isinstance(entry.event, eventlog.UserMessage)
        ),
        None,
    )


def unread(entries: Sequence[eventlog.Entry]) -> list[eventlog.UserMessage]:
    """Messages queued while the assistant worked that it never read."""
    read = {
        entry.event.id
        for entry in entries
        if isinstance(entry.event, eventlog.UserMessage)
    }
    return [
        eventlog.UserMessage(
            id=entry.event.id,
            text=entry.event.text,
            thinking=entry.event.thinking,
        )
        for entry in visible(entries)
        if isinstance(entry.event, eventlog.Queued)
        and entry.event.id not in read
    ]


def thinking(
    entries: Sequence[eventlog.Entry], asked: str | None
) -> bool | None:
    """Whether a run's answer may think, as the message it answers says.

    That is the message `asked` that started it, when the person sent one:
    an edit sent with messages still unread from before keeps its own
    setting, though those come after it. Otherwise (Continue, or answering
    what was sent meanwhile) it is the newest message, read or not yet:
    the run reads the unread ones before its first step. A message read
    later, at a step boundary, does not change how the run answers.
    """
    said = [
        entry.event
        for entry in visible(entries)
        if isinstance(entry.event, eventlog.UserMessage)
    ] + unread(entries)
    chosen = next((m for m in said if m.id == asked), None)
    if chosen is None and said:
        chosen = said[-1]
    return chosen.thinking if chosen else None


def open_calls(entries: Sequence[eventlog.Entry]) -> set[str]:
    """Tool calls with no result: their run stopped meanwhile."""
    calls: set[str] = set()
    for entry in entries:
        if isinstance(entry.event, agent.ToolCall):
            calls.add(entry.event.id)
        elif isinstance(entry.event, agent.ToolResult):
            calls.discard(entry.event.id)
    return calls


def history(entries: Sequence[eventlog.Entry]) -> list[dict[str, Any]]:
    """The conversation as the model reads it: the latest of it that fits.

    Messages, the assistant's answers, and the tools it called with what it
    was told of them; a call left unfinished says so.
    """
    groups: list[list[dict[str, Any]]] = []
    text = ""
    calls: dict[str, list[dict[str, Any]]] = {}

    def settle() -> None:
        for call_id, group in calls.items():
            group.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": UNFINISHED,
                }
            )
        calls.clear()

    def end_text() -> None:
        nonlocal text
        if text.strip():
            groups.append([{"role": "assistant", "content": text.strip()}])
        text = ""

    for entry in visible(entries):
        event = entry.event
        match event:
            case eventlog.UserMessage():
                settle()
                end_text()
                groups.append([{"role": "user", "content": event.text}])
            case agent.Delta():
                settle()
                text += event.text
            case agent.ToolCall():
                settle()
                group = [
                    {
                        "role": "assistant",
                        "content": text.strip() or None,
                        "tool_calls": [
                            {
                                "id": event.id,
                                "type": "function",
                                "function": {
                                    "name": tools.openai_name(event.name),
                                    "arguments": json.dumps(event.args),
                                },
                            }
                        ],
                    }
                ]
                text = ""
                groups.append(group)
                calls[event.id] = group
            case agent.ToolResult() if event.id in calls:
                calls.pop(event.id).append(
                    {
                        "role": "tool",
                        "tool_call_id": event.id,
                        "content": event.content or event.summary,
                    }
                )
            case eventlog.RunState(state="done" | "stopped" | "failed"):
                end_text()
    settle()
    end_text()
    history: list[dict[str, Any]] = []
    size = 0
    for group in reversed(groups):
        size += sum(len(message.get("content") or "") for message in group)
        if history and size > _HISTORY_CHARS:
            break
        # A question that got no answer leaves two user messages in a row,
        # which some chat templates refuse: join them.
        first = group[0]
        if (
            history
            and len(group) == 1
            and first["role"] == "user"
            and history[0]["role"] == "user"
        ):
            later = history[0]["content"]
            history[0] = {
                "role": "user",
                "content": f"{first['content']}\n\n{later}",
            }
        else:
            history[:0] = group
    return history
