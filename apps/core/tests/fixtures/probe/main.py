"""A module for core's tests: it reports what it sees."""

import os

import bloom_sdk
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
