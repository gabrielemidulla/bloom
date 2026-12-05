"""OpenAI-compatible inference; the `model` field names a role.

A request loads its role's instance on demand, holds it busy while the
engine answers, and passes the engine's answer through unchanged, including
server-sent event streams. A role whose model is not downloaded yields a
`model_not_downloaded` problem; nothing is downloaded implicitly.
"""

from collections.abc import AsyncIterator
import contextlib
from typing import Annotated, Any

import fastapi
from fastapi import responses
import httpx

from app import catalog
from app import problems
from app import runtime
from app import scheduler
from app import schemas
from app.api import deps
from app.engines import external
from app.engines import process

router = fastapi.APIRouter(prefix="/v1", tags=["inference"])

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
    body: schemas.ChatIn, rt: deps.Runtime
) -> responses.Response:
    """Creates a chat completion with the role's model.

    A request with `tools` is refused with `tools_unsupported` if the
    role's catalog model lacks the `tools` feature, rather than letting a
    model that cannot call tools make something up. An external engine is
    trusted to know what it supports.
    """
    if (body.model_extra or {}).get("tools"):
        _ensure_tools(rt, body.model)
    return await _forward(
        rt,
        body.model,
        catalog.Capability.CHAT,
        "/chat/completions",
        body.model_dump(exclude={"thinking"}),
        thinking=body.thinking,
    )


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


def _ensure_tools(rt: runtime.Runtime, role: str) -> None:
    binding = rt.binding(role, catalog.Capability.CHAT)
    found = rt.catalog.variant(binding.variant or "")
    if binding.external is None and found and "tools" not in found[0].features:
        raise problems.ProblemError(
            400,
            "tools_unsupported",
            "Model cannot call tools",
            f"{found[0].name}, bound to {role!r}, cannot call tools. Ask "
            "without tools, or bind a model with the tools feature.",
        )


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
) -> responses.Response:
    """Sends a request to the role's instance and relays the answer.

    The instance stays busy until the answer, streamed or not, has been
    relayed or the client went away.
    """
    binding = rt.binding(role, capability)
    spec = rt.spec(binding)
    if thinking is not None and payload is not None:
        _set_thinking(spec.engine, payload, thinking)
    stack = contextlib.AsyncExitStack()
    instance = await stack.enter_async_context(rt.acquire(spec))
    try:
        handle = instance.handle
        headers = {}
        if isinstance(handle, external.RemoteHandle):
            for fields in (payload, form):
                if fields is not None:
                    fields["model"] = handle.model
            if handle.api_key:
                headers["Authorization"] = f"Bearer {handle.api_key}"
        request = rt.client.build_request(
            "POST",
            f"{handle.base_url}{path}",
            json=payload,
            data=form,
            files=files,
            headers=headers,
        )
        reply = await rt.client.send(request, stream=True)
    except httpx.HTTPError as error:
        await stack.aclose()
        await _drop_if_dead(rt, instance)
        raise _engine_error(spec.key, error) from None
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
        raise _engine_error(spec.key, error) from None
    finally:
        await stack.aclose()
    return responses.Response(
        content, status_code=reply.status_code, media_type=media_type
    )


def _set_thinking(engine: str, payload: dict[str, Any], thinking: bool) -> None:
    """Says whether a reasoning model may think, as the engine expects it.

    llama-server hands `chat_template_kwargs` to the model's chat template,
    and the templates of reasoning models (Qwen 3 and later, among others)
    read `enable_thinking`; other templates ignore it. OpenAI-compatible
    servers share no such field, so an external role does not get one.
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


async def _drop_if_dead(
    rt: runtime.Runtime, instance: scheduler.Instance
) -> None:
    """Forgets an instance whose process died, so the next request reloads."""
    handle = instance.handle
    if isinstance(handle, process.ProcessHandle) and (
        handle.process.returncode is not None
    ):
        with contextlib.suppress(scheduler.SchedulerError):
            await rt.scheduler.unload(instance.key)


def _engine_error(key: str, error: Exception) -> problems.ProblemError:
    return problems.ProblemError(
        502,
        "engine_error",
        "Engine error",
        f"The engine serving {key!r} failed to answer: {error}. It may have "
        "crashed; see its log in the data directory.",
    )
