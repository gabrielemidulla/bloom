# Assistant

Module id `chat`. Talk with a local language model, which can call Bloom's
tools for the person it serves (`permissions = ["models", "tools"]`): within
their role and their agent grants, with writes waiting for their approval.
Each person has their own conversations, kept in the module's SQLite
database as a log of events (`events`). A reply runs in the module, not in
the request: it goes on when the tab closes, every device replays it from
the log, and a message sent while it works is read after its current step.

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

The API, its events, the run limits and how long an unattended reply may act
for its person are documented in `apps/docs`, under First-party modules ›
Assistant (`/concepts/first-party-modules#its-api`).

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
