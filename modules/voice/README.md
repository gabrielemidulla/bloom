# Voice

Turns recordings into notes. Upload a voice memo or a meeting, or record one
where the browser allows it, and Voice writes it down, sums it up and gives it
a title, all on this machine. Any note can be read aloud.

## Slots

| Slot          | Capability | Notes                                                               |
| ------------- | ---------- | ------------------------------------------------------------------- |
| `transcriber` | `stt`      | Writes the recording down.                                          |
| `summarizer`  | `chat`     | Needs `json_schema`. Shares `chat.default` with Chat unless bound otherwise. |
| `speaker`     | `tts`      | Reads notes aloud.                                                  |

None has tiers.

## Endpoints

All paths are under `/api/modules/voice` and act for the signed-in person only.

| Method   | Path                  | Operation     | What it does                                                                  |
| -------- | --------------------- | ------------- | ----------------------------------------------------------------------------- |
| `GET`    | `/notes`              | `list_notes`  | Their notes, newest first.                                                    |
| `POST`   | `/notes`              | `create_note` | The body is the recording, sent as `audio/*` or `video/*`, up to 100 MB. An optional `filename` query keeps its extension. `202` with the note, which is then `transcribing`, `summarizing`, and `ready` or `failed`. |
| `GET`    | `/notes/{id}`         | `get_note`    | One note, with its transcript, summary and any `error`.                       |
| `GET`    | `/notes/{id}/audio`   | `get_note_audio` | The original recording.                                                    |
| `POST`   | `/notes/{id}/retry`   | `retry_note`  | Tries a failed note again, keeping a transcript it already has. `202`.        |
| `DELETE` | `/notes/{id}`         | `delete_note` | Deletes the note and its recording. `204`.                                    |
| `POST`   | `/speech`             | `speak`       | `{"text": "…"}`. Answers with `audio/wav`.                                    |

Errors are problem documents with a `code`: `note_not_found`, `not_audio`
(`415`), `empty_audio`, `note_not_failed` (`409`), or the model service's own
code. A note that fails keeps its error as `{"code", "detail"}`; `no_speech`
means the recording held no words, and `unreadable_audio` (from the model
manager) that it could not be decoded. Notes left unfinished when the module
stops are picked up again when it starts.

## Develop

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run bloom-module check
```

The UI is React on `@bloom/ui` in `ui/`. `pnpm --recursive build` at the
repository root builds it into `ui/dist`, which is not committed; after
changing an endpoint, `uv run bloom-module gen` regenerates its API client.
