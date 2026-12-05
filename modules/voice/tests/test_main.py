"""Tests of the Voice module's API."""

import http
import json
import sqlite3
import time

import bloom_sdk
from bloom_sdk import testing
from fastapi import testclient
import httpx

_TRANSCRIBE = "/inference/v1/audio/transcriptions"
_CHAT = "/inference/v1/chat/completions"
_SPEECH = "/inference/v1/audio/speech"
_OTHER = testing.headers(
    bloom_sdk.UserInfo("u-2", "Grace Hopper", "grace@example.com", "member")
)
_SUMMARY = {"title": "Groceries for Sunday", "summary": "Buy eggs and milk."}


def _transcript(request: httpx.Request) -> httpx.Response:
    del request  # Unused.
    return httpx.Response(
        http.HTTPStatus.OK, json={"text": " Buy eggs\n and milk. "}
    )


def _summary(request: httpx.Request) -> httpx.Response:
    del request  # Unused.
    return testing.chat_reply(json.dumps(_SUMMARY))


def _record(client: testclient.TestClient, **kwargs: object) -> dict:
    response = client.post(
        "/notes",
        content=b"OggS fake audio",
        headers={"Content-Type": "audio/ogg; codecs=opus"},
        **kwargs,
    )
    assert response.status_code == http.HTTPStatus.ACCEPTED, response.text
    return response.json()


def _settled(client: testclient.TestClient, note_id: str) -> dict:
    """Polls a note until the module is done working on it."""
    for _ in range(200):
        note = client.get(f"/notes/{note_id}").json()
        if note["status"] in ("ready", "failed"):
            return note
        time.sleep(0.01)
    raise AssertionError(f"Note {note_id} is still {note['status']}.")


def _paths(core: testing.FakeCore) -> list[str]:
    return [
        request.url.path.removeprefix("/api/v1") for request in core.requests
    ]


def test_a_recording_becomes_a_note(core: testing.FakeCore) -> None:
    core.on("POST", _TRANSCRIBE, _transcript)
    core.on("POST", _CHAT, _summary)
    with core.client() as client:
        created = _record(client)
        note = _settled(client, created["id"])
        listed = client.get("/notes").json()
        audio = client.get(f"/notes/{note['id']}/audio")

    assert created["status"] == "transcribing"
    assert note["status"] == "ready"
    assert note["transcript"] == "Buy eggs and milk."
    assert note["title"] == "Groceries for Sunday"
    assert note["summary"] == "Buy eggs and milk."
    assert note["error"] is None
    assert [n["id"] for n in listed] == [note["id"]]
    assert audio.content == b"OggS fake audio"
    assert audio.headers["content-type"] == "audio/ogg"
    transcription, chat = core.requests
    assert b'name="model"\r\n\r\ntranscriber' in transcription.content
    assert f'filename="{note["id"]}.ogg"'.encode() in transcription.content
    body = json.loads(chat.content)
    assert body["model"] == "summarizer"
    assert body["messages"][1]["content"] == "Buy eggs and milk."
    assert body["response_format"]["type"] == "json_schema"
    assert body["thinking"] is False


def test_only_recordings_are_accepted(core: testing.FakeCore) -> None:
    with core.client() as client:
        text = client.post(
            "/notes", content=b"hi", headers={"Content-Type": "text/plain"}
        )
        empty = client.post(
            "/notes", content=b"", headers={"Content-Type": "audio/webm"}
        )

    assert text.status_code == http.HTTPStatus.UNSUPPORTED_MEDIA_TYPE
    assert text.json()["code"] == "not_audio"
    assert empty.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT
    assert empty.json()["code"] == "empty_audio"


def test_a_failed_note_can_be_tried_again(core: testing.FakeCore) -> None:
    core.on("POST", _TRANSCRIBE, _transcript)
    core.on(
        "POST",
        _CHAT,
        lambda request: testing.problem(
            http.HTTPStatus.CONFLICT, "model_not_downloaded", "Not yet."
        ),
    )
    with core.client() as client:
        failed = _settled(
            client, _record(client, params={"filename": "a.m4a"})["id"]
        )
        core.on("POST", _CHAT, _summary)
        retried = client.post(f"/notes/{failed['id']}/retry")
        note = _settled(client, failed["id"])
        again = client.post(f"/notes/{failed['id']}/retry")

    assert failed["status"] == "failed"
    assert failed["error"] == {
        "code": "model_not_downloaded",
        "detail": "Not yet.",
    }
    assert failed["transcript"] == "Buy eggs and milk."
    assert retried.json()["status"] == "summarizing"
    assert note["status"] == "ready"
    assert again.status_code == http.HTTPStatus.CONFLICT
    # The transcript was kept: only the summary was asked for again.
    assert _paths(core) == [_TRANSCRIBE, _CHAT, _CHAT]
    assert b'filename="' in core.requests[0].content
    assert b'.m4a"' in core.requests[0].content


def test_silence_makes_a_failed_note(core: testing.FakeCore) -> None:
    core.on(
        "POST",
        _TRANSCRIBE,
        lambda request: httpx.Response(http.HTTPStatus.OK, json={"text": " "}),
    )
    with core.client() as client:
        note = _settled(client, _record(client)["id"])

    assert note["status"] == "failed"
    assert note["error"]["code"] == "no_speech"


def test_unreadable_audio_makes_a_failed_note_that_says_why(
    core: testing.FakeCore,
) -> None:
    core.on(
        "POST",
        _TRANSCRIBE,
        lambda request: testing.problem(
            http.HTTPStatus.BAD_REQUEST,
            "unreadable_audio",
            "The audio could not be read.",
        ),
    )
    with core.client() as client:
        note = _settled(client, _record(client)["id"])

    assert note["status"] == "failed"
    assert note["error"] == {
        "code": "unreadable_audio",
        "detail": "The audio could not be read.",
    }


def test_unfinished_notes_resume_when_the_module_starts(
    core: testing.FakeCore,
) -> None:
    core.on(
        "POST",
        _TRANSCRIBE,
        lambda request: testing.problem(
            http.HTTPStatus.BAD_GATEWAY, "engine_error", "Crashed."
        ),
    )
    with core.client() as client:
        note_id = _settled(client, _record(client)["id"])["id"]
    with sqlite3.connect(core.app.db.path) as db:  # As if it had stopped.
        db.execute("UPDATE notes SET status = 'transcribing'")
    core.on("POST", _TRANSCRIBE, _transcript)
    core.on("POST", _CHAT, _summary)

    with core.client() as client:
        note = _settled(client, note_id)

    assert note["status"] == "ready"


def test_users_only_see_their_own_notes(core: testing.FakeCore) -> None:
    core.on("POST", _TRANSCRIBE, _transcript)
    core.on("POST", _CHAT, _summary)
    with core.client() as client:
        mine = _settled(client, _record(client)["id"])["id"]
        calls = [
            client.get(f"/notes/{mine}", headers=_OTHER),
            client.get(f"/notes/{mine}/audio", headers=_OTHER),
            client.post(f"/notes/{mine}/retry", headers=_OTHER),
            client.delete(f"/notes/{mine}", headers=_OTHER),
        ]
        theirs = client.get("/notes", headers=_OTHER).json()

    for response in calls:
        assert response.status_code == http.HTTPStatus.NOT_FOUND
        assert response.json()["code"] == "note_not_found"
    assert theirs == []


def test_deleting_a_note_deletes_its_recording(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _TRANSCRIBE, _transcript)
    core.on("POST", _CHAT, _summary)
    with core.client() as client:
        note_id = _settled(client, _record(client)["id"])["id"]
        deleted = client.delete(f"/notes/{note_id}")
        gone = client.get(f"/notes/{note_id}")
        audio = list((core.app.data_dir / "audio").iterdir())

    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert gone.status_code == http.HTTPStatus.NOT_FOUND
    assert audio == []


def test_speak_reads_text_aloud(core: testing.FakeCore) -> None:
    core.on(
        "POST",
        _SPEECH,
        lambda request: httpx.Response(http.HTTPStatus.OK, content=b"RIFF"),
    )
    with core.client() as client:
        spoken = client.post("/speech", json={"text": " Buy eggs. "})
        empty = client.post("/speech", json={"text": ""})
        core.on(
            "POST",
            _SPEECH,
            lambda request: testing.problem(
                http.HTTPStatus.NOT_FOUND, "role_not_bound", "No model."
            ),
        )
        failed = client.post("/speech", json={"text": "Hi"})

    assert spoken.content == b"RIFF"
    assert spoken.headers["content-type"] == "audio/wav"
    assert json.loads(core.requests[0].content) == {
        "model": "speaker",
        "input": "Buy eggs.",
    }
    assert empty.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT
    assert failed.status_code == http.HTTPStatus.BAD_GATEWAY
    assert failed.json()["code"] == "role_not_bound"
