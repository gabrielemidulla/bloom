"""Model calls, through core's OpenAI-compatible inference gateway.

A module names its model slots, as declared in `[[tool.bloom.models]]`;
core maps them to the models the admin's machine runs.
"""

from collections.abc import AsyncIterator
import json
from typing import Any

import httpx

from bloom_sdk import core as core_lib

Messages = str | list[dict[str, Any]]


def _chat_body(
    slot: str, messages: Messages, thinking: bool | None, options: dict
) -> dict[str, Any]:
    if isinstance(messages, str):
        messages = [{"role": "user", "content": messages}]
    body = {"model": slot, "messages": messages, **options}
    if thinking is not None:
        # The switch chat templates of reasoning models (Qwen 3 and later,
        # among others) read; other templates ignore it.
        body["chat_template_kwargs"] = {
            **body.get("chat_template_kwargs", {}),
            "enable_thinking": thinking,
        }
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
                leaves it to the model.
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
        body = {**_chat_body(slot, messages, thinking, options), "stream": True}
        try:
            async with self._core.client().stream(
                "POST", "/inference/v1/chat/completions", json=body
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
                    for choice in json.loads(data).get("choices", []):
                        content = (choice.get("delta") or {}).get("content")
                        if content:
                            yield content
        except httpx.TransportError as e:
            raise core_lib.BloomError(f"Cannot reach Bloom core: {e}") from e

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
