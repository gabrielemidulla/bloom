"""Providers: models that answer outside this machine.

A provider is an OpenAI-compatible chat completions API: OpenAI, Gemini,
OpenRouter, Anthropic (through its OpenAI SDK compatibility, for now) or any
other server (vLLM, llama.cpp, Ollama, on Runpod, Modal or a box of one's
own); or a Bloom worker, another Bloom's model manager run alone on a
machine with a GPU, whose downloaded image models draw for this one. Its
models are bound to roles like catalog variants, but nothing runs here: a
request goes straight to the provider, outside the scheduler and its memory
ledger, and resolution never picks one by itself.

What is sent is decided here, per kind: only an allow-list of request
fields, so nothing turns on a provider's own tools that fetch the web or
store conversations. The key is encrypted with AES-GCM under a key derived
from `BLOOM_MODELS_SECRET_KEY` (core's `BLOOM_SECRET_KEY`), bound to the
provider's id and base URL, which protects backups rather than a compromised
host. No key is ever returned or logged, and no request to a provider follows
a redirect or goes to an address its checks refuse.
"""

import asyncio
import datetime
import hashlib
import http
import ipaddress
import json
import os
import re
import socket
from typing import Any
import urllib.parse

from cryptography.hazmat.primitives.ciphers import aead
import httpx
import pydantic

from app import catalog
from app import library
from app import problems
from app import state

# The version of this API that one Bloom asks of another it uses as a
# worker, given in `GET /catalog`: it moves on when what one sends the
# other, or reads of it, changes.
API_VERSION = 1
_NONCE_BYTES = 12
# Generous reads: a model may think for minutes before its first token.
TIMEOUT = httpx.Timeout(10, read=600)
# What a model list, a worker's catalog or its library may weigh, and how
# long it may take whole: OpenRouter's list, the largest, is a few MB. A
# larger or slower one would hold this process's memory, and every local
# model's with it.
_LIST_BYTES = 16 * 2**20
_LIST_SECONDS = 60

BASE_URLS = {
    state.Kind.OPENAI: "https://api.openai.com/v1",
    state.Kind.GEMINI: "https://generativelanguage.googleapis.com/v1beta/openai",
    state.Kind.OPENROUTER: "https://openrouter.ai/api/v1",
    state.Kind.ANTHROPIC: "https://api.anthropic.com/v1",
}
NAMES = {
    state.Kind.OPENAI: "OpenAI",
    state.Kind.GEMINI: "Gemini",
    state.Kind.OPENROUTER: "OpenRouter",
    state.Kind.ANTHROPIC: "Anthropic",
    state.Kind.OPENAI_COMPATIBLE: "Your server",
    state.Kind.BLOOM: "Bloom worker",
}


def secret(kind: state.Kind) -> str:
    """What a provider's secret is called: a worker's is its token."""
    return "token" if kind == state.Kind.BLOOM else "key"


# Features a model of each kind is assumed to have until someone says
# otherwise: tools are near universal at the large providers; a server of
# one's own needs flags for them (vLLM's --enable-auto-tool-choice).
# OpenRouter's list says what each model can do.
_DEFAULT_FEATURES = {
    state.Kind.OPENAI: ["tools"],
    state.Kind.GEMINI: ["tools"],
    state.Kind.ANTHROPIC: ["tools"],
    state.Kind.OPENAI_COMPATIBLE: [],
}

# Request fields any provider gets. Others (`store`, `plugins`, `provider`,
# `web_search_options`, `metadata`, `user`, ...) never leave.
_FIELDS = frozenset(
    {
        "messages",
        "stream",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "temperature",
        "top_p",
        "max_tokens",
        "max_completion_tokens",
        "stop",
        "seed",
        "response_format",
        "presence_penalty",
        "frequency_penalty",
    }
)
# Samplers of llama.cpp and vLLM, which the large providers refuse.
_SERVER_FIELDS = frozenset({"top_k", "min_p", "repeat_penalty"})
# Anthropic wants a budget above 1,024 tokens and below `max_tokens`.
_THINKING_BUDGET = 4096
# How OpenAI refuses a chat with a model that does not chat: a 404 whose
# `code` is null, so only its message tells it from a missing model.
_NOT_CHAT = "is not a chat model"


class Remote(pydantic.BaseModel):
    """A provider's model as roles and plans show it.

    Attributes:
        provider: The provider's id.
        provider_name: Its name for people.
        kind: Its kind.
        model: The provider's id for the model.
        name: The model's name for people.
        host: Where requests go, e.g. `api.openai.com`.
        logo: A `BrandLogo` name of `@bloom/ui`, or `cloud` for a neutral
            mark (a provider whose terms allow no logo, or an unknown one).
        capability: What it does: `chat`, or `image` for a worker's model.
        features: Its declared abilities.
        context: Its context window, in tokens, if known.
        family: A worker's image model: the family whose LoRAs it takes.
        image: A worker's image model: what it can do.
    """

    provider: str
    provider_name: str
    kind: state.Kind
    model: str
    name: str
    host: str
    logo: str
    capability: catalog.Capability = catalog.Capability.CHAT
    features: list[str]
    context: int | None = None
    family: str | None = None
    image: catalog.ImageDefaults | None = None


def remote(provider: state.Provider, model: state.RemoteModel) -> Remote:
    """Describes one of a provider's models."""
    return Remote(
        provider=provider.id,
        provider_name=provider.name,
        kind=provider.kind,
        model=model.model,
        name=model.name,
        host=host(provider.base_url),
        logo=logo(provider.kind, provider.base_url),
        capability=model.capability,
        features=model.features,
        context=model.context,
        family=model.family,
        image=model.image,
    )


def host(base_url: str) -> str:
    """Returns the host a base URL sends to."""
    return urllib.parse.urlsplit(base_url).hostname or base_url


def logo(kind: state.Kind, base_url: str) -> str:
    """Returns the mark shown for a provider.

    Each kind with an address of its own shows its maker's mark. A server
    of one's own, or a worker, shows its host's mark when it is a known one.
    """
    if kind not in (state.Kind.OPENAI_COMPATIBLE, state.Kind.BLOOM):
        return kind.value
    name = host(base_url)
    if name.endswith((".runpod.ai", ".runpod.net")):
        return "runpod"
    if name.endswith((".modal.run", ".modal.direct")):
        return "modal"
    return "cloud"


def _cipher(secret_key: str) -> aead.AESGCM:
    digest = hashlib.sha256(f"bloom-providers:{secret_key}".encode())
    return aead.AESGCM(digest.digest())


def _bound_to(provider: state.Provider) -> bytes:
    """What a key is bound to: it decrypts only for this id and address."""
    return f"{provider.id}\n{provider.base_url}".encode()


def encrypt(secret_key: str, provider: state.Provider, plaintext: str) -> bytes:
    """Encrypts a provider's API key for its id and base URL.

    Returns:
        The nonce followed by the ciphertext.
    """
    nonce = os.urandom(_NONCE_BYTES)
    return nonce + _cipher(secret_key).encrypt(
        nonce, plaintext.encode(), _bound_to(provider)
    )


def decrypt(secret_key: str, provider: state.Provider, blob: bytes) -> str:
    """Decrypts a provider's API key.

    Raises:
        problems.ProblemError: It was encrypted under another secret key,
            or for another provider or base URL.
    """
    try:
        plain = _cipher(secret_key).decrypt(
            blob[:_NONCE_BYTES], blob[_NONCE_BYTES:], _bound_to(provider)
        )
    except Exception:
        word = secret(provider.kind)
        raise problems.ProblemError(
            409,
            "provider_key_unreadable",
            f"{word.capitalize()} cannot be read",
            f"{provider.name}'s {word} was saved under another "
            f"BLOOM_SECRET_KEY, or for another address. Enter the {word} "
            "again on the provider's page.",
        ) from None
    return plain.decode()


async def check_base_url(base_url: str) -> bool:
    """Checks that a base URL may be used, and says whether it is private.

    `https` is required, except for this machine and private networks (an
    Ollama on the LAN), where traffic does not cross the internet.
    Link-local addresses (cloud metadata among them), multicast, reserved
    and unspecified ones are never allowed. Run before every request, so a
    name that later resolves elsewhere is checked again.

    Returns:
        Whether the host is on this machine or a private network.

    Raises:
        problems.ProblemError: The URL is malformed, points somewhere never
            allowed, or is plain `http` to a public or unresolvable host.
    """
    parts = urllib.parse.urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise _bad_url("The base URL must start with https:// and name a host.")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise _bad_url(
            "The base URL takes no user, password, query or fragment; put "
            "the key in the key field."
        )
    found = await addresses(parts.hostname, parts.port)
    private = None
    if found is not None:
        kinds = {_kind(address) for address in found}
        if "never" in kinds:
            raise _bad_url(
                f"{parts.hostname} points at a link-local, multicast or "
                "reserved address, such as a cloud's metadata service, "
                "which Bloom never sends to."
            )
        private = kinds == {"private"}
    if parts.scheme == "http" and not private:
        raise _bad_url(
            f"{parts.hostname} is on the internet, so the base URL must use "
            "https://. Plain http:// is allowed only on this machine or a "
            "private network."
        )
    return bool(private)


async def addresses(hostname: str, port: int | None) -> list[str] | None:
    """Returns the addresses a host resolves to; None if it does not."""
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        return [hostname]
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            hostname, port or 443, type=socket.SOCK_STREAM
        )
    except OSError:
        return None
    return [info[4][0] for info in infos]


def _kind(address: str) -> str:
    """`public`, `private` (this machine, a LAN) or `never`.

    IPv4 addresses inside IPv6 ones (mapped, 6to4, Teredo) count as
    themselves, as core's egress proxy counts them.
    """
    ip = ipaddress.ip_address(address.partition("%")[0])
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        found += [e for e in (ip.ipv4_mapped, ip.sixtofour) if e is not None]
        found += list(ip.teredo or ())
    for each in found:
        if (
            each.is_link_local
            or each.is_multicast
            or each.is_reserved
            or each.is_unspecified
        ):
            return "never"
    return "public" if all(each.is_global for each in found) else "private"


def _bad_url(detail: str) -> problems.ProblemError:
    return problems.ProblemError(
        400, "provider_url_invalid", "Base URL not allowed", detail
    )


def headers(kind: state.Kind, api_key: str | None) -> dict[str, str]:
    """Returns the headers that authenticate a request."""
    if not api_key:
        return {}
    sent = {"Authorization": f"Bearer {api_key}"}
    if kind == state.Kind.ANTHROPIC:
        # Its model list is the native API's, which reads these.
        sent |= {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    return sent


async def list_models(
    client: httpx.AsyncClient,
    provider: state.Provider,
    api_key: str | None,
) -> list[state.RemoteModel]:
    """Asks a provider for its models, which also tests the key.

    OpenRouter lists its models to anyone, so its key is checked first.
    OpenRouter's list says what each model can do; elsewhere features are
    the kind's defaults, for people to correct. Only chat models are
    listed where the list says which they are: OpenRouter's and Gemini's
    (its native list, as its OpenAI one does not say).

    A worker lists its downloaded image models (`worker_models`).

    Raises:
        problems.ProblemError: The provider is unreachable, refused the
            key, or answered something that is not a model list.
    """
    if provider.kind == state.Kind.BLOOM:
        return await worker_models(client, provider, api_key)
    sent = headers(provider.kind, api_key)
    if provider.kind == state.Kind.OPENROUTER:
        await _get(client, provider, f"{provider.base_url}/key", sent, api_key)
    url = f"{provider.base_url}/models"
    field = "data"
    params = {"limit": "1000"} if provider.kind == state.Kind.ANTHROPIC else {}
    if provider.kind == state.Kind.GEMINI:
        url = f"{provider.base_url.removesuffix('/openai')}/models"
        field = "models"
        params = {"pageSize": "1000"}
        # The native API takes its key in its own header, as Google
        # documents; a bearer token there would be read as OAuth.
        sent = {"x-goog-api-key": api_key} if api_key else {}
    body = await _get(client, provider, url, sent, api_key, params)
    entries = body.get(field) if isinstance(body, dict) else None
    if not isinstance(entries, list):
        raise problems.ProblemError(
            502,
            "provider_unexpected",
            "Not a model list",
            f"{provider.name} answered GET /models with something other than "
            "an OpenAI model list. Check that the base URL ends with the API "
            "version, e.g. /v1.",
        )
    found: dict[str, state.RemoteModel] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model_id = entry.get("id") or entry.get("name")
        if not isinstance(model_id, str) or not _chats(provider.kind, entry):
            continue
        model_id = model_id.removeprefix("models/")
        found[model_id] = _listed(provider.kind, model_id, entry)
    return sorted(found.values(), key=lambda model: model.model)


class _WorkerVariant(pydantic.BaseModel):
    # A catalog id, as this Bloom's: it goes back in a header.
    id: catalog.Id
    downloaded: bool


class _WorkerModel(pydantic.BaseModel):
    """A model of a worker's catalog, as far as this Bloom reads it."""

    id: catalog.Id
    name: str
    capability: str
    features: list[str] = []
    family: str | None = None
    image: catalog.ImageDefaults | None = None
    variants: list[_WorkerVariant]


async def worker_models(
    client: httpx.AsyncClient,
    provider: state.Provider,
    api_key: str | None,
) -> list[state.RemoteModel]:
    """Asks a worker for its downloaded image models, which tests the key.

    Its `GET /catalog` says that it is a Bloom model manager and which
    version of this API it speaks; one of another version is refused,
    saying which side to update. Each downloaded variant of an image model
    is offered with the family and the settings its catalog declares.

    Raises:
        problems.ProblemError: It is unreachable, refused the key, is not
            a Bloom model manager, or speaks another version of the API.
    """
    try:
        body = await _get(
            client,
            provider,
            f"{provider.base_url}/catalog",
            headers(provider.kind, api_key),
            api_key,
        )
    except problems.ProblemError as error:
        # Any server answers a path it lacks with a 404, which a chat
        # provider would mean as an unknown model.
        if error.problem.code != "provider_model_not_found":
            raise
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("models"), list):
        raise problems.ProblemError(
            502,
            "not_a_worker",
            "Not a Bloom worker",
            f"{provider.name} did not answer as a Bloom model manager. Give "
            "the address of the worker's models service, e.g. "
            "https://gpu.example.com:4101, without /v1.",
        )
    api = body.get("api")
    if api != API_VERSION:
        newer = isinstance(api, int) and api > API_VERSION
        raise problems.ProblemError(
            409,
            "worker_incompatible",
            "Versions differ",
            f"{provider.name} runs "
            + ("a newer" if newer else "an older")
            + " Bloom than this one, which cannot draw through it. "
            + (
                "Update this Bloom, then add the worker again."
                if newer
                else "Update the worker to this Bloom's version, then add "
                "it again."
            ),
        )
    try:
        models = pydantic.TypeAdapter(list[_WorkerModel]).validate_python(
            body["models"]
        )
    except pydantic.ValidationError:
        raise problems.ProblemError(
            502,
            "provider_unexpected",
            "Catalog unreadable",
            f"{provider.name}'s catalog could not be read, though it "
            "speaks this Bloom's version. Update both to the same release.",
        ) from None
    # A worker of the release before previews says nothing of them, and
    # refuses a request that asks for them.
    previews = body.get("previews") is True
    offered = []
    for model in models:
        if model.capability != catalog.Capability.IMAGE or not model.image:
            continue
        downloaded = [v for v in model.variants if v.downloaded]
        offered += [
            state.RemoteModel(
                model=variant.id,
                # Two builds of a model are told apart, as local ones are.
                name=f"{model.name} · {_build(model.id, variant.id)}"
                if len(downloaded) > 1
                else model.name,
                capability=catalog.Capability.IMAGE,
                features=model.features,
                family=model.family,
                image=model.image,
                previews=previews,
            )
            for variant in downloaded
        ]
    return sorted(offered, key=lambda found: found.model)


def _build(model_id: str, variant_id: str) -> str:
    """A variant's own part of its id, such as `q8_0`."""
    return variant_id.removeprefix(model_id).strip("-._") or variant_id


async def worker_library(
    client: httpx.AsyncClient,
    provider: state.Provider,
    api_key: str | None,
) -> list[library.LibraryEntryOut]:
    """Asks a worker for its library: the LoRAs its models draw with.

    Its admin fills it, under its own content settings.

    Raises:
        problems.ProblemError: It is unreachable, refused the key, or
            answered something that is not a library.
    """
    body = await _get(
        client,
        provider,
        f"{provider.base_url}/library/entries",
        headers(provider.kind, api_key),
        api_key,
    )
    try:
        return pydantic.TypeAdapter(
            list[library.LibraryEntryOut]
        ).validate_python(body)
    except pydantic.ValidationError:
        raise problems.ProblemError(
            502,
            "provider_unexpected",
            "Library unreadable",
            f"{provider.name}'s library could not be read. Update it and "
            "this Bloom to the same release.",
        ) from None


# What a worker answers when the model it was asked for is not there:
# nothing this Bloom's Models page can download.
_MISSING = frozenset(
    {"model_not_downloaded", "variant_not_in_catalog", "variant_not_found"}
)


def worker_problem(
    provider: state.Provider,
    model: state.RemoteModel,
    reply: httpx.Response,
    content: bytes,
    api_key: str | None,
) -> problems.ProblemError:
    """A worker's refusal: its own problem document, as it said it.

    What it says of a picture (a setting its model lacks, a graph it cannot
    draw, its memory) is for the person as it is, with its code and node,
    its token cut out. A model it no longer has is said as such
    (`worker_model_missing`): it is the worker's to download. A refused
    token, a redirect or an answer that is no problem document is told as
    any provider's (`refusal`).
    """
    try:
        found = problems.Problem.model_validate_json(content)
    except pydantic.ValidationError:
        found = None
    if (
        found is None
        or reply.status_code == http.HTTPStatus.UNAUTHORIZED
        or reply.status_code < http.HTTPStatus.BAD_REQUEST
    ):
        return refusal(provider, reply, content, api_key)
    if found.code in _MISSING:
        return problems.ProblemError(
            409,
            "worker_model_missing",
            "Not on the worker",
            f"{provider.name} no longer has {model.name} downloaded. "
            "Download it there again (BLOOM_MODELS_PULL) and test "
            f"{provider.name} in Models › Providers, or bind the role to "
            "another model.",
        )

    def cut(text: str) -> str:
        return text.replace(api_key, "[token]") if api_key else text

    retry = reply.headers.get("retry-after")
    error = problems.ProblemError(
        reply.status_code,
        found.code,
        cut(found.title),
        cut(worker_words(provider, found.code, found.detail)),
        {"Retry-After": retry} if retry else None,
        node=found.node,
    )
    error.problem.errors = (
        [e.model_copy(update={"message": cut(e.message)}) for e in found.errors]
        if found.errors
        else None
    )
    return error


# The first id a refusal quotes, as Python's repr quotes it.
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")


def worker_words(provider: state.Provider, code: str, detail: str) -> str:
    """What a worker said, where it points at its own library or files.

    The person reads it on this Bloom, where "the library" and "the data
    directory" would be this Bloom's. Both run the same release (it is
    checked with every request), so its words are this code's.

    Args:
        provider: The worker.
        code: The problem's code.
        detail: The worker's words.

    Returns:
        The words to relay.
    """
    name = provider.name
    if code == "lora_not_found":
        quoted = _QUOTED.search(detail)
        which = f"the LoRA {quoted.group()}" if quoted else "this LoRA"
        return (
            f"{name} does not have {which}: it draws with LoRAs from its "
            f"own library, not this Bloom's. Choose one {name} has, or ask "
            f"its admin to add it to {name}'s library."
        )
    if code == "engine_error":
        return detail.replace(
            "in the data directory", f"in {name}'s data directory"
        )
    return detail


def _chats(kind: state.Kind, entry: dict[str, Any]) -> bool:
    """Whether a listed model answers chat requests, where the list says.

    OpenAI's list and a server's own do not: they are taken whole.
    """
    if kind == state.Kind.OPENROUTER:
        architecture = entry.get("architecture") or {}
        return "text" in architecture.get("output_modalities", ["text"])
    if kind == state.Kind.GEMINI:
        methods = entry.get("supportedGenerationMethods") or []
        return "generateContent" in methods
    return True


def _listed(
    kind: state.Kind, model_id: str, entry: dict[str, Any]
) -> state.RemoteModel:
    name = (
        entry.get("display_name")
        or entry.get("displayName")
        or entry.get("name")
        or model_id
    )
    if kind != state.Kind.OPENROUTER:
        return state.RemoteModel(
            model=model_id,
            name=str(name),
            features=list(_DEFAULT_FEATURES[kind]),
        )
    parameters = entry.get("supported_parameters") or []
    modalities = (entry.get("architecture") or {}).get("input_modalities", [])
    features = [
        feature
        for feature, present in (
            ("tools", "tools" in parameters),
            ("reasoning", "reasoning" in parameters),
            ("vision", "image" in modalities),
            ("json_schema", "structured_outputs" in parameters),
        )
        if present
    ]
    context = entry.get("context_length")
    return state.RemoteModel(
        model=model_id,
        name=str(name),
        features=features,
        context=context if isinstance(context, int) else None,
    )


async def _get(
    client: httpx.AsyncClient,
    provider: state.Provider,
    url: str,
    sent: dict[str, str],
    api_key: str | None,
    params: dict[str, str] | None = None,
) -> object:
    await check_base_url(provider.base_url)
    request = client.build_request(
        "GET", url, headers=sent, params=params, timeout=TIMEOUT
    )
    try:
        async with asyncio.timeout(_LIST_SECONDS):
            reply = await client.send(
                request, stream=True, follow_redirects=False
            )
            try:
                content = await read(provider, reply, _LIST_BYTES)
            finally:
                await reply.aclose()
    except (httpx.HTTPError, TimeoutError) as error:
        raise unreachable(provider, error) from None
    if not reply.is_success:
        raise refusal(provider, reply, content, api_key)
    try:
        return json.loads(content)
    except ValueError:
        return None


async def read(
    provider: state.Provider, reply: httpx.Response, limit: int
) -> bytes:
    """Reads a provider's answer whole, refusing one larger than `limit`.

    Raises:
        problems.ProblemError: The answer is larger (`provider_error`).
        httpx.HTTPError: It broke off.
    """
    chunks: list[bytes] = []
    size = 0
    async for chunk in reply.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise unexpected(
                provider, f"sent an answer larger than {limit // 2**20} MB."
            )
        chunks.append(chunk)
    return b"".join(chunks)


def unexpected(provider: state.Provider, said: str) -> problems.ProblemError:
    """The problem for an answer Bloom cannot use; `said` says what came."""
    return problems.ProblemError(
        502,
        "provider_error",
        "Unexpected answer",
        f"{provider.name} {said} Bloom did not use it. Check that it runs "
        "as it should (a Bloom worker, this Bloom's release), then try "
        "again.",
    )


def prepare(
    kind: state.Kind,
    model: state.RemoteModel,
    body: dict[str, Any],
    thinking: bool | None,
) -> dict[str, Any]:
    """Builds the request a provider gets from a chat completion request.

    Only allow-listed fields pass. Bloom's `thinking` becomes each kind's
    own control, for models that declare `reasoning`; streams always ask
    for usage.
    """
    allowed = _FIELDS | (
        _SERVER_FIELDS if kind == state.Kind.OPENAI_COMPATIBLE else set()
    )
    payload = {key: value for key, value in body.items() if key in allowed}
    payload["model"] = model.model
    if payload.get("stream"):
        payload["stream_options"] = {"include_usage": True}
    if kind == state.Kind.OPENAI and "max_tokens" in payload:
        # Deprecated there, and refused by its reasoning models.
        limit = payload.pop("max_tokens")
        payload.setdefault("max_completion_tokens", limit)
    if kind == state.Kind.OPENROUTER:
        payload["provider"] = {"data_collection": "deny"}
    if thinking is not None and "reasoning" in model.features:
        _set_thinking(kind, payload, thinking)
    return payload


def _set_thinking(
    kind: state.Kind, payload: dict[str, Any], thinking: bool
) -> None:
    if kind == state.Kind.OPENAI:
        payload["reasoning_effort"] = "medium" if thinking else "none"
    elif kind == state.Kind.GEMINI:
        # Gemini 3 cannot stop thinking; the lowest effort is the nearest.
        payload["reasoning_effort"] = "medium" if thinking else "low"
    elif kind == state.Kind.OPENROUTER:
        payload["reasoning"] = {"enabled": thinking}
    elif kind == state.Kind.ANTHROPIC:
        if thinking:
            payload["thinking"] = {
                "type": "enabled",
                "budget_tokens": _THINKING_BUDGET,
            }
            limit = payload.get("max_tokens") or 0
            payload["max_tokens"] = max(limit, 2 * _THINKING_BUDGET)
    else:
        # vLLM and llama-server hand these to the model's chat template.
        payload["chat_template_kwargs"] = {"enable_thinking": thinking}


def normalize(event: dict[str, Any]) -> dict[str, Any]:
    """Names reasoning text `reasoning_content`, as llama-server does.

    OpenRouter (and some servers) call it `reasoning`.
    """
    for choice in event.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        for part in ("delta", "message"):
            message = choice.get(part)
            if isinstance(message, dict) and isinstance(
                message.get("reasoning"), str
            ):
                message.setdefault(
                    "reasoning_content", message.pop("reasoning")
                )
    return event


def normalize_line(line: bytes) -> bytes:
    """Applies `normalize` to one line of a server-sent event stream."""
    if not line.startswith(b"data:"):
        return line
    data = line[5:].strip()
    try:
        event = json.loads(data)
    except ValueError:
        return line
    if not isinstance(event, dict):
        return line
    return b"data: " + json.dumps(normalize(event)).encode()


def unreachable(
    provider: state.Provider, error: Exception
) -> problems.ProblemError:
    """The problem for a provider that did not answer."""
    what = (
        "took too long to answer"
        if isinstance(error, httpx.TimeoutException | TimeoutError)
        else "could not be reached"
    )
    where = f"{provider.name} ({host(provider.base_url)}) {what}."
    if provider.kind != state.Kind.BLOOM:
        check = (
            "Check the base URL and this machine's internet connection; a "
            "server that starts from zero may need a minute."
        )
    elif provider.private:
        check = (
            "Check that the worker is running and that this is still its "
            "address."
        )
    else:
        check = (
            "Check that the worker is running, that this is still its "
            "address, and this machine's internet connection."
        )
    return problems.ProblemError(
        502, "provider_unreachable", "Provider unreachable", f"{where} {check}"
    )


def refusal(
    provider: state.Provider,
    reply: httpx.Response,
    content: bytes,
    api_key: str | None,
) -> problems.ProblemError:
    """The problem for a provider's answer other than 2xx, in its words.

    A redirect is never followed: it could lead the key and the request
    anywhere. The key is cut out of the provider's message, which some
    echo. Only 401 says the key is wrong: providers answer 403 for regions,
    organisations and moderation too.
    """
    status = reply.status_code
    said = message(content, api_key, secret(provider.kind))
    quoted = f' It said: "{said}"' if said else ""
    name = provider.name
    if reply.is_redirect or status < http.HTTPStatus.BAD_REQUEST:
        where = host(reply.headers.get("location", "")) or "elsewhere"
        return problems.ProblemError(
            502,
            "provider_error",
            "Provider redirected",
            f"{name} answered with a redirect to {where}, which Bloom does "
            "not follow. Use the final address as the base URL.",
        )
    if status == http.HTTPStatus.UNAUTHORIZED:
        # A worker's key is the token it was started with.
        worker = provider.kind == state.Kind.BLOOM
        return problems.ProblemError(
            502,
            "provider_key_rejected",
            "Token refused" if worker else "Key refused",
            f"{name} refused the token.{quoted} Enter its BLOOM_MODELS_TOKEN "
            "on its page in Models › Providers."
            if worker
            else f"{name} refused the API key.{quoted} Enter a valid key on "
            "the provider's page in Models › Providers.",
        )
    if status == http.HTTPStatus.TOO_MANY_REQUESTS:
        return problems.ProblemError(
            429,
            "provider_rate_limited",
            "Rate limited",
            f"{name} is limiting requests or the account is out of credit."
            f"{quoted} Wait a little, or check the account's limits.",
        )
    not_chat = _NOT_CHAT in said.lower()
    if status == http.HTTPStatus.NOT_FOUND and not not_chat:
        return problems.ProblemError(
            404,
            "provider_model_not_found",
            "Model not found",
            f"{name} does not know this model.{quoted} Test the provider "
            "to refresh its models, and bind the role to one it offers.",
        )
    if status < http.HTTPStatus.INTERNAL_SERVER_ERROR:
        if not_chat:
            why = (
                "not_a_chat_model",
                "Not a chat model",
                f"{name} says this model is not a chat model.{quoted} "
                "Choose another of its models in Models › Providers.",
            )
        else:
            why = (
                "provider_refused",
                "Request refused",
                f"{name} refused the request ({status}).{quoted}",
            )
        return problems.ProblemError(400, *why)
    return problems.ProblemError(
        502,
        "provider_error",
        "Provider failed",
        f"{name} failed to answer ({status}).{quoted} Try again later.",
    )


def record(
    store: state.Store,
    provider: state.Provider,
    error: problems.ProblemError | None,
) -> None:
    """Remembers how a provider last answered: `ok`, or why it failed.

    Only the status is written, so an edit made meanwhile is kept. Other
    failures (a refused request, a missing model) say nothing about the
    provider and leave it as it was.
    """
    if error is None:
        status, detail = "ok", None
    else:
        status = {
            "provider_key_rejected": "key_rejected",
            "provider_unreachable": "unreachable",
            "worker_incompatible": "incompatible",
        }.get(error.problem.code)
        detail = error.problem.detail
        if status is None:
            return
    store.set_provider_status(
        provider.id, status, detail, datetime.datetime.now(datetime.UTC)
    )


def message(content: bytes, api_key: str | None, word: str) -> str:
    """Pulls a provider's error message out of its answer, key removed.

    The key is replaced by `[word]`, what the provider calls it.
    """
    try:
        body = json.loads(content)
    except ValueError:
        body = content.decode(errors="replace")
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        error = body.get("error", body)
        body = error.get("message", "") if isinstance(error, dict) else error
    text = " ".join(str(body).split())
    if api_key:
        text = text.replace(api_key, f"[{word}]")
    return text[:300]
