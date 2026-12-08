"""Model calls, through core's OpenAI-compatible inference gateway.

A module names its model slots, as declared in `[[tool.bloom.models]]`;
core maps them to the models the admin's machine runs.
"""

import base64
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
import dataclasses
import inspect
import json
import logging
from typing import Any

import httpx

from bloom_sdk import core as core_lib
from bloom_sdk import users

_LOG = logging.getLogger(__name__)

Messages = str | list[dict[str, Any]]
Progress = Callable[[float], Awaitable[None] | None]


@dataclasses.dataclass(frozen=True)
class ImagePreview:
    """A look at a picture while its model samples it.

    Attributes:
        data: A WebP file's bytes, at most 256 pixels on its longest side:
            the model's latent projected to colour, rough but recognisable.
        sampling_pass: The sampling pass it shows, from 1: a hires fix's
            second pass (a second KSampler) is 2.
        step: The step of that pass it shows.
        total_steps: The steps of that pass.
        media_type: Always `image/webp`.
    """

    data: bytes
    sampling_pass: int
    step: int
    total_steps: int
    media_type: str = "image/webp"


Preview = Callable[[ImagePreview], Awaitable[None] | None]


@dataclasses.dataclass(frozen=True)
class GeneratedImage:
    """A picture an image model made.

    Attributes:
        data: The PNG file's bytes.
        seed: The seed that makes it again, with the same prompt, model
            and settings.
        width: Width in pixels.
        height: Height in pixels.
        steps: Sampling steps used.
        model: Catalog id of the model that made it.
        variant: Catalog id of its variant (quantization).
        cfg_scale: Classifier-free guidance (CFG scale) used.
        guidance: Guidance used, for distilled models that take it.
        strength: How far it moved from `init_image`, when one was given.
        sampler: Sampling method used; None for the engine's default.
        scheduler: Sigma scheduler used; None for the engine's default.
        notes: Sentences for people on what the model gave up or changed,
            such as a hires fix drawn smaller than asked.
        media_type: Always `image/png`.
    """

    data: bytes
    seed: int
    width: int
    height: int
    steps: int
    model: str
    variant: str = ""
    cfg_scale: float = 1.0
    guidance: float | None = None
    strength: float | None = None
    sampler: str | None = None
    scheduler: str | None = None
    notes: tuple[str, ...] = ()
    media_type: str = "image/png"


def _base64(picture: bytes | None) -> str | None:
    return None if picture is None else base64.b64encode(picture).decode()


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
        return (await self._slot(slot)).get("context")

    async def image(self, slot: str) -> dict[str, Any] | None:
        """Returns what an image slot's model can do.

        A setting it does not declare is fixed, and `generate_image`
        refuses it: show people only the controls that do something.

        Args:
            slot: The slot name, e.g. `"painter"`.

        Returns:
            The model's catalog `image` block (`size`, `steps` and
            `max_steps`, `cfg_scale` and `max_cfg_scale`, `guidance` and
            `max_guidance`, `negative_prompt`, `samplers` and `sampler`,
            `schedulers` and `scheduler`, `init_image` and `strength`,
            `mask`, `ref_images`) with the slot's `model`, `model_name`
            and `variant`, and `provider`, the name of the Bloom worker
            that draws it (None on this machine); None when no image
            model serves the slot. A worker's model declares these
            itself; its `model` is None and its `variant`
            `<provider>:<variant>`.

        Raises:
            bloom_sdk.BloomError: The call failed, e.g. the module lacks
                the `models` permission.
        """
        found = await self._slot(slot)
        if not found.get("image"):
            return None
        return {
            **found["image"],
            "model": found["model"],
            "model_name": found["model_name"],
            "variant": found["variant"],
            "provider": (found.get("remote") or {}).get("provider_name"),
        }

    async def loras(self, slot: str) -> dict[str, Any]:
        """Returns the library's LoRAs that an image slot's model can take.

        An admin adds LoRAs in Models › Find; a slot a Bloom worker serves
        takes the worker's own instead. Offer people these by name, and
        pass their ids as `loras` to `generate_image`.

        Args:
            slot: The slot name, e.g. `"painter"`.

        Returns:
            The model's `family` and `family_name` (None when nothing
            serves the slot), whether Bloom applies LoRAs to it
            (`supported`, with `why_not` in words when not), and `loras`:
            each with `id`, `name`, `trained_words` and `covers`.

        Raises:
            bloom_sdk.BloomError: The call failed, e.g. the module lacks
                the `models` permission.
        """
        response = await self._core.request(
            "GET", f"/module/models/{slot}/loras"
        )
        return response.json()

    async def _slot(self, slot: str) -> dict[str, Any]:
        response = await self._core.request("GET", "/module/models")
        for found in response.json()["slots"]:
            if found["slot"] == slot:
                return found
        return {}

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
        cfg_scale: float | None = None,
        guidance: float | None = None,
        negative_prompt: str | None = None,
        sampler: str | None = None,
        scheduler: str | None = None,
        init_image: bytes | None = None,
        strength: float | None = None,
        mask_image: bytes | None = None,
        ref_images: Sequence[bytes] = (),
        loras: Mapping[str, float] | None = None,
        on_progress: Progress | None = None,
        on_preview: Preview | None = None,
    ) -> GeneratedImage:
        """Makes a picture from a prompt.

        It can take seconds on a GPU and minutes on a CPU; `on_progress`
        hears how far it is, and `on_preview` sees it come along. Every
        setting but the prompt, size and seed works only where the slot's
        model declares it (see `image`); left None, the model's own
        default is used.

        Args:
            slot: The slot name, e.g. `"painter"`.
            prompt: What to draw.
            size: `WxH`, e.g. `"1024x768"`, or `"auto"` for the model's
                native square. Larger sizes are scaled down to the model's
                native area, aspect kept; sides become multiples of 16.
            seed: The seed, to make a picture again; random when None.
            steps: Sampling steps.
            cfg_scale: Classifier-free guidance (CFG scale).
            guidance: Guidance, for distilled models that take it.
            negative_prompt: What to keep out; needs `cfg_scale` above 1.
            sampler: Sampling method, one of the model's `samplers`.
            scheduler: Sigma scheduler, one of the model's `schedulers`.
            init_image: A PNG, JPEG or WebP to start from, at most
                16 MP; it is cropped to fill the size drawn.
            strength: How far to move from `init_image`, above 0 up to 1;
                the model's own when None.
            mask_image: Over `init_image`, white where to repaint; cropped
                as it is.
            ref_images: PNG, JPEG or WebP reference pictures, at most
                4, shrunk to 1 MP between them.
            loras: LoRAs to draw with, as library id to strength (1 is
                full, negative inverts), at most 8; see `loras`.
            on_progress: Called with the fraction done, from 0 to 1; may
                be a coroutine function.
            on_preview: Called with an `ImagePreview` of the picture so far
                as the model samples, at most once a step (fewer when the
                steps are quick); may be a coroutine function. Passing it
                asks for previews, which cost the model next to nothing.
                Should it raise, the error is logged, it is called no
                more, and the picture is drawn on. A worker of an earlier
                release sends none.

        Returns:
            The picture and what made it.

        Raises:
            bloom_sdk.BloomError: The call failed. Codes include
                `feature_unsupported` and `parameter_out_of_range` (the
                model cannot take a setting), `invalid_image` (a picture
                cannot be read or is too large), `model_not_downloaded`,
                `insufficient_memory`, `queue_full` (busy),
                `lora_not_found`, `lora_incompatible` and
                `generation_failed`.
        """
        body: dict[str, Any] = {
            "model": slot,
            "prompt": prompt,
            "size": size,
            "stream": True,
        }
        for name, value in (
            ("seed", seed),
            ("steps", steps),
            ("cfg_scale", cfg_scale),
            ("guidance", guidance),
            ("negative_prompt", negative_prompt),
            ("sampler", sampler),
            ("scheduler", scheduler),
            ("strength", strength),
            ("init_image", _base64(init_image)),
            ("mask_image", _base64(mask_image)),
            ("ref_images", [_base64(p) for p in ref_images] or None),
            (
                "loras",
                [{"id": k, "strength": v} for k, v in (loras or {}).items()]
                or None,
            ),
        ):
            if value is not None:
                body[name] = value
        return await self._draw(
            "/inference/v1/images/generations", body, on_progress, on_preview
        )

    async def generate_image_graph(
        self,
        slot: str,
        nodes: Mapping[str, Mapping[str, Any]],
        *,
        on_progress: Progress | None = None,
        on_preview: Preview | None = None,
    ) -> GeneratedImage:
        """Makes the picture a graph of ComfyUI's classic nodes draws.

        The nodes are Load Checkpoint (`sd.load_checkpoint`, the slot's
        model), CLIP Text Encode (`sd.encode_prompt`), Empty Latent Image
        (`sd.empty_latent`), VAE Encode (`sd.vae_encode`), KSampler
        (`sd.sampler`), Load LoRA (`sd.load_lora`, with both strengths equal)
        and Load LoRA model only (`sd.load_lora_model_only`), naming a
        library LoRA by id, and exactly one VAE Decode (`sd.vae_decode`), each
        `{"type": ..., "inputs": {...}}` with inputs by name: a value, or
        a link `{"from": <node id>, "output": <name>}`. The model manager
        folds them into one picture request, so the slot's model checks
        their settings as `generate_image` does.

        Args:
            slot: The slot name, e.g. `"painter"`.
            nodes: The graph's nodes, by id. A picture (VAE Encode's
                `pixels`) may be given as the bytes of a PNG, JPEG or WebP.
            on_progress: Called with the fraction done, from 0 to 1; may be
                a coroutine function.
            on_preview: Called with an `ImagePreview` as the model samples,
                as `generate_image` calls it; its `sampling_pass` tells a
                second KSampler's (2) from the first's (1).

        Returns:
            The picture and what made it.

        Raises:
            bloom_sdk.BloomError: The call failed. Its `node` names the
                node it is about: codes `invalid_graph` (a broken link, no
                prompt) and `not_expressible` (what one request cannot
                say, such as a KSampler fed by another), and those of
                `generate_image`.
        """
        body = {
            "model": slot,
            "nodes": {
                node: {
                    **each,
                    "inputs": {
                        name: _base64(value)
                        if isinstance(value, bytes)
                        else value
                        for name, value in each.get("inputs", {}).items()
                    },
                }
                for node, each in nodes.items()
            },
            "stream": True,
        }
        return await self._draw(
            "/inference/v1/images/graph", body, on_progress, on_preview
        )

    async def _draw(
        self,
        path: str,
        body: dict[str, Any],
        on_progress: Progress | None,
        on_preview: Preview | None,
    ) -> GeneratedImage:
        """Asks for a picture as server-sent events and returns it."""
        if on_preview is not None:
            body = {**body, "previews": True}
        try:
            async with self._core.client().stream(
                "POST", path, json=body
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
                    elif kind == "image_generation.preview" and on_preview:
                        shown = ImagePreview(
                            data=base64.b64decode(event["b64_json"]),
                            sampling_pass=event["pass"],
                            step=event["step"],
                            total_steps=event["total_steps"],
                        )
                        try:
                            seen = on_preview(shown)
                            if inspect.isawaitable(seen):
                                await seen
                        except Exception:
                            # A look along the way is never worth the
                            # picture: it is drawn on, without them.
                            _LOG.exception(
                                "on_preview failed; no more previews of "
                                "this picture are shown."
                            )
                            on_preview = None
                    elif kind == "image_generation.completed":
                        width, height = event["size"].split("x")
                        return GeneratedImage(
                            data=base64.b64decode(event["b64_json"]),
                            seed=event["seed"],
                            width=int(width),
                            height=int(height),
                            steps=event["steps"],
                            model=event["model"],
                            variant=event["variant"],
                            cfg_scale=event["cfg_scale"],
                            guidance=event["guidance"],
                            strength=event.get("strength"),
                            sampler=event["sampler"],
                            scheduler=event["scheduler"],
                            notes=tuple(
                                note["message"]
                                for note in event.get("notes", ())
                            ),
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
