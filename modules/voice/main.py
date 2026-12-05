"""Voice: turn speech into notes, and notes back into speech.

A recording becomes a note in the background: the transcriber writes it
down, the summarizer gives it a title and a summary. The speaker reads text
aloud. Each is a model slot, so Voice shares the machine's default models
with every other module, the Assistant's included.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import datetime
import http
import mimetypes
import pathlib
from typing import Annotated, Literal
import uuid

import bloom_sdk
import fastapi
import pydantic

# Large enough for an hour of compressed speech.
_MAX_AUDIO_BYTES = 100 * 1024 * 1024
# How much of a transcript the summarizer reads: what small models handle.
_SUMMARY_SOURCE_CHARS = 12_000
_EXTENSIONS = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/flac": ".flac",
}

# Notes being transcribed or summarized, to cancel them.
_work: dict[str, asyncio.Task[None]] = {}


@contextlib.asynccontextmanager
async def _lifespan(_: fastapi.FastAPI) -> AsyncIterator[None]:
    """Resumes notes the module stopped working on, e.g. after idling."""
    rows = await app.db.fetchall(
        "SELECT id FROM notes WHERE status IN ('transcribing', 'summarizing')"
    )
    for row in rows:
        _start(row["id"])
    yield
    for task in _work.values():
        task.cancel()


app = bloom_sdk.Module(title="Voice", lifespan=_lifespan)


class NoteError(pydantic.BaseModel):
    """Why a note could not be made.

    Attributes:
        code: A stable code, e.g. `model_not_downloaded`.
        detail: What happened, for people.
    """

    code: str
    detail: str


class Note(pydantic.BaseModel):
    """A voice note of the signed-in user.

    Attributes:
        id: Its id.
        status: `transcribing`, then `summarizing`, then `ready`; or
            `failed`, with `error`.
        title: A few words; empty until summarized.
        summary: A sentence or three; empty until summarized.
        transcript: What was said; empty until transcribed.
        audio_type: The media type of its recording.
        error: Why it failed, when it did.
        created_at: When it was recorded or uploaded.
    """

    id: str
    status: Literal["transcribing", "summarizing", "ready", "failed"]
    title: str
    summary: str
    transcript: str
    audio_type: str
    error: NoteError | None
    created_at: datetime.datetime


class Summary(pydantic.BaseModel):
    """What the summarizer writes about a transcript."""

    title: Annotated[str, pydantic.StringConstraints(max_length=80)]
    summary: str


class SpeechIn(pydantic.BaseModel):
    """Text to read aloud."""

    text: Annotated[
        str,
        pydantic.StringConstraints(
            strip_whitespace=True, min_length=1, max_length=4_000
        ),
    ]


_NOTE_COLUMNS = (
    "id, status, title, summary, transcript, audio_type, error_code, "
    "error_detail, created_at"
)


def _note(row: dict[str, object]) -> Note:
    error = None
    if row["error_code"]:
        error = NoteError(
            code=str(row["error_code"]), detail=str(row["error_detail"])
        )
    return Note.model_validate({**row, "error": error})


def _audio_dir() -> pathlib.Path:
    return app.data_dir / "audio"


async def _owned_note(note_id: str, user: bloom_sdk.User) -> Note:
    """The note in the path, if it is the user's."""
    row = await app.db.fetchone(
        f"SELECT {_NOTE_COLUMNS} FROM notes WHERE id = ? AND user_id = ?",
        (note_id, user.id),
    )
    if row is None:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.NOT_FOUND,
            "note_not_found",
            "This note does not exist. It may have been deleted.",
        )
    return _note(row)


OwnedNote = Annotated[Note, fastapi.Depends(_owned_note)]


@app.get("/notes")
async def list_notes(user: bloom_sdk.User) -> list[Note]:
    """Lists the user's notes, the newest first."""
    rows = await app.db.fetchall(
        f"SELECT {_NOTE_COLUMNS} FROM notes WHERE user_id = ? "
        "ORDER BY created_at DESC",
        (user.id,),
    )
    return [_note(row) for row in rows]


@app.post(
    "/notes",
    status_code=http.HTTPStatus.ACCEPTED,
    max_body_size=_MAX_AUDIO_BYTES,
    openapi_extra={
        "requestBody": {
            "required": True,
            "description": "The recording, e.g. from a file or a "
            "`MediaRecorder`, with its media type as `Content-Type`.",
            "content": {
                "audio/*": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def create_note(
    request: fastapi.Request,
    user: bloom_sdk.User,
    filename: str = "",
) -> Note:
    """Makes a note of a recording: it is transcribed, then summarized.

    The note is returned at once, `transcribing`; poll it until it is
    `ready` or `failed`.

    Args:
        request: Its body is the recording.
        user: Who recorded it.
        filename: The recording's file name, if it was a file; its
            extension tells the format when the media type does not.
    """
    media_type = request.headers.get("content-type", "").split(";")[0]
    if not media_type.startswith(("audio/", "video/")):
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            "not_audio",
            "That is not a recording. Choose an audio file, such as .mp3, "
            ".m4a, .wav, .ogg or .webm.",
        )
    audio = await request.body()
    if not audio:
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.UNPROCESSABLE_CONTENT,
            "empty_audio",
            "The recording is empty. Record or choose it again.",
        )
    note_id = uuid.uuid4().hex
    extension = (
        pathlib.PurePath(filename).suffix.lower()
        or _EXTENSIONS.get(media_type)
        or mimetypes.guess_extension(media_type)
        or ""
    )
    audio_file = f"{note_id}{extension}"
    await asyncio.to_thread(_audio_dir().mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread((_audio_dir() / audio_file).write_bytes, audio)
    now = datetime.datetime.now(datetime.UTC).isoformat()
    await app.db.execute(
        "INSERT INTO notes (id, user_id, status, audio_file, audio_type, "
        "created_at) VALUES (?, ?, 'transcribing', ?, ?, ?)",
        (note_id, user.id, audio_file, media_type, now),
    )
    _start(note_id)
    return Note(
        id=note_id,
        status="transcribing",
        title="",
        summary="",
        transcript="",
        audio_type=media_type,
        error=None,
        created_at=now,
    )


@app.get("/notes/{note_id}")
async def get_note(note: OwnedNote) -> Note:
    """Returns a note."""
    return note


@app.get(
    "/notes/{note_id}/audio",
    response_class=fastapi.responses.FileResponse,
    responses={http.HTTPStatus.OK: {"content": {"audio/*": {}}}},
)
async def get_note_audio(note: OwnedNote) -> fastapi.responses.FileResponse:
    """Returns a note's recording."""
    row = await app.db.fetchone(
        "SELECT audio_file FROM notes WHERE id = ?", (note.id,)
    )
    assert row is not None
    return fastapi.responses.FileResponse(
        _audio_dir() / row["audio_file"], media_type=note.audio_type
    )


@app.post("/notes/{note_id}/retry", status_code=http.HTTPStatus.ACCEPTED)
async def retry_note(note: OwnedNote) -> Note:
    """Tries again to make a note that failed, e.g. once its model is ready.

    What was already done, such as the transcript, is kept.
    """
    if note.status != "failed":
        raise bloom_sdk.ProblemError(
            http.HTTPStatus.CONFLICT,
            "note_not_failed",
            "Only a note that failed can be tried again.",
        )
    status = "summarizing" if note.transcript else "transcribing"
    await app.db.execute(
        "UPDATE notes SET status = ?, error_code = NULL, error_detail = NULL "
        "WHERE id = ?",
        (status, note.id),
    )
    _start(note.id)
    return note.model_copy(update={"status": status, "error": None})


@app.delete("/notes/{note_id}", status_code=http.HTTPStatus.NO_CONTENT)
async def delete_note(note: OwnedNote) -> None:
    """Deletes a note and its recording."""
    task = _work.get(note.id)
    if task is not None:
        task.cancel()
        await asyncio.wait({task})
    row = await app.db.fetchone(
        "SELECT audio_file FROM notes WHERE id = ?", (note.id,)
    )
    assert row is not None
    await app.db.execute("DELETE FROM notes WHERE id = ?", (note.id,))
    path = _audio_dir() / row["audio_file"]
    await asyncio.to_thread(path.unlink, missing_ok=True)


@app.post(
    "/speech",
    response_class=fastapi.responses.Response,
    responses={
        http.HTTPStatus.OK: {
            "description": "The speech, as a WAV file.",
            "content": {
                "audio/wav": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def speak(body: SpeechIn, user: bloom_sdk.User) -> fastapi.Response:
    """Reads text aloud, e.g. a note's summary."""
    del user  # Only signed-in users may use the speaker.
    audio = await app.models.speak("speaker", body.text)
    return fastapi.Response(audio, media_type="audio/wav")


def _start(note_id: str) -> None:
    """Works on a note in the background, until it is ready or failed."""
    task = asyncio.create_task(_make_note(note_id))
    _work[note_id] = task
    task.add_done_callback(lambda _: _work.pop(note_id, None))


async def _make_note(note_id: str) -> None:
    row = await app.db.fetchone(
        "SELECT transcript, audio_file FROM notes WHERE id = ?", (note_id,)
    )
    if row is None:
        return
    transcript = row["transcript"]
    try:
        if not transcript:
            path = _audio_dir() / row["audio_file"]
            audio = await asyncio.to_thread(path.read_bytes)
            transcript = await app.models.transcribe(
                "transcriber", audio, filename=row["audio_file"]
            )
            transcript = " ".join(transcript.split())
            if not transcript:
                raise bloom_sdk.ProblemError(
                    http.HTTPStatus.UNPROCESSABLE_CONTENT,
                    "no_speech",
                    "No speech was heard in this recording.",
                )
            await app.db.execute(
                "UPDATE notes SET transcript = ?, status = 'summarizing' "
                "WHERE id = ?",
                (transcript, note_id),
            )
        summary = await _summarize(transcript)
    except (bloom_sdk.BloomError, bloom_sdk.ProblemError) as e:
        code = e.code or "model_error"
        await app.db.execute(
            "UPDATE notes SET status = 'failed', error_code = ?, "
            "error_detail = ? WHERE id = ?",
            (code, str(e), note_id),
        )
        return
    await app.db.execute(
        "UPDATE notes SET title = ?, summary = ?, status = 'ready' "
        "WHERE id = ?",
        (summary.title, summary.summary, note_id),
    )


async def _summarize(transcript: str) -> Summary:
    """Asks the summarizer for a title and a summary of a transcript."""
    answer = await app.models.chat(
        "summarizer",
        [
            {
                "role": "system",
                "content": "You turn the transcript of a voice note into a "
                "title of at most six words and a summary of one to three "
                "sentences. Write both in the transcript's language, "
                "plainly, without inventing anything.",
            },
            {"role": "user", "content": transcript[:_SUMMARY_SOURCE_CHARS]},
        ],
        thinking=False,
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "summary",
                "schema": Summary.model_json_schema(),
                "strict": True,
            },
        },
    )
    try:
        summary = Summary.model_validate_json(answer)
    except pydantic.ValidationError:
        # Not JSON after all: the answer is still a summary.
        summary = Summary(title="", summary=answer.strip())
    title = summary.title.strip().rstrip(".") or " ".join(
        transcript.split()[:6]
    )
    return Summary(title=title, summary=summary.summary.strip())
