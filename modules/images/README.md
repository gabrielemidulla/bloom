# Images

Makes pictures from a description, on this machine. Write a prompt, pick a
shape and, if you like, a seed; the picture develops in the gallery, then
opens large with everything that made it. Pictures are private to the person
who made them.

## Slots

| Slot      | Capability | Notes                                                          |
| --------- | ---------- | -------------------------------------------------------------- |
| `painter` | `image`    | No tiers: uses `image.default`, FLUX.2 klein 4B on a GPU with 8 GB or more, SDXS 512 elsewhere. |

## Endpoints

All paths are under `/api/modules/images` and act for the signed-in person
only.

| Method   | Path                               | Operation                  | What it does |
| -------- | ---------------------------------- | -------------------------- | ------------ |
| `GET`    | `/generations`                     | `list_generations`         | Their pictures, newest first, finished or not. |
| `POST`   | `/generations`                     | `create_generation`        | `{"prompt", "aspect", "seed"}`; `aspect` is `square`, `portrait` (3:4), `landscape` (4:3), `wide` (16:9) or `tall` (9:16). `202` with the generation, which is `generating` with a `progress` from 0 to 1, then `ready` or `failed`. |
| `GET`    | `/generations/{id}`                | `get_generation`           | One generation: its prompt, size, seed, steps, model, time taken and any `error`. |
| `GET`    | `/generations/{id}/image`          | `get_generation_image`     | The picture, as PNG, named after its prompt and seed. |
| `GET`    | `/generations/{id}/thumbnail`      | `get_generation_thumbnail` | A WebP at most 640 pixels on a side, for the gallery. |
| `DELETE` | `/generations/{id}`                | `delete_generation`        | Deletes it and its files. `204`. |

Each shape asks for 2048 pixels on its long side, and the model manager
scales that down to what the model draws well, so a picture is as large as
the bound model allows.

Errors are problem documents with a `code`: `generation_not_found` (`404`),
`generation_not_ready` (`409`, for the image of a picture still developing or
failed), or the model service's own code. A generation that fails keeps its
error as `{"code", "detail"}`, such as `model_not_downloaded` or
`insufficient_memory`, or `generation_failed` when anything else went wrong
(the module's log says what). Generations left unfinished when the module stops are
drawn again when it starts.

## Tool

`generate_image(prompt, aspect="square")`, `risk = "write"`: draws a picture
for the person and answers with its `id`, `prompt`, `seed`, `size` and
`model`, and a `preview` (a small WebP and a link to the picture here) that the
assistant shows under the call and never sends to the model.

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
