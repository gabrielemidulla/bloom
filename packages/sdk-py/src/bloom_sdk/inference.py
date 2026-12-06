"""Model calls, through core's OpenAI-compatible inference gateway.

A module names its model slots, as declared in `[[tool.bloom.models]]`;
core maps them to the models the admin's machine runs.
"""

import base64
from collections.abc import AsyncIterator, Awaitable, Callable
import dataclasses
import inspect
import json
from typing import Any

import httpx

from bloom_sdk import core as core_lib
from bloom_sdk import users

Messages = str | list[dict[str, Any]]
Progress = Callable[[float], Awaitable[None] | None]


@dataclasses.dataclass(frozen=True)
class GeneratedImage:
    """A picture an image model made.

    Attributes:
        data: The PNG file's bytes.
        seed: The seed that makes it again, with the same prompt, size,
            steps and model.
        width: Width in pixels.
        height: Height in pixels.
        steps: Sampling steps used.
        model: Catalog id of the model that made it.
        media_type: Always `image/png`.
    """

    data: bytes
    seed: int
    width: int
    height: int
    steps: int
    model: str
    media_type: str = "image/png"


def _chat_body(
    slot: str, messages: Messages, thinking: bool | None, options: dict
) -> dict[str, Any]:
    if isinstance(messages, str):
        messages = [{"role": "user", "content": messages}]
    body = {"model": slot, "messages": messages, **options}
    if thinking is not None:
        body["thinking"] = thinking
    return body


class Models:
    """The module's models, by slot name."""

    def __init__(self, core: core_lib.Core) -> None:
        self._core = core

    @property
    def base_url(self) -> str:
        """Base URL for any OpenAI client, e.g. `openai.AsyncOpenAI`.

        Use it with `api_key` and a slot name as `model`.
        """
        return f"{self._core.url}/api/v1/inference/v1"

    @property
    def api_key(self) -> str:
        """The key to use with `base_url`: the module's token."""
        return self._core.token

    async def context(self, slot: str) -> int | None:
        """Returns the context window a slot's model runs with.

        Args:
            slot: The slot name, e.g. `"writer"`.

        Returns:
            How many tokens one request may hold, its answer included; None
            when it is not known, as for a cloud model whose provider does
            not say, or a slot nothing serves.

        Raises:
            bloom_sdk.BloomError: The call failed, e.g. the module lacks
                the `models` permission.
        """
        response = await self._core.request("GET", "/module/models")
        for found in response.json()["slots"]:
            if found["slot"] == slot:
                return found["context"]
        return None

    async def chat(
        self,
        slot: str,
        messages: Messages,
        *,
        thinking: bool | None = None,
        **options: Any,
    ) -> str:
        """Asks a chat model and returns its answer.

        Args:
            slot: The slot name, e.g. `"writer"`.
            messages: OpenAI-style messages, or a single user message.
            thinking: Whether a reasoning model may think before it
                answers. Thinking can take longer than the answer: pass
                False for quick tasks such as titles or summaries. None
                leaves it to the model. The model manager translates it
                for the engine; an engine with no such switch ignores it.
            **options: Other chat completion parameters, e.g.
                `temperature` or `response_format`.

        Returns:
            The text of the answer.

        Raises:
            bloom_sdk.BloomError: The call failed.
        """
        response = await self._core.request(
            "POST",
            "/inference/v1/chat/completions",
            json=_chat_body(slot, messages, thinking, options),
        )
        return response.json()["choices"][0]["message"].get("content") or ""

    async def chat_stream(
        self,
        slot: str,
        messages: Messages,
        *,
        thinking: bool | None = None,
        **options: Any,
    ) -> AsyncIterator[str]:
        """Asks a chat model and yields its answer as it is written.

        A reasoning model's thinking is not yielded, only its answer.

        Args:
            slot: The slot name.
            messages: OpenAI-style messages, or a single user message.
            thinking: Whether a reasoning model may think first; see
                `chat`.
            **options: Other chat completion parameters.

        Yields:
            Pieces of the answer's text.

        Raises:
            bloom_sdk.BloomError: The call failed.
        """
        async for delta in self.chat_deltas(
            slot, messages, thinking=thinking, **options
        ):
            content = delta.get("content")
            if content:
                yield content

    async def chat_deltas(
        self,
        slot: str,
        messages: Messages,
        *,
        thinking: bool | None = None,
        user: users.UserInfo | None = None,
        **options: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """Asks a chat model and yields each streamed `delta` as it comes.

        For what `chat_stream` leaves out, such as `tool_calls` when
        `tools` are passed in `options`.

        Args:
            slot: The slot name.
            messages: OpenAI-style messages, or a single user message.
            thinking: Whether a reasoning model may think first; see
                `chat`.
            user: The user it answers, if any: a note names the model that
                took the memory only if they may see the models.
            **options: Other chat completion parameters, e.g. `tools`.

        Yields:
            The `delta` of each chunk's first choice, as the engine sent it.
            Before them, while the slot's model loads for more than a
            second, `{"loading": {"model": name, "notes": [...]}}`, which
            has no content: the model's name, and why it loads again if it
            does (notes `reloaded`, `restarted`), each a `code` and a
            `message` for people.

        Raises:
            bloom_sdk.BloomError: The call failed. A model without tool
                calling, sent `tools`, fails with code `tools_unsupported`.
                A stream that breaks off midway fails too, after the
                deltas that came: with the provider's code if it said why,
                else `stream_incomplete`.
        """
        body = {**_chat_body(slot, messages, thinking, options), "stream": True}
        body["stream_options"] = {
            **(body.get("stream_options") or {}),
            "include_loading": True,
        }
        headers = (
            {"X-Bloom-Delegation": user.delegation}
            if user is not None and user.delegation
            else None
        )
        try:
            async with self._core.client().stream(
                "POST",
                "/inference/v1/chat/completions",
                json=body,
                headers=headers,
            ) as response:
                if not response.is_success:
                    await response.aread()
                    core_lib.raise_for_status(response)
                async for line in response.aiter_lines():
                    data = line.removeprefix("data:").strip()
                    if not line.startswith("data:") or not data:
                        continue
                    if data == "[DONE]":
                        return
                    chunk = json.loads(data)
                    if "error" in chunk:
                        error = chunk["error"] or {}
                        raise core_lib.BloomError(
                            error.get("message") or "The model failed midway.",
                            status=502,
                            code=error.get("code") or "stream_incomplete",
                        )
                    if "loading" in chunk:
                        yield {"loading": chunk["loading"]}
                    for choice in chunk.get("choices", [])[:1]:
                        yield choice.get("delta") or {}
        except httpx.TransportError as e:
            raise core_lib.BloomError(f"Cannot reach Bloom core: {e}") from e
        # Only `[DONE]` says the answer is whole.
        raise core_lib.BloomError(
            "The answer stopped before it was complete. Try again.",
            status=502,
            code="stream_incomplete",
        )

    async def embed(
        self, slot: str, texts: str | list[str], **options: Any
    ) -> list[list[float]]:
        """Embeds texts as vectors.

        Args:
            slot: The slot name.
            texts: One text or several.
            **options: Other embedding parameters.

        Returns:
            One vector per text, in order.

        Raises:
            bloom_sdk.BloomError: The call failed.
        """
        response = await self._core.request(
            "POST",
            "/inference/v1/embeddings",
            json={"model": slot, "input": texts, **options},
        )
        data = sorted(response.json()["data"], key=lambda item: item["index"])
        return [item["embedding"] for item in data]

    async def transcribe(
        self,
        slot: str,
        audio: bytes,
        filename: str = "audio.wav",
        **options: str,
    ) -> str:
        """Transcribes speech to text.

        Args:
            slot: The slot name.
            audio: The recording, in a common format (wav, mp3, webm...).
            filename: Its name; the extension tells the format.
            **options: Other transcription parameters, e.g. `language`.

        Returns:
            The text.

        Raises:
            bloom_sdk.BloomError: The call failed.
        """
        response = await self._core.request(
            "POST",
            "/inference/v1/audio/transcriptions",
            data={"model": slot, **options},
            files={"file": (filename, audio)},
        )
        return response.json()["text"]

    async def speak(self, slot: str, text: str, **options: Any) -> bytes:
        """Turns text into speech.

        Args:
            slot: The slot name.
            text: What to say.
            **options: Other speech parameters, e.g. `voice` or
                `response_format`.

        Returns:
            The audio file's bytes.

        Raises:
            bloom_sdk.BloomError: The call failed.
        """
        response = await self._core.request(
            "POST",
            "/inference/v1/audio/speech",
            json={"model": slot, "input": text, **options},
        )
        return response.content

    async def generate_image(  # noqa: PLR0913 (one picture's every setting)
        self,
        slot: str,
        prompt: str,
        *,
        size: str = "auto",
        seed: int | None = None,
        steps: int | None = None,
        on_progress: Progress | None = None,
    ) -> GeneratedImage:
        """Makes a picture from a prompt.

        It can take seconds on a GPU and minutes on a CPU; `on_progress`
        hears how far it is.

        Args:
            slot: The slot name, e.g. `"painter"`.
            prompt: What to draw.
            size: `WxH`, e.g. `"1024x768"`, or `"auto"` for the model's
                native square. Larger sizes are scaled down to the model's
                native area, aspect kept; sides become multiples of 16.
            seed: The seed, to make a picture again; random when None.
            steps: Sampling steps; the model's own default when None.
            on_progress: Called with the fraction done, from 0 to 1; may
                be a coroutine function.

        Returns:
            The picture and what made it.

        Raises:
            bloom_sdk.BloomError: The call failed. Codes include
                `model_not_downloaded`, `insufficient_memory`,
                `queue_full` (busy) and `generation_failed`.
        """
        body: dict[str, Any] = {
            "model": slot,
            "prompt": prompt,
            "size": size,
            "stream": True,
        }
        if seed is not None:
            body["seed"] = seed
        if steps is not None:
            body["steps"] = steps
        try:
            async with self._core.client().stream(
                "POST", "/inference/v1/images/generations", json=body
            ) as response:
                if not response.is_success:
                    await response.aread()
                    core_lib.raise_for_status(response)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    event = json.loads(line.removeprefix("data:"))
                    kind = event.get("type")
                    if kind == "image_generation.progress" and on_progress:
                        heard = on_progress(event["progress"])
                        if inspect.isawaitable(heard):
                            await heard
                    elif kind == "image_generation.completed":
                        width, height = event["size"].split("x")
                        return GeneratedImage(
                            data=base64.b64decode(event["b64_json"]),
                            seed=event["seed"],
                            width=int(width),
                            height=int(height),
                            steps=event["steps"],
                            model=event["model"],
                        )
                    elif kind == "error":
                        raise core_lib.BloomError(
                            event["detail"], 502, event["code"]
                        )
        except httpx.TransportError as e:
            raise core_lib.BloomError(f"Cannot reach Bloom core: {e}") from e
        raise core_lib.BloomError(
            "The image model stopped before the picture was done. Try again.",
            502,
            "engine_error",
        )
