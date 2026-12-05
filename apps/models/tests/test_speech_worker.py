"""Tests of the speech worker's transcription errors.

The worker's dependencies (the `speech` extra, which CI does not install)
are replaced by fakes that behave like them: PyAV raises an `FFmpegError`
for bytes it cannot decode.
"""

import io
import pathlib
import sys
import types

from fastapi import testclient
import httpx
import pytest

from app import speech_worker


class _FFmpegError(ValueError):
    pass


class _Segment:
    text = "hello"


class _WhisperModel:
    def __init__(self, path: str, device: str, compute_type: str) -> None:
        del path, device, compute_type  # Unused.

    def transcribe(self, audio: object, **options: object) -> tuple:
        del audio, options  # Unused.
        return [_Segment()], types.SimpleNamespace(language="en", duration=1)


def _zeros(size: int, dtype: object = None) -> types.SimpleNamespace:
    del dtype  # Unused.
    return types.SimpleNamespace(size=size)


def _decode_audio(file: io.BytesIO) -> types.SimpleNamespace:
    data = file.read()
    if not data.startswith(b"RIFF"):
        raise _FFmpegError("Invalid data found when processing input")
    return _zeros(len(data) - 4)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> testclient.TestClient:
    av = types.ModuleType("av")
    av.error = types.SimpleNamespace(FFmpegError=_FFmpegError)
    whisper = types.ModuleType("faster_whisper")
    whisper.WhisperModel = _WhisperModel
    whisper.decode_audio = _decode_audio
    numpy = types.ModuleType("numpy")
    numpy.zeros = _zeros
    numpy.float32 = float
    monkeypatch.setitem(sys.modules, "av", av)
    monkeypatch.setitem(sys.modules, "numpy", numpy)
    monkeypatch.setitem(sys.modules, "faster_whisper", whisper)
    return testclient.TestClient(
        speech_worker.stt_app(pathlib.Path("model"), "cpu")
    )


def _transcribe(client: testclient.TestClient, audio: bytes) -> httpx.Response:
    return client.post(
        "/v1/audio/transcriptions",
        files={"file": ("note.webm", audio, "audio/webm")},
        data={"model": "stt.default"},
    )


def test_transcribes_audio(client: testclient.TestClient) -> None:
    response = _transcribe(client, b"RIFF0000")

    assert response.json() == {"text": "hello"}


@pytest.mark.parametrize("audio", [b"not audio", b"RIFF"])
def test_unreadable_or_empty_audio_is_a_problem(
    client: testclient.TestClient, audio: bytes
) -> None:
    response = _transcribe(client, audio)

    assert response.status_code == 400
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "unreadable_audio"
    assert "could not be read" in response.json()["detail"]
