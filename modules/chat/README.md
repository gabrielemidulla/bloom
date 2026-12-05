# Assistant

Module id `chat`. Talk with a local language model, which can call Bloom's
tools for the person it serves (`permissions = ["models", "tools"]`): within
their role and their agent grants, with writes waiting for their approval.
Each person has their own conversations, kept in the module's SQLite
database, with the tools each reply called. Replies stream in as they are
written, can be stopped half way, and are saved when they end. A new
conversation is titled by the model after its first question (a few words, never the
answer), or with the start of that question if the model offers nothing fit.

## Slots

| Slot        | Capability | Notes                                                          |
| ----------- | ---------- | -------------------------------------------------------------- |
| `assistant` | `chat`     | No tiers. Shares the machine's `chat.default` model unless an admin binds another. Tools need its `tools` feature. |

## Settings

| Setting         | Default | Meaning                                                    |
| --------------- | ------- | ---------------------------------------------------------- |
| `system_prompt` | a short helpful-assistant prompt | Sent before every conversation. |
| `thinking`      | `false` | Lets thinking models reason before they answer. Slower.     |

## Endpoints

All paths are under `/api/modules/chat` and act for the signed-in person only.

| Method   | Path                                   | Operation             | What it does                                                        |
| -------- | -------------------------------------- | --------------------- | ------------------------------------------------------------------- |
| `GET`    | `/conversations`                       | `list_conversations`  | Their conversations with a saved message, most recent first.        |
| `POST`   | `/conversations`                       | `create_conversation` | Starts an empty conversation. `201`. It is listed once its first message is saved; one still empty a day later is deleted. |
| `PATCH`  | `/conversations/{id}`                  | `rename_conversation` | `{"title": "…"}`.                                                    |
| `DELETE` | `/conversations/{id}`                  | `delete_conversation` | Deletes it and its messages, stopping a reply in progress. `204`.   |
| `GET`    | `/conversations/{id}/messages`         | `list_messages`       | The messages, oldest first; a reply's `tools` are the calls it made. |
| `POST`   | `/conversations/{id}/messages`         | `send_message`        | `{"content": "…"}`. Answers with a `text/event-stream` (below).     |
| `POST`   | `/conversations/{id}/stop`             | `stop_reply`          | Stops the reply being written; what was written is kept. `204`.     |

`send_message` streams these events, each a JSON `data:` line with a `type`:

- `delta` — `{"text": "…"}`, the next piece of the reply.
- `tool_call` — `{"id", "name", "title", "args", "risk"}`: the assistant calls
  a tool. `id` is core's call id.
- `approval_required` — `{"id", "expires_at"}`: that call waits for the
  person. Approve or deny it with core's `POST /api/v1/tools/calls/{id}/approve`
  or `/deny`; the reply goes on once they answer, or after ten minutes.
- `tool_result` — `{"id", "status", "summary"}`: how it ended, `ok`,
  `denied`, `expired` or `error`.
- `done` — `{"message": Message}`, the saved reply (`stopped` is true when it
  was cut short) with its `tools`: each `{"id", "name", "title", "args",
  "risk", "status", "summary"}`, `status` `stopped` if the reply was stopped
  before the call ended.
- `title` — `{"title": "…"}`, the new title, after the first reply.
- `error` — `{"code": "…", "detail": "…"}`, when the model could not answer,
  for example `model_not_downloaded` or `role_not_bound`, or `empty_answer`
  when it answered nothing. If it neither wrote a word nor called a tool,
  nothing is saved: send the question again to retry. `tools_unavailable` is
  only a notice: the model cannot call tools, and the reply goes on without.

Closing the stream stops the reply as `stop` does. While a reply is being
written, another message to the same conversation gets `409 already_answering`.
Errors are problem documents with a `code`: `conversation_not_found`,
`already_answering`, or the model service's own code.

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
