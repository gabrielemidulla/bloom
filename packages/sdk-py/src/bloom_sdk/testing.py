"""Test a module without Bloom core: a fake core answers the module's calls.

    from bloom_sdk import testing

    import main


    def test_poem(tmp_path):
        core = testing.FakeCore(main.app, tmp_path)
        core.on(
            "POST",
            "/inference/v1/chat/completions",
            lambda request: testing.chat_reply("Roses are red..."),
        )
        with core.client() as client:
            poem = client.post("/poem", json={"topic": "roses"}).json()
        assert poem["text"] == "Roses are red..."

Fake tools with `FakeCore.tool`, and a model that calls one with
`chat_stream_tool_call`:

        core.tool("core.list_modules", [{"id": "chat"}])
        core.on("POST", "/inference/v1/chat/completions", model)

Run tests from the module's directory, where its `migrations/` are.
"""

import asyncio
import base64
from collections.abc import Awaitable, Callable, Iterable, Sequence
import datetime
import http
import json
import pathlib
import re
from typing import Any, Literal
import urllib.parse
import uuid

from fastapi import testclient
import httpx

from bloom_sdk import app as app_lib
from bloom_sdk import db as db_lib
from bloom_sdk import tools as tools_lib
from bloom_sdk import users

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]

USER = users.UserInfo(
    id="00000000-0000-0000-0000-000000000001",
    name="Ada Lovelace",
    email="ada@example.com",
    role="member",
    delegation="fake-delegation",
)
"""The user `FakeCore.client` calls the module as, unless told otherwise."""


class FakeCore:
    """Stands in for core: answers a module's calls and remembers them.

    Attributes:
        app: The module under test.
        requests: Every request the module sent to core, in order.
        settings: What `app.settings()` returns, as JSON; empty means the
            defaults. `app.save_settings` updates it.
        tool_calls: Every call of a fake tool: `name`, `args`, `run_id`.
        withdrawn: The ids of the calls the module took back.
        contexts: The context window of each slot's model, in tokens, as
            `app.models.context` returns it; None for a slot not in it.
        images: What each image slot's model can do, as the catalog's
            `image` block with `model`, `model_name` and `variant`: what
            `app.models.image` returns.
    """

    def __init__(self, app: app_lib.Module, data_dir: pathlib.Path) -> None:
        """Points a module at this fake core and an empty data directory.

        Args:
            app: The module's app.
            data_dir: Its data directory for the test, e.g. `tmp_path`.
        """
        self.requests: list[httpx.Request] = []
        self.settings: dict[str, object] = {}
        self.tool_calls: list[dict[str, Any]] = []
        self.withdrawn: list[str] = []
        self.contexts: dict[str, int] = {}
        self.images: dict[str, dict[str, Any]] = {}
        self._routes: dict[tuple[str, str], Handler] = {}
        self._tools: dict[str, tools_lib.Tool] = {}
        self.app = app
        app.data_dir = data_dir
        app.db = db_lib.Database(data_dir / "module.sqlite3")
        app.core.url = "http://core.test"
        app.core.token = "module-token"
        self.on("GET", "/module/settings", lambda _: _json(self.settings))
        self.on("PUT", "/module/settings", self._save_settings)
        self.on("GET", "/tools", self._search_tools)
        self.on("GET", "/module/models", self._model_plan)
        self.on("POST", "/module/busy", _hold)
        self.on(
            "POST",
            "/module/items/changed",
            lambda _: httpx.Response(http.HTTPStatus.NO_CONTENT),
        )

    def on(self, method: str, path: str, handler: Handler) -> None:
        """Answers the module's `method path` calls with a handler.

        Args:
            method: The HTTP method, e.g. `"POST"`.
            path: The path under core's `/api/v1`, e.g.
                `"/inference/v1/chat/completions"`.
            handler: Gets the request, returns the response; it may be
                async, e.g. to answer slowly.
        """
        self._routes[(method, path)] = handler

    def tool(  # noqa: PLR0913 (a fake tool's every trait, by keyword)
        self,
        name: str,
        result: Any = None,
        *,
        risk: tools_lib.Risk = "read",
        title: str = "",
        description: str = "",
        input_schema: dict[str, Any] | None = None,
        approval: Literal["approved", "denied", "expired", "pending"]
        | None = None,
        refuse: str | None = None,
    ) -> None:
        """Fakes a tool, as `app.tools` and agents see it.

        Args:
            name: Its name, e.g. `"core.list_modules"`.
            result: What it returns; a function of the arguments, or the
                value itself. A function may raise `ToolError`.
            risk: Its risk.
            title: Its title; the name if empty.
            description: Its description.
            input_schema: Its arguments' schema; any object if None.
                Arguments that do not fit are refused with
                `invalid_arguments`, as core does.
            approval: Make each call wait for the user, who then approves,
                denies, or lets it expire; or, `pending`, never answers
                until the module withdraws it.
            refuse: Refuse every call with this code and 403, e.g.
                `permission_denied`.
        """
        schema = input_schema or {"type": "object"}
        self._tools[name] = tools_lib.Tool(
            name=name,
            title=title or name,
            description=description,
            input_schema=schema,
            permission="modules:use",
            risk=risk,
            source="core",
        )

        def call(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            args = body.get("args") or {}
            self.tool_calls.append(
                {"name": name, "args": args, "run_id": body.get("run_id")}
            )
            if refuse:
                return problem(403, refuse, f"Refused: {name} ({refuse}).")
            missing = [
                key for key in schema.get("required", []) if key not in args
            ]
            if missing:
                return problem(
                    422,
                    "invalid_arguments",
                    f"The arguments do not fit {name}'s input schema: "
                    f"{missing[0]!r} is a required property.",
                )
            record = {
                "id": uuid.uuid4().hex,
                "tool": name,
                "title": title or name,
                "description": description,
                "about": description,
                # Core names it from ids; a fake, by its first text.
                "target": next(
                    (v for v in args.values() if isinstance(v, str)), None
                ),
                "risk": risk,
                "args": args,
                "run_id": body.get("run_id"),
            }
            if approval is None:
                return _json(record | _run(result, args))
            ended = record | (
                _run(result, args)
                if approval == "approved"
                else {"status": approval, "error": f"It was {approval}."}
            )

            async def wait(_: httpx.Request) -> httpx.Response:
                if approval != "pending":
                    return _json(ended)
                # As core holds a `wait`, briefly.
                await asyncio.sleep(0.05)
                if record["id"] in self.withdrawn:
                    return _json(record | {"status": "denied"})
                return _json(record | {"status": "awaiting_approval"})

            self.on("GET", f"/tools/calls/{record['id']}", wait)
            self.on(
                "POST",
                f"/tools/calls/{record['id']}/withdraw",
                lambda _: self._withdraw(record),
            )
            expires = datetime.datetime.now(datetime.UTC).isoformat()
            return httpx.Response(
                http.HTTPStatus.ACCEPTED,
                json=record
                | {"status": "awaiting_approval", "expires_at": expires},
            )

        self.on("POST", f"/tools/{name}/calls", call)

    def _withdraw(self, record: dict[str, Any]) -> httpx.Response:
        if record["id"] in self.withdrawn:
            return problem(
                http.HTTPStatus.CONFLICT,
                "not_awaiting_approval",
                "This call is denied, so it cannot be taken back.",
            )
        self.withdrawn.append(record["id"])
        return _json(
            record
            | {"status": "denied", "error": "The assistant took it back."}
        )

    def _search_tools(self, request: httpx.Request) -> httpx.Response:
        words = re.findall(
            r"[a-z0-9]+", request.url.params.get("q", "").lower()
        )
        limit = int(request.url.params.get("limit", "20"))
        found = [
            tool
            for tool in sorted(self._tools.values(), key=lambda t: t.name)
            if not words
            or any(
                word in f"{tool.name} {tool.title} {tool.description}".lower()
                for word in words
            )
        ]
        return _json([tool.model_dump() for tool in found[:limit]])

    def client(self, user: users.UserInfo = USER) -> testclient.TestClient:
        """Returns a client calling the module as core would, for a user.

        Use it as a context manager: that runs the module's startup,
        including its migrations. To call as someone else, pass
        `headers=testing.headers(other_user)` to a request.

        Args:
            user: Who the requests are made for.
        """
        # The module closes its client to core on shutdown; each test
        # client gets a fresh one.
        self.app.core._client = httpx.AsyncClient(
            base_url="http://core.test/api/v1",
            headers={"Authorization": "Bearer module-token"},
            transport=httpx.MockTransport(self._handle),
        )
        return testclient.TestClient(self.app, headers=headers(user))

    def _handle(
        self, request: httpx.Request
    ) -> httpx.Response | Awaitable[httpx.Response]:
        self.requests.append(request)
        path = request.url.path.removeprefix("/api/v1")
        handler = self._routes.get((request.method, path))
        if handler is None:
            return problem(
                http.HTTPStatus.NOT_FOUND,
                "not_found",
                f"The fake core has no answer for {request.method} {path}. "
                "Add one with FakeCore.on.",
            )
        return handler(request)

    def _model_plan(self, _: httpx.Request) -> httpx.Response:
        return _json(
            {
                "slots": [
                    {"slot": slot, "context": context}
                    for slot, context in self.contexts.items()
                ]
                + [
                    {
                        "slot": slot,
                        "context": None,
                        "model": image["model"],
                        "model_name": image["model_name"],
                        "variant": image["variant"],
                        "image": image,
                    }
                    for slot, image in self.images.items()
                ]
            }
        )

    def _save_settings(self, request: httpx.Request) -> httpx.Response:
        self.settings = json.loads(request.content)
        return _json(self.settings)


class ToolError(Exception):
    """Raised by a fake tool's result function: the call ends in `error`."""


async def _hold(_: httpx.Request) -> httpx.Response:
    """Holds `app.busy()`'s call open, as core does, until it is ended."""
    await asyncio.Event().wait()
    return httpx.Response(http.HTTPStatus.NO_CONTENT)


def _run(result: Any, args: dict[str, Any]) -> dict[str, Any]:
    try:
        value = result(args) if callable(result) else result
    except ToolError as e:
        return {"status": "error", "error": str(e)}
    return {"status": "ok", "result": value}


def headers(user: users.UserInfo) -> dict[str, str]:
    """Returns the headers with which core tells a module who is calling."""
    sent = {
        "X-Bloom-User-Id": user.id,
        "X-Bloom-User-Name": urllib.parse.quote(user.name),
        "X-Bloom-User-Email": urllib.parse.quote(user.email),
        "X-Bloom-User-Role": user.role,
    }
    if user.delegation:
        sent["X-Bloom-Delegation"] = user.delegation
    return sent


def _json(data: object) -> httpx.Response:
    return httpx.Response(http.HTTPStatus.OK, json=data)


def chat_reply(text: str) -> httpx.Response:
    """Returns a chat completion answering `text`."""
    return _json({"choices": [{"message": {"content": text}}]})


def chat_stream_reply(
    pieces: Iterable[str],
    reasoning: Iterable[str] = (),
    loading: dict[str, Any] | None = None,
) -> httpx.Response:
    """Returns a streamed chat completion that writes `pieces` in turn.

    Args:
        pieces: The answer, in pieces.
        reasoning: What a reasoning model thinks first, in pieces.
        loading: What the model manager says first while the model loads
            (`{"model": ..., "notes": [...]}`), if it does.
    """
    events = [{"choices": [], "loading": loading}] if loading else []
    events += [
        {"choices": [{"delta": {"reasoning_content": piece}}]}
        for piece in reasoning
    ] + [{"choices": [{"delta": {"content": piece}}]} for piece in pieces]
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(
        http.HTTPStatus.OK,
        content=f"{body}data: [DONE]\n\n".encode(),
        headers={"content-type": "text/event-stream"},
    )


def chat_stream_tool_call(
    name: str, args: dict[str, Any], text: str = ""
) -> httpx.Response:
    """Returns a streamed chat completion that calls a tool.

    Args:
        name: The tool's name, e.g. `"core.list_modules"`, or `find_tools`.
        args: The arguments the model writes.
        text: Text the model writes before the call.
    """
    call = {
        "index": 0,
        "id": f"call_{uuid.uuid4().hex[:8]}",
        "type": "function",
        "function": {
            "name": tools_lib.openai_name(name),
            "arguments": json.dumps(args),
        },
    }
    events = [{"choices": [{"delta": {"content": text}}]}] if text else []
    events.append({"choices": [{"delta": {"tool_calls": [call]}}]})
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(
        http.HTTPStatus.OK,
        content=f"{body}data: [DONE]\n\n".encode(),
        headers={"content-type": "text/event-stream"},
    )


# A two-pixel WebP, a preview as the model manager sends one.
PREVIEW = (
    b"RIFF\x1e\x00\x00\x00WEBPVP8L\x11\x00\x00\x00/\x01@\x00\x00\x07P"
    b"\xd0\xe2\x15\xb9\xff\x81\x88\xe8\x7f\x00\x00"
)


def image_reply(
    picture: bytes = b"\x89PNG\r\n\x1a\n",
    previews: Sequence[tuple[int, int, int]] = (),
    **made: object,
) -> httpx.Response:
    """Returns a streamed image generation, as `generate_image` reads it.

    Args:
        picture: The picture's bytes.
        previews: A preview (`PREVIEW`) to send for each `(pass, step,
            total_steps)`, after the progress event, as the model manager
            sends them to a call that asks for previews.
        **made: What made it, over a one-step `sdxs-512` square at seed 1:
            `seed`, `size` (`WxH`), `steps`, `model`, `variant`,
            `cfg_scale`, `guidance`, `strength`, `sampler`, `scheduler`,
            `notes` (each `{"code", "message"}`).
    """
    completed = {
        "type": "image_generation.completed",
        "b64_json": base64.b64encode(picture).decode(),
        "seed": 1,
        "size": "512x512",
        "steps": 1,
        "model": "sdxs-512",
        "variant": "sdxs-512",
        "cfg_scale": 1.0,
        "guidance": None,
        "strength": None,
        "sampler": None,
        "scheduler": None,
    }
    events = [
        {"type": "image_generation.progress", "progress": 0.5},
        *(
            {
                "type": "image_generation.preview",
                "index": 0,
                "pass": sampling_pass,
                "step": step,
                "total_steps": total_steps,
                "b64_json": base64.b64encode(PREVIEW).decode(),
                "output_format": "webp",
            }
            for sampling_pass, step, total_steps in previews
        ),
        {**completed, **made},
    ]
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(
        http.HTTPStatus.OK,
        content=body.encode(),
        headers={"content-type": "text/event-stream"},
    )


def problem(
    status: int, code: str, detail: str, node: str | None = None
) -> httpx.Response:
    """Returns an error as core sends it: a problem document with a code.

    Args:
        status: The HTTP status.
        code: Its stable code.
        detail: What happened and what to do, for people.
        node: The node of an image graph it is about, if any.
    """
    body = {"status": status, "code": code, "detail": detail}
    if node is not None:
        body["node"] = node
    return httpx.Response(
        status, json=body, headers={"content-type": "application/problem+json"}
    )
