# Images

Makes pictures from a description, on this machine. Write a prompt, pick a
shape; the picture develops in the gallery, then opens large. Pictures are
private to the person who made them.

In Advanced mode the composer also chooses the painter's model (for
everyone, with `models:choose`), how many pictures to make, and whatever the
model declares it can take: steps, guidance, a negative prompt, sampler and
scheduler, a seed, a picture to start from and pictures to take after. Every
picture keeps its recipe, which can be copied or used again.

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
| `POST`   | `/generations`                     | `create_generation`        | A recipe's settings: `prompt`, and optionally `aspect` (`square`, `portrait` (3:4), `landscape` (4:3), `wide` (16:9) or `tall` (9:16)), `seed`, `negative_prompt`, `steps`, `cfg_scale`, `guidance`, `sampler`, `scheduler`, `init_image` and `strength`, `ref_images`. `202` with the generation, which is `generating` with a `progress` from 0 to 1, then `ready` or `failed`. |
| `GET`    | `/generations/{id}`                | `get_generation`           | One generation: its prompt, size, seed, steps, model, time taken, `recipe` and any `error`. |
| `GET`    | `/generations/{id}/image`          | `get_generation_image`     | The picture, as PNG, named after its prompt and seed. |
| `GET`    | `/generations/{id}/thumbnail`      | `get_generation_thumbnail` | A WebP at most 640 pixels on a side, for the gallery. |
| `DELETE` | `/generations/{id}`                | `delete_generation`        | Deletes it and its files, and the pictures it was given that no other picture of theirs uses. `204`. |
| `GET`    | `/painter`                         | `get_painter`              | What the painter's model can do: its `model`, `model_name`, `variant`, native `size`, and each setting's default and range or choices (`max_steps`, `max_cfg_scale`, `max_guidance`, `samplers`, `init_image` and `strength`, `ref_images`, …); `null` when no model serves it. |
| `POST`   | `/inputs`                          | `create_input`             | `{"data"}`, a PNG, JPEG or WebP in base64 or as a `data:` URL: a picture to start from or take after. `201` with its `id`, `width` and `height`; kept as PNG, at most 2048 pixels on a side, once however often it is given. A picture over 40 megapixels is refused before it is decoded. |
| `GET`    | `/inputs/{id}`                     | `get_input`                | An input of theirs, as PNG. |

Each shape asks for 2048 pixels on its long side, and the model manager
scales that down to what the model draws well, so a picture is as large as
the bound model allows. Pictures given are sent at most 1536 pixels on a
side; the model manager crops a picture to start from to the size it draws
and shrinks pictures to take after to share about a megapixel.

A picture given is kept while a picture of the person's uses it: deleting
the last one that does deletes it too, and its file once no one else gave
the same picture. One that no picture uses is deleted after a day, when the
module starts or is given another.

Settings other than the prompt, shape and seed work only where the model
declares them (`GET /painter`); a generation with another fails with the
model service's `feature_unsupported` or `parameter_out_of_range`, whose
`detail` says what to change.

## Recipes

A recipe is what the person chose to make a picture, as JSON on each
generation:

```json
{"version": 1, "model": "flux.2-klein-4b", "variant": "flux.2-klein-4b-q4_0",
 "prompt": "A fox in snow", "aspect": "landscape", "seed": 7,
 "negative_prompt": null, "steps": 8, "cfg_scale": null, "guidance": null,
 "sampler": null, "scheduler": null, "init_image": null, "strength": null,
 "ref_images": []}
```

Only what was chosen: a setting left to the model is `null`, and when the
recipe is used again it is the default of whatever model draws then, never
the default of the model that drew it first. Once the picture is ready the
seed is the one drawn, and `model` and `variant` say what drew it. Pictures
given are named by input id, never copied in. Its settings (all but
`version`, `model` and `variant`) are a `POST /generations` body that makes
the same picture again on the same model. `version` changes only when a
field changes meaning; pictures made before recipes have one with their
prompt, shape, seed and model.

What the model drew with, its defaults filled in, is the generation's
`made`: `cfg_scale`, `guidance`, `strength`, `sampler` and `scheduler`
(beside its `steps`, `width` and `height`).

Errors are problem documents with a `code`: `generation_not_found` (`404`),
`generation_not_ready` (`409`, for the image of a picture still developing or
failed), `input_not_found` (`404`, an input that is not theirs),
`invalid_image` (`400`, an input that is not a PNG, JPEG or WebP, or is
over 40 megapixels), or the
model service's own code. A generation that fails keeps its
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
