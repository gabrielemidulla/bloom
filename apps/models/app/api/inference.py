"""OpenAI-compatible inference; the `model` field names a role.

A request loads its role's instance on demand, holds it busy while the
engine answers, and passes the engine's answer through unchanged, including
server-sent event streams. A role whose model is not downloaded yields a
`model_not_downloaded` problem; nothing is downloaded implicitly. A role
bound to a provider's model is answered by the provider (see `providers`).

A streamed chat completion that asks for it (`stream_options`
`include_loading`) and waits for its model to load longer than
`_SAY_LOADING_AFTER` starts its stream then, with a chunk without choices
whose `loading` names the model and gives the instance's notes, so that
the person waiting is told. Anything that goes wrong after that ends the
stream with an `error` event, as a provider's failure midway does. Without
it, the stream and its status are what any OpenAI client expects: a load
that fails is a problem document, before the stream begins.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import json
import secrets
import time
from typing import Annotated, Any

import fastapi
from fastapi import responses
import httpx
from starlette import background

from app import catalog
from app import ledger
from app import plan
from app import problems
from app import providers
from app import runtime
from app import schemas
from app import state
from app.api import deps
from app.engines import sdcpp

router = fastapi.APIRouter(prefix="/v1", tags=["inference"])
# A load shorter than this needs no word; most take seconds.
_SAY_LOADING_AFTER = 1.0
_LOADING_POLL = 0.25
# What a caller who may not see the models is told of why one loads again.
_RELOADED_UNNAMED = plan.reloaded("something else")

_ERRORS = problems.responses(400, 404, 409, 429, 502, 503)
_JSON_OR_STREAM = {
    200: {
        "description": "The engine's JSON answer, or server-sent chunks when "
        "`stream` is true.",
        "content": {
            "application/json": {"schema": {"type": "object"}},
            "text/event-stream": {"schema": {"type": "string"}},
        },
    },
    **_ERRORS,
}


@router.get("/models")
def list_models(rt: deps.Runtime) -> schemas.ModelList:
    """Lists the bound roles, which are the usable `model` values."""
    return schemas.ModelList(
        data=[
            schemas.ModelEntry(id=role, capability=binding.capability)
            for role, binding in rt.state.bindings().items()
        ]
    )


@router.post(
    "/chat/completions",
    response_class=responses.Response,
    responses=_JSON_OR_STREAM,
)
async def create_chat_completion(
    body: schemas.ChatIn,
    rt: deps.Runtime,
    local_only: Annotated[
        str,
        fastapi.Header(
            alias="X-Bloom-Local-Only",
            description="Roles whose data stays on this machine, separated "
            "by commas; core names the request's role when it is a "
            "`local_only` module slot.",
        ),
    ] = "",
    unnamed: Annotated[
        bool,
        fastapi.Header(
            alias="X-Bloom-Unnamed",
            description="Leave other models' names out of the `loading` "
            "chunk: core sets it for callers who may not see the models.",
        ),
    ] = False,
) -> responses.Response:
    """Creates a chat completion with the role's model.

    A stream with `stream_options` `{"include_loading": true}` (Bloom's
    own option, never passed on) that waits more than a second for its
    model to load starts at once with a chunk whose `choices` are empty
    and whose `loading` holds the model's `name` and `notes`, why it loads
    again among them. A failure after that chunk ends the stream with an
    `error` event (`code`, `message`, and `retry_after` in seconds where
    trying again later may work) and no `[DONE]`.

    A request with `tools` is refused with `tools_unsupported` if the
    role's model lacks the `tools` feature, rather than letting a model
    that cannot call tools make something up. A provider's model gets only
    the fields its kind allows, and a stream ends with the usage the
    provider reports; one that fails midway ends with an `error` event and
    no `[DONE]`. A role named in `X-Bloom-Local-Only` is never answered by
    a provider (`slot_local_only`). A catalog model's `sampling` fills
    in what the request does not set: its non-thinking set when `thinking`
    is false, else its thinking set.
    """
    say_loading = _include_loading(body)
    tools = bool((body.model_extra or {}).get("tools"))
    binding = rt.binding(body.model, catalog.Capability.CHAT)
    if binding.remote:
        if body.model in {r.strip() for r in local_only.split(",")}:
            raise problems.ProblemError(
                409,
                "slot_local_only",
                "Kept on this machine",
                f"{body.model!r} is bound to a cloud model, but what it is "
                "sent stays on this machine. Bind a downloaded model to it.",
            )
        return await _remote(rt, binding, body, tools)
    if tools:
        _ensure_tools(rt, body.model, binding)
    payload = body.model_dump(exclude={"thinking"})
    found = rt.catalog.variant(binding.variant)
    sampling = found[0].sampling if found else None
    if sampling is not None:
        chosen = sampling.thinking
        if body.thinking is False:
            chosen = sampling.non_thinking
        for name, value in chosen.model_dump(exclude_none=True).items():
            payload.setdefault(name, value)
    return await _forward(
        rt,
        body.model,
        catalog.Capability.CHAT,
        "/chat/completions",
        payload,
        thinking=body.thinking,
        say_loading=say_loading,
        unnamed=unnamed,
    )


def _include_loading(body: schemas.ChatIn) -> bool:
    """Takes Bloom's `include_loading` out of `stream_options`.

    Returns:
        Whether a streamed answer should say that its model loads.
    """
    extra = body.model_extra or {}
    options = extra.get("stream_options")
    if not isinstance(options, dict) or "include_loading" not in options:
        return False
    wanted = bool(options.pop("include_loading"))
    if not options:
        del extra["stream_options"]
    return wanted and body.stream


@router.post(
    "/embeddings",
    response_class=responses.Response,
    responses={
        200: {"content": {"application/json": {"schema": {"type": "object"}}}},
        **_ERRORS,
    },
)
async def create_embeddings(
    body: schemas.EmbeddingsIn, rt: deps.Runtime
) -> responses.Response:
    """Embeds text with the role's model."""
    return await _forward(
        rt,
        body.model,
        catalog.Capability.EMBED,
        "/embeddings",
        body.model_dump(),
    )


@router.post(
    "/audio/transcriptions",
    response_class=responses.Response,
    responses={
        200: {
            "content": {
                "application/json": {"schema": {"type": "object"}},
                "text/plain": {"schema": {"type": "string"}},
            }
        },
        **_ERRORS,
    },
)
async def create_transcription(
    rt: deps.Runtime,
    file: Annotated[fastapi.UploadFile, fastapi.File()],
    model: Annotated[str, fastapi.Form()],
    language: Annotated[str | None, fastapi.Form()] = None,
    prompt: Annotated[str | None, fastapi.Form()] = None,
    response_format: Annotated[str, fastapi.Form()] = "json",
    temperature: Annotated[float, fastapi.Form()] = 0.0,
) -> responses.Response:
    """Transcribes audio with the role's model."""
    form = {
        "model": model,
        "response_format": response_format,
        "temperature": str(temperature),
    }
    if language:
        form["language"] = language
    if prompt:
        form["prompt"] = prompt
    upload = (file.filename or "audio", await file.read(), file.content_type)
    return await _forward(
        rt,
        model,
        catalog.Capability.STT,
        "/audio/transcriptions",
        form=form,
        files={"file": upload},
    )


@router.post(
    "/audio/speech",
    response_class=responses.Response,
    responses={
        200: {
            "content": {
                "audio/wav": {"schema": {"type": "string", "format": "binary"}},
                "audio/pcm": {"schema": {"type": "string", "format": "binary"}},
            }
        },
        **_ERRORS,
    },
)
async def create_speech(
    body: schemas.SpeechIn, rt: deps.Runtime
) -> responses.Response:
    """Speaks text with the role's model."""
    return await _forward(
        rt,
        body.model,
        catalog.Capability.TTS,
        "/audio/speech",
        body.model_dump(),
    )


@router.post(
    "/images/generations",
    response_class=responses.Response,
    responses={
        200: {
            "model": schemas.ImagesOut,
            "description": "The pictures, or server-sent events when "
            "`stream` is true.",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **_ERRORS,
    },
)
async def create_image(
    body: schemas.ImagesIn, rt: deps.Runtime
) -> responses.Response:
    """Draws pictures with the role's model.

    The role's instance stays busy until the last picture is done. A
    streamed request that goes away cancels its job. A model granted less
    memory than it wants decodes in tiles, as does one whose catalog entry
    has no measured one-piece decode; `notes` say what was given up.
    """
    binding = rt.binding(body.model, catalog.Capability.IMAGE)
    spec = rt.spec(binding)
    model, _ = rt.catalog.variant(spec.key) or (None, None)
    assert model is not None and model.image is not None
    width, height = sdcpp.fit_size(body.size, model.image.size)
    seed = body.seed if body.seed is not None else secrets.randbelow(2**31)
    steps = body.steps or model.image.steps
    stack = contextlib.AsyncExitStack()
    instance = await stack.enter_async_context(rt.acquire(spec))
    tiled = sdcpp.tiles(instance)
    events = rt.engines[spec.engine].generate(
        instance.handle,
        prompt=body.prompt,
        width=width,
        height=height,
        seed=seed,
        steps=steps,
        n=body.n,
        tiled=tiled,
    )
    stack.push_async_callback(events.aclose)
    notes = rt.notes(instance)
    if tiled and instance.short:
        notes.append(
            schemas.Note(
                code="tiled",
                message="Decoded in tiles to fit in less memory, which "
                "takes a few seconds longer.",
            )
        )
    done = {
        "size": f"{width}x{height}",
        "steps": steps,
        "model": model.id,
        "notes": notes,
    }
    if body.stream:
        return responses.StreamingResponse(
            _image_events(rt, instance, events, stack, seed, done),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    try:
        async for event in events:
            if "images" in event:
                images = event["images"]
    except (sdcpp.GenerationError, httpx.HTTPError) as error:
        await stack.aclose()
        raise _image_error(instance, error) from None
    finally:
        await stack.aclose()
    out = schemas.ImagesOut(
        created=int(time.time()),
        data=[
            schemas.ImageOut(b64_json=image, seed=seed + index)
            for index, image in enumerate(images)
        ],
        **done,
    )
    return responses.Response(
        out.model_dump_json(), media_type="application/json"
    )


async def _image_events(
    rt: runtime.Runtime,
    instance: ledger.Instance,
    events: AsyncIterator[dict[str, Any]],
    stack: contextlib.AsyncExitStack,
    seed: int,
    done: dict[str, Any],
) -> AsyncIterator[bytes]:
    """Relays a generation as server-sent events; closing cancels it."""
    try:
        async for event in events:
            if "images" not in event:
                yield _sse({"type": "image_generation.progress", **event})
                continue
            for index, image in enumerate(event["images"]):
                yield _sse(
                    {
                        "type": "image_generation.completed",
                        "index": index,
                        "b64_json": image,
                        "seed": seed + index,
                        "output_format": "png",
                        "created_at": int(time.time()),
                        **done,
                        "notes": [note.model_dump() for note in done["notes"]],
                    }
                )
    except (sdcpp.GenerationError, httpx.HTTPError) as error:
        await stack.aclose()
        problem = _image_error(instance, error)
        yield _sse(
            {
                "type": "error",
                "code": problem.problem.code,
                "detail": problem.problem.detail,
            }
        )
    finally:
        await stack.aclose()


def _sse(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event)}\n\n".encode()


def _image_error(
    instance: ledger.Instance, error: Exception
) -> problems.ProblemError:
    if isinstance(error, sdcpp.GenerationError):
        return problems.ProblemError(
            502,
            "generation_failed",
            "Picture failed",
            f"{instance.spec.name or instance.key} could not make the "
            f"picture: {error}. Try "
            "another prompt or size.",
        )
    return _engine_error(instance.spec.name or instance.key, error)


def _ensure_tools(
    rt: runtime.Runtime, role: str, binding: state.Binding
) -> None:
    found = rt.catalog.variant(binding.variant)
    if found is not None:
        _need_tools(role, found[0].name, found[0].features)


def _need_tools(role: str, name: str, features: list[str]) -> None:
    if "tools" not in features:
        raise problems.ProblemError(
            400,
            "tools_unsupported",
            "Model cannot call tools",
            f"{name}, bound to {role!r}, cannot call tools. Ask without "
            "tools, or bind a model with the tools feature.",
        )


async def _remote(
    rt: runtime.Runtime,
    binding: state.Binding,
    body: schemas.ChatIn,
    tools: bool,
) -> responses.Response:
    """Sends a chat completion to the provider of the role's model."""
    provider_id, model_id = binding.remote or ("", "")
    provider = rt.state.provider(provider_id)
    model = (
        next((m for m in provider.models if m.model == model_id), None)
        if provider
        else None
    )
    if provider is None or model is None:
        raise problems.ProblemError(
            409,
            "remote_model_gone",
            "Model no longer offered",
            f"{body.model!r} is bound to {binding.variant!r}, which its "
            "provider no longer offers. Bind the role again.",
        )
    if tools:
        _need_tools(body.model, model.name, model.features)
    await providers.check_base_url(provider.base_url)
    api_key = rt.api_key(provider)
    payload = providers.prepare(
        provider.kind,
        model,
        body.model_dump(exclude={"model", "thinking"}),
        body.thinking,
    )
    request = rt.client.build_request(
        "POST",
        f"{provider.base_url}/chat/completions",
        json=payload,
        headers=providers.headers(provider.kind, api_key),
        timeout=providers.TIMEOUT,
    )
    try:
        reply = await rt.client.send(
            request, stream=True, follow_redirects=False
        )
    except httpx.HTTPError as error:
        problem = providers.unreachable(provider, error)
        providers.record(rt.state, provider, problem)
        raise problem from None
    if not reply.is_success:
        content = await reply.aread()
        await reply.aclose()
        problem = providers.refusal(provider, reply, content, api_key)
        providers.record(rt.state, provider, problem)
        if problem.problem.code == "provider_rate_limited":
            retry = reply.headers.get("retry-after")
            problem.headers = {"Retry-After": retry} if retry else None
        raise problem
    if provider.status != "ok":
        providers.record(rt.state, provider, None)
    media_type = reply.headers.get("content-type", "application/json")
    if media_type.startswith("text/event-stream"):
        return responses.StreamingResponse(
            _remote_events(provider, reply),
            media_type=media_type,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            # Runs also when the client leaves midway, which cancels the
            # events without closing them.
            background=background.BackgroundTask(reply.aclose),
        )
    try:
        content = await reply.aread()
    except httpx.HTTPError as error:
        raise providers.unreachable(provider, error) from None
    finally:
        await reply.aclose()
    with contextlib.suppress(ValueError, AttributeError):
        content = json.dumps(providers.normalize(json.loads(content))).encode()
    return responses.Response(content, media_type=media_type)


async def _remote_events(
    provider: state.Provider, reply: httpx.Response
) -> AsyncIterator[bytes]:
    """Passes a provider's stream on; a failure midway ends it as one.

    Headers are sent by then, so the failure is the last event, an
    `error` as providers send them, with no `[DONE]` after it: a client
    never mistakes a cut-off answer for a finished one.
    """
    try:
        async for line in reply.aiter_lines():
            yield providers.normalize_line(line.encode()) + b"\n"
    except httpx.HTTPError:
        event = {
            "error": {
                "code": "provider_unreachable",
                "message": f"{provider.name} stopped answering midway; the "
                "answer is incomplete. Try again.",
            }
        }
        yield f"\ndata: {json.dumps(event)}\n\n".encode()
    finally:
        await reply.aclose()


async def _forward(
    rt: runtime.Runtime,
    role: str,
    capability: catalog.Capability,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    form: dict[str, str] | None = None,
    files: dict[str, tuple] | None = None,
    thinking: bool | None = None,
    say_loading: bool = False,
    unnamed: bool = False,
) -> responses.Response:
    """Sends a request to the role's instance and relays the answer.

    The instance stays busy until the answer, streamed or not, has been
    relayed or the client went away. With `say_loading`, a stream that
    waits for a load starts with a `loading` chunk (see the module);
    `unnamed` leaves other models' names out of it.
    """
    binding = rt.binding(role, capability)
    spec = rt.spec(binding)
    if thinking is not None and payload is not None:
        _set_thinking(spec.engine, payload, thinking)
    stack = contextlib.AsyncExitStack()
    acquiring = asyncio.ensure_future(
        stack.enter_async_context(rt.acquire(spec))
    )
    try:
        if say_loading and await _loads(rt, spec.key, acquiring):
            return responses.StreamingResponse(
                _after_load(
                    rt,
                    spec.key,
                    role,
                    acquiring,
                    stack,
                    path,
                    payload,
                    unnamed=unnamed,
                ),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        instance = await acquiring
    except BaseException:
        await _give_up(acquiring, stack)
        raise
    try:
        reply = await _send(rt, instance, path, payload, form, files)
    except httpx.HTTPError as error:
        await stack.aclose()
        raise _engine_error(rt.name(spec.key), error) from None
    except BaseException:
        await stack.aclose()
        raise
    stack.push_async_callback(reply.aclose)
    media_type = reply.headers.get("content-type", "application/json")
    if media_type.startswith("text/event-stream"):
        return responses.StreamingResponse(
            _relay(reply, stack),
            status_code=reply.status_code,
            media_type=media_type,
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    try:
        content = await reply.aread()
    except httpx.HTTPError as error:
        raise _engine_error(rt.name(spec.key), error) from None
    finally:
        await stack.aclose()
    return responses.Response(
        content, status_code=reply.status_code, media_type=media_type
    )


async def _send(
    rt: runtime.Runtime,
    instance: ledger.Instance,
    path: str,
    payload: dict[str, Any] | None,
    form: dict[str, str] | None = None,
    files: dict[str, tuple] | None = None,
) -> httpx.Response:
    """Sends a request to an instance; its answer is read as it comes."""
    request = rt.client.build_request(
        "POST",
        f"{instance.handle.base_url}{path}",
        json=payload,
        data=form,
        files=files,
    )
    return await rt.client.send(request, stream=True)


async def _loads(
    rt: runtime.Runtime, key: str, acquiring: asyncio.Future
) -> bool:
    """Waits for an instance; says if it still loads after a while.

    A request that waits for busy instances, in the queue, does not load:
    it is answered as any other once it has its turn, or refused.
    """
    waited = 0.0
    while not acquiring.done():
        instance = rt.scheduler.get(key)
        if (
            instance is not None
            and instance.state is ledger.State.LOADING
            and waited >= _SAY_LOADING_AFTER
        ):
            return True
        await asyncio.wait({acquiring}, timeout=_LOADING_POLL)
        waited += _LOADING_POLL
    return False


async def _after_load(
    rt: runtime.Runtime,
    key: str,
    role: str,
    acquiring: asyncio.Future,
    stack: contextlib.AsyncExitStack,
    path: str,
    payload: dict[str, Any] | None,
    *,
    unnamed: bool,
) -> AsyncIterator[bytes]:
    """Says that the model loads, then streams its answer once it has.

    The stream has begun, so a failure is its last event, an `error`, with
    no `[DONE]` after it.
    """
    try:
        instance = rt.scheduler.get(key)
        notes = rt.notes(instance) if instance is not None else []
        if unnamed:
            # `shared` names the models next to it, `reloaded` the one it
            # made room for: who used what is not theirs to know.
            notes = [
                schemas.Note(code=n.code, message=_RELOADED_UNNAMED.message)
                if n.code == "reloaded"
                else n
                for n in notes
                if n.code != "shared"
            ]
        yield _sse(
            {
                "id": f"loading-{key}",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": role,
                "choices": [],
                "loading": {
                    "model": rt.name(key),
                    "notes": [note.model_dump() for note in notes],
                },
            }
        )
        try:
            reply = await _send(rt, await acquiring, path, payload)
        except problems.ProblemError as error:
            retry = (error.headers or {}).get("Retry-After")
            yield _error(error.problem.code, error.problem.detail, retry)
            return
        except httpx.HTTPError as error:
            problem = _engine_error(rt.name(key), error).problem
            yield _error(problem.code, problem.detail)
            return
        stack.push_async_callback(reply.aclose)
        if not reply.is_success:
            content = (await reply.aread()).decode(errors="replace")
            yield _error(
                "engine_error",
                f"The engine serving {rt.name(key)} refused the request: "
                f"{content[:500]}",
            )
            return
        try:
            async for chunk in reply.aiter_bytes():
                yield chunk
        except httpx.HTTPError:
            # The engine's stream ends early, without `[DONE]`.
            pass
    finally:
        await _give_up(acquiring, stack)


async def _give_up(
    acquiring: asyncio.Future, stack: contextlib.AsyncExitStack
) -> None:
    """Stops waiting for an instance, and releases it if it came."""
    acquiring.cancel()
    await asyncio.wait({acquiring})
    await stack.aclose()


def _error(code: str, message: str, retry_after: str | None = None) -> bytes:
    """An `error` event, as a provider ends a stream that failed midway.

    Args:
        code: The problem's code.
        message: What happened and what to do next.
        retry_after: The seconds a `Retry-After` header would have said.
    """
    error: dict[str, Any] = {"code": code, "message": message}
    if retry_after is not None:
        error["retry_after"] = int(retry_after)
    return _sse({"error": error})


def _set_thinking(engine: str, payload: dict[str, Any], thinking: bool) -> None:
    """Says whether a reasoning model may think, as the engine expects it.

    llama-server hands `chat_template_kwargs` to the model's chat template,
    and the templates of reasoning models (Qwen 3 and later, among others)
    read `enable_thinking`; other templates ignore it.
    """
    if engine == "llamacpp":
        payload["chat_template_kwargs"] = {
            **(payload.get("chat_template_kwargs") or {}),
            "enable_thinking": thinking,
        }


async def _relay(
    reply: httpx.Response, stack: contextlib.AsyncExitStack
) -> AsyncIterator[bytes]:
    try:
        async for chunk in reply.aiter_bytes():
            yield chunk
    except httpx.HTTPError:
        # Headers are sent; the client sees the stream end early.
        pass
    finally:
        await stack.aclose()


def _engine_error(name: str, error: Exception) -> problems.ProblemError:
    """Says that the engine serving the model `name` failed to answer."""
    return problems.ProblemError(
        502,
        "engine_error",
        "Engine error",
        f"The engine serving {name} failed to answer: {error}. It may "
        "have crashed; see its log in the data directory.",
    )
