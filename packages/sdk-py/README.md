# bloom-sdk

The Python side of a [Bloom](../../ARCHITECTURE.md) module: a FastAPI app
that knows who is calling, reads its settings, calls models by slot, keeps a
SQLite database and pushes events.

```python
import bloom_sdk
import pydantic


class Settings(pydantic.BaseModel):
    greeting: str = "Hello"


app = bloom_sdk.Module(settings=Settings)


@app.get("/hello")
async def hello(user: bloom_sdk.User) -> dict[str, str]:
    settings = await app.settings()
    return {"message": f"{settings.greeting}, {user.name}!"}
```

| What | How |
| --- | --- |
| The calling user | an endpoint parameter `user: bloom_sdk.User` (`id`, `name`, `email`, `role`) |
| Settings | `await app.settings()`; the dashboard renders a form from the model |
| Models | `await app.models.chat("slot", messages)`, `chat_stream`, `embed`, `transcribe`, `speak`; `thinking=False` keeps a reasoning model from thinking first (sent as Bloom's `thinking` field); or any OpenAI client with `app.models.base_url` and `app.models.api_key` |
| Events | `await app.events.publish("note.created", {...})` (permission `events`) |
| Database | `await app.db.fetchall("SELECT ...")`, `execute`, `fetchone`, `transaction`; migrations in `migrations/0001_<name>.sql` |
| Files | `app.data_dir` |
| Errors | `raise bloom_sdk.ProblemError(404, "note_not_found", "...")` answers with a problem document; a failed call to core answers 502 with core's `code` |
| Tests | `bloom_sdk.testing.FakeCore(app, tmp_path)` answers the module's calls to core: `core.on(...)`, `testing.chat_reply`, `chat_stream_reply`, `problem`; `core.client()` calls the module as a signed-in user, `testing.USER` by default |

## Command line

```sh
uv run --project <bloom>/packages/sdk-py bloom-module new notes   # ./notes
cd notes
uv run bloom-module check                     # validate the manifest
uv run bloom-module dev                       # http://127.0.0.1:4199/docs
uv run pytest                                 # run its tests
```

`dev` serves the module as a fake signed-in user, without Bloom core. Its
settings are the defaults and its data lives in `.bloom/`. Model calls and
events need core.

## Depending on it

It is not on PyPI: depend on it from git (`bloom-module new` writes this):

```toml
[project]
dependencies = ["bloom-sdk>=0.1,<0.2"]

[tool.uv.sources]
bloom-sdk = { git = "https://github.com/gabrielemidulla/bloom", subdirectory = "packages/sdk-py" }
```

Modules inside a Bloom checkout, like the first-party ones, use a path instead:
`bloom-sdk = { path = "../../packages/sdk-py", editable = true }`.
