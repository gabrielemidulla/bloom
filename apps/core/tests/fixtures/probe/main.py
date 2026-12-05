"""A module for core's tests: it reports what it sees."""

import dataclasses
import datetime
import os

import bloom_sdk
from bloom_sdk import items
import fastapi
import pydantic


class Settings(pydantic.BaseModel):
    """Settings with a constraint, to test validation."""

    count: int = pydantic.Field(1, ge=0)


app = bloom_sdk.Module(settings=Settings)


@app.get("/whoami")
async def whoami(
    request: fastapi.Request, user: bloom_sdk.User
) -> dict[str, object]:
    """Returns the user and the headers core sent."""
    return {
        "user": user.__dict__,
        "headers": dict(request.headers),
        "settings": (await app.settings()).model_dump(),
    }


@app.post("/crash")
def crash() -> None:
    """Exits at once, as a crash would."""
    os._exit(3)


@app.post("/chat")
async def chat() -> dict[str, str]:
    """Asks the writer slot."""
    return {"text": await app.models.chat("writer", "Hi")}


@app.post("/transcribe")
async def transcribe() -> dict[str, str]:
    """Asks the ears slot."""
    return {"text": await app.models.transcribe("ears", b"RIFF")}


@app.post("/chat-unknown")
async def chat_unknown() -> dict[str, str]:
    """Asks a slot the module did not declare."""
    return {"text": await app.models.chat("nope", "Hi")}


@app.post("/publish")
async def publish(user: bloom_sdk.User) -> None:
    """Publishes an event for the caller only."""
    await app.events.publish("probe.ping", {"n": 1}, user_id=user.id)


@app.websocket("/ws")
async def echo(socket: fastapi.WebSocket) -> None:
    """Echoes text, prefixed with the user id."""
    await socket.accept()
    user_id = socket.headers.get("x-bloom-user-id")
    async for text in socket.iter_text():
        await socket.send_text(f"{user_id}:{text}")


@app.tool(risk="read")
async def whisper(user: bloom_sdk.User, text: str) -> dict[str, str]:
    """Says text back, with who asked."""
    return {"text": text, "user": user.id}


@app.tool(risk="write")
async def remember(text: str) -> dict[str, str]:
    """Pretends to save text."""
    return {"saved": text}


@app.get("/tools")
async def search_tools(user: bloom_sdk.User, q: str = "") -> list[dict]:
    """Searches tools for the caller, as an agent would."""
    return [tool.model_dump() for tool in await app.tools.search(user, q)]


@app.post("/tools/{name}")
async def call_tool(
    name: str, request: fastapi.Request, user: bloom_sdk.User
) -> dict:
    """Calls a tool for the caller, or with another delegation."""
    body = await request.json()
    if "delegation" in body:
        user = dataclasses.replace(user, delegation=body["delegation"])
    try:
        call = await app.tools.call(
            user, name, body.get("args", {}), run_id=body.get("run_id")
        )
    except bloom_sdk.BloomError as e:
        return {"code": e.code, "status": e.status}
    return call.model_dump(mode="json")


@app.post("/delegation")
async def delegation(user: bloom_sdk.User) -> dict[str, str]:
    """Returns the caller's delegation, to test misuse of it."""
    return {"delegation": user.delegation}


# The probe's items: one per user, renamed and deleted in memory.
_titles: dict[str, str] = {}


@app.items.list
async def probes(
    user: bloom_sdk.UserInfo, q: str, limit: int, cursor: str | None
) -> items.Page:
    """Lists one item, titled after what was asked."""
    title = _titles.get(user.id, f"{q or 'all'} {limit} {cursor}")
    return items.Page(
        items=[
            items.Item(
                id="1",
                title=title,
                path="/p/1",
                updated_at=datetime.datetime.now(datetime.UTC),
                state="working",
            )
        ]
    )


@app.items.rename
async def rename_probe(
    user: bloom_sdk.UserInfo, item_id: str, title: str
) -> None:
    """Renames the item, if it is the one."""
    if item_id != "1":
        raise bloom_sdk.ProblemError(404, "probe_not_found", "No such probe.")
    _titles[user.id] = title


@app.post("/items/touch", status_code=204)
async def touch_items(user: bloom_sdk.User) -> None:
    """Says the caller's items changed."""
    await app.items.changed(user.id)
