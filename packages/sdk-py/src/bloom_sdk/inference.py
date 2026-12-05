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


def _messages(messages: Messages) -> list[dict[str, Any]]:
    if isinstance(messages, str):
        return [{"role": "user", "content": messages}]
    return messages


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

    async def chat(self, slot: str, messages: Messages, **options: Any) -> str:
        """Asks a chat model and returns its answer.

        Args:
            slot: The slot name, e.g. `"writer"`.
            messages: OpenAI-style messages, or a single user message.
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
            json={"model": slot, "messages": _messages(messages), **options},
        )
        return response.json()["choices"][0]["message"].get("content") or ""

    async def chat_stream(
        self, slot: str, messages: Messages, **options: Any
    ) -> AsyncIterator[str]:
        """Asks a chat model and yields its answer as it is written.

        Args:
            slot: The slot name.
            messages: OpenAI-style messages, or a single user message.
            **options: Other chat completion parameters.

        Yields:
            Pieces of the answer's text.

        Raises:
            bloom_sdk.BloomError: The call failed.
        """
        body = {
            "model": slot,
            "messages": _messages(messages),
            **options,
            "stream": True,
        }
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
