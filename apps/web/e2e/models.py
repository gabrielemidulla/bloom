"""A model manager for the e2e suite: a slow storyteller in front of a fake.

Chat completions are scripted by the last user message, so a test can catch
the assistant at work: "story" streams about 50 words over some 20 seconds;
"steps" reads the system's info; "turn off" asks to turn the Hello module
off, a step that needs you; "reload" first loads again for some 10 seconds,
saying why, as the manager does when another model took its memory.
Anything else gets a short answer at once. Every
other request goes to the model manager at `BLOOM_E2E_UPSTREAM` (core's
tests' `tests/fake_models.py`, or a real one).

Run with core's environment:
`uv run --project apps/core uvicorn --app-dir apps/web/e2e models:app`.
"""

import asyncio
from collections.abc import AsyncIterator
import json
import os
from typing import Any
import uuid

import fastapi
import httpx
from starlette import background

app = fastapi.FastAPI()
_upstream = httpx.AsyncClient(
    base_url=os.environ["BLOOM_E2E_UPSTREAM"], timeout=None
)

_STORY = (
    "Once upon a time a small server lived under a desk. Every night it "
    "listened to the fans hum and counted the stars it could not see. One "
    "morning someone asked it a question and closed the lid before it could "
    "answer, so it kept on thinking, word by word."
)
# One word every 400 ms: long enough for a test to stop or steer it.
_STORY_WORD_S = 0.4
_RELOADED = (
    "Loading again, because FLUX.2 klein needed the memory it was using."
)
_RELOAD_S = 10


def _chunk(delta: dict[str, Any]) -> str:
    return f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n"


def _call(name: str, arguments: dict[str, Any]) -> str:
    call = {
        "index": 0,
        "id": uuid.uuid4().hex,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }
    return _chunk({"tool_calls": [call]})


async def _words(text: str, seconds: float) -> AsyncIterator[str]:
    for index, word in enumerate(text.split(" ")):
        yield _chunk({"content": (" " if index else "") + word})
        await asyncio.sleep(seconds)


@app.post("/v1/chat/completions")
async def chat(body: dict[str, Any]) -> Any:
    """Answers by the script the last user message picks."""
    messages = body["messages"]
    last = max(i for i, m in enumerate(messages) if m["role"] == "user")
    question = str(messages[last]["content"]).lower()
    if not body.get("stream"):
        # A title.
        title = "A story" if "story" in question else "A quick question"
        message = {"role": "assistant", "content": title}
        return {"choices": [{"message": message}]}
    offered = [tool["function"]["name"] for tool in body.get("tools") or []]
    disable = next((name for name in offered if "disable" in name), None)
    info = next((name for name in offered if "system_info" in name), None)
    called = [
        call["function"]["name"]
        for message in messages[last:]
        for call in message.get("tool_calls") or []
    ]

    async def stream() -> AsyncIterator[str]:
        if "reload" in question:
            notes = [{"code": "reloaded", "message": _RELOADED}]
            loading = {"model": "Qwen4", "notes": notes}
            chunk = {"choices": [], "loading": loading}
            yield f"data: {json.dumps(chunk)}\n\n"
            await asyncio.sleep(_RELOAD_S)
        if "story" in question:
            async for piece in _words(_STORY, _STORY_WORD_S):
                yield piece
        elif "steps" in question and info and not called:
            yield _call(info, {})
        elif "turn off" in question and disable and disable not in called:
            yield _call(disable, {"module_id": "hello"})
        elif "turn off" in question and not called:
            # Not offered at first: the assistant looks for it.
            yield _call("find_tools", {"query": "turn off a module"})
        else:
            async for piece in _words("Sure, here you are.", 0.02):
                yield piece
        yield "data: [DONE]\n\n"

    return fastapi.responses.StreamingResponse(
        stream(), media_type="text/event-stream"
    )


@app.api_route(
    "/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"]
)
async def forward(path: str, request: fastapi.Request) -> Any:
    """Passes the request to the upstream model manager as it came."""
    sent = _upstream.build_request(
        request.method,
        f"/{path}",
        params=request.query_params,
        headers={
            key: value
            for key, value in request.headers.items()
            if key.lower() not in {"host", "content-length"}
        },
        content=await request.body(),
    )
    response = await _upstream.send(sent, stream=True)
    return fastapi.responses.StreamingResponse(
        response.aiter_raw(),
        status_code=response.status_code,
        headers={
            key: value
            for key, value in response.headers.items()
            if key.lower() not in {"content-length", "transfer-encoding"}
        },
        background=background.BackgroundTask(response.aclose),
    )
