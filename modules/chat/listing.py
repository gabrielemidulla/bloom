"""How conversations are listed, searched and titled in the sidebar."""

import re
from typing import Any

import bloom_sdk
from bloom_sdk import db as db_lib
from bloom_sdk import items

# A conversation is titled with the start of its first question until the
# model names it.
_TITLE_CHARS = 40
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
# What the assistant said or did: a chat with one its user has not seen is
# unread. Titles and states are not news.
_NEWS = "('delta', 'done', 'error', 'tool_call', 'tool_result')"
# Listed: titled, with something said in it.
_LISTED = (
    "c.user_id = ? AND c.title != '' AND "
    "EXISTS (SELECT 1 FROM events e WHERE e.conversation_id = c.id)"
)
# Waits for its user, as `_item_state` says `needs_you`.
_NEEDS_YOU = (
    "(c.state = 'waiting' OR "
    "(c.state = 'stopped' AND c.reason IN ('interrupted', 'authority')))"
)


async def page(
    db: db_lib.Database, user_id: str, q: str, limit: int, cursor: str | None
) -> items.Page:
    """A page of a user's conversations, as `list_chats` says."""
    words = q.split()
    patterns = [f"%{_escape(word)}%" for word in words]
    offset = int(cursor) if cursor and cursor.isdigit() else 0
    # Those with more of the words in their title first.
    in_title = "".join("(c.title LIKE ? ESCAPE '\\') + " for _ in words)
    if words:
        in_title += "0 DESC, "
    text = (
        "coalesce(json_extract(e.data, '$.text'), "
        "json_extract(e.data, '$.message'))"
    )
    said = "e.conversation_id = c.id AND e.type IN ('message', 'done')"
    matches = "".join(
        " AND (c.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM events "
        f"e WHERE {said} AND {text} LIKE ? ESCAPE '\\'))"
        for _ in words
    )
    latest = (
        f"(SELECT {text} FROM events e WHERE {said} {{}}"
        "ORDER BY e.seq DESC LIMIT 1)"
    )
    # With a query, the latest message with its first word, if one has it.
    found = latest.format(f"AND {text} LIKE ? ESCAPE '\\' ")
    snippet = (
        f"coalesce({found}, {latest.format('')})"
        if words
        else latest.format("")
    )
    rows = await db.fetchall(
        f"SELECT c.id, c.title, c.updated_at, c.state, c.reason, "
        f"c.read_seq, {snippet} AS snippet, (SELECT max(seq) FROM events "
        f"WHERE conversation_id = c.id AND type IN {_NEWS}) AS news_seq "
        f"FROM conversations c WHERE {_LISTED}{matches} "
        f"ORDER BY {in_title}c.updated_at DESC, c.id LIMIT ? OFFSET ?",
        (
            *patterns[:1],
            user_id,
            *[pattern for pattern in patterns for _ in range(2)],
            *patterns,
            limit + 1,
            offset,
        ),
    )
    counted = await db.fetchone(
        f"SELECT count(*) AS n FROM conversations c WHERE {_LISTED} "
        f"AND {_NEEDS_YOU}",
        (user_id,),
    )
    assert counted is not None  # A count always has its row.
    return items.Page(
        items=[
            items.Item(
                id=row["id"],
                title=row["title"],
                path=f"/c/{row['id']}",
                updated_at=row["updated_at"],
                # A question alone says no more than the title it gave.
                snippet=None
                if not row["snippet"] or excerpt(row["snippet"]) == row["title"]
                else _snippet(row["snippet"], words),
                state=_item_state(row),
            )
            for row in rows[:limit]
        ],
        next_cursor=str(offset + limit) if len(rows) > limit else None,
        needs_you=counted["n"],
    )


def _item_state(row: dict[str, Any]) -> items.State | None:
    state, reason = row["state"], row["reason"]
    if state in ("queued", "working"):
        return "working"
    if state == "waiting" or (
        state == "stopped" and reason in ("interrupted", "authority")
    ):
        return "needs_you"
    if state == "failed":
        return "failed"
    if (row["news_seq"] or 0) > row["read_seq"]:
        return "unread"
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


async def title(models: Any, slot: str, question: str, answer: str) -> str:
    """Asks the model to name a conversation after its question.

    Args:
        models: The module's models.
        slot: The model slot that names it.
        question: The first question.
        answer: Its answer, which a title must not repeat.

    Returns:
        A title of a few words in sentence case, or empty if the model gave
        none that fits.
    """
    try:
        text = await models.chat(
            slot,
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
    # Small models may repeat the answer's start or the prompt instead.
    if not title or _plain(answer).startswith(_plain(title)):
        return ""
    if _plain(title) in _plain(_TITLE_PROMPT):
        return ""
    return title[0].upper() + title[1:]


def _plain(text: str) -> str:
    """Text without marks, case or spacing, to compare with other text."""
    return " ".join(re.sub(r"[*_`#>\"'“”]", "", text).split()).casefold()


def excerpt(text: str) -> str:
    """The start of a message's first line, as a title."""
    line = next(iter(text.strip().splitlines()), "")
    if len(line) <= _TITLE_CHARS:
        return line
    return line[: _TITLE_CHARS - 1].rstrip() + "…"
