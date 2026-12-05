"""Bloom's speech worker: one model, served with the OpenAI audio API.

Started by the `speech` engine, never by hand:

    python -m app.speech_worker --task stt --model-dir DIR --device cpu \
        --port 41001

`stt` serves `POST /v1/audio/transcriptions` with faster-whisper; `tts`
serves `POST /v1/audio/speech` with Kokoro (kokoro-onnx). The model loads
before the server starts listening, so `GET /health` answering means ready.
Errors are problem documents, which the model manager passes on unchanged.
Needs the `speech` extra.
"""

import argparse
import io
import logging
import pathlib
from typing import Annotated, Literal
import wave

import fastapi
import pydantic
import uvicorn

from app import problems

_LOG = logging.getLogger("app.speech_worker")
# Kokoro voice ids start with a language letter; espeak names that language.
_VOICE_LANGUAGES = {
    "a": "en-us",
    "b": "en-gb",
    "e": "es",
    "f": "fr-fr",
    "h": "hi",
    "i": "it",
    "p": "pt-br",
}


class SpeechIn(pydantic.BaseModel):
    """Body of `POST /v1/audio/speech` (OpenAI-compatible)."""

    model: str = ""
    input: Annotated[str, pydantic.StringConstraints(min_length=1)]
    voice: str = "af_heart"
    response_format: Literal["wav", "pcm"] = "wav"
    speed: Annotated[float, pydantic.Field(ge=0.25, le=4.0)] = 1.0


def stt_app(model_dir: pathlib.Path, device: str) -> fastapi.FastAPI:
    """Builds the transcription server, loading the Whisper model first."""
    # The `speech` extra: only the workers need it.
    import av  # noqa: PLC0415
    import faster_whisper  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    model = faster_whisper.WhisperModel(
        str(model_dir),
        device=device,
        compute_type="float16" if device == "cuda" else "int8",
    )
    # CUDA libraries load lazily: transcribe a second of silence so a missing
    # cuBLAS or cuDNN fails the load (and the scheduler falls back to the
    # CPU) instead of the first request.
    segments, _ = model.transcribe(
        np.zeros(16000, dtype=np.float32), vad_filter=False
    )
    list(segments)
    app = fastapi.FastAPI()
    problems.install(app)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/audio/transcriptions", response_model=None)
    def transcriptions(
        file: Annotated[fastapi.UploadFile, fastapi.File()],
        model_name: Annotated[str, fastapi.Form(alias="model")] = "",
        language: Annotated[str | None, fastapi.Form()] = None,
        prompt: Annotated[str | None, fastapi.Form()] = None,
        response_format: Annotated[str, fastapi.Form()] = "json",
        temperature: Annotated[float, fastapi.Form()] = 0.0,
    ) -> dict | fastapi.Response:
        del model_name  # The worker serves one model.
        if response_format not in ("json", "text", "verbose_json"):
            raise fastapi.HTTPException(
                400, "response_format must be json, text or verbose_json."
            )
        try:
            audio = faster_whisper.decode_audio(io.BytesIO(file.file.read()))
        except av.error.FFmpegError:
            audio = None
        if audio is None or not audio.size:
            raise problems.ProblemError(
                400,
                "unreadable_audio",
                "Unreadable audio",
                "The audio could not be read: it is empty, damaged or in "
                "a format that is not supported. Send a recording in a "
                "common format such as WAV, MP3, M4A, OGG or WebM.",
            )
        segments, info = model.transcribe(
            audio,
            language=language or None,
            initial_prompt=prompt or None,
            temperature=temperature or [0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
            vad_filter=True,
        )
        segments = list(segments)
        text = "".join(segment.text for segment in segments).strip()
        if response_format == "text":
            return fastapi.Response(text, media_type="text/plain")
        if response_format == "json":
            return {"text": text}
        return {
            "task": "transcribe",
            "language": info.language,
            "duration": info.duration,
            "text": text,
            "segments": [
                {
                    "id": index,
                    "start": segment.start,
                    "end": segment.end,
                    "text": segment.text,
                }
                for index, segment in enumerate(segments)
            ],
        }

    return app


def tts_app(model_dir: pathlib.Path, device: str) -> fastapi.FastAPI:
    """Builds the speech server, loading the Kokoro model first."""
    # The `speech` extra: only the workers need it.
    import kokoro_onnx  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    del device  # kokoro-onnx picks its ONNX Runtime provider itself.
    tts = kokoro_onnx.Kokoro(
        str(next(model_dir.glob("*.onnx"))),
        str(next(model_dir.glob("voices*.bin"))),
    )
    voices = set(tts.get_voices())
    app = fastapi.FastAPI()
    problems.install(app)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/audio/speech")
    def speech(body: SpeechIn) -> fastapi.Response:
        if body.voice not in voices:
            raise fastapi.HTTPException(
                400,
                f"Unknown voice {body.voice!r}. Voices: "
                + ", ".join(sorted(voices)),
            )
        samples, rate = tts.create(
            body.input,
            voice=body.voice,
            speed=body.speed,
            lang=_VOICE_LANGUAGES.get(body.voice[0], "en-us"),
        )
        pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
        if body.response_format == "pcm":
            return fastapi.Response(pcm, media_type="audio/pcm")
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(rate)
            output.writeframes(pcm)
        return fastapi.Response(buffer.getvalue(), media_type="audio/wav")

    return app


def main() -> None:
    """Parses the arguments, loads the model and serves until stopped."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--task", choices=["stt", "tts"], required=True)
    parser.add_argument("--model-dir", type=pathlib.Path, required=True)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    build = stt_app if args.task == "stt" else tts_app
    app = build(args.model_dir, args.device)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
