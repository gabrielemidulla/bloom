"""Asker: calls one tool for the user, as an assistant would."""

from typing import Any

import bloom_sdk
import pydantic

app = bloom_sdk.Module(title="Asker")


class Ask(pydantic.BaseModel):
    """The tool to call and its arguments."""

    tool: str
    args: dict[str, Any] = {}


@app.post("/ask")
async def ask(body: Ask, user: bloom_sdk.User) -> dict[str, Any]:
    """Calls the tool for the user and returns the call without waiting."""
    call = await app.tools.call(user, body.tool, body.args)
    return call.model_dump(mode="json")
