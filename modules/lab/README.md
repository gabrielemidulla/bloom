# Lab

Wire models and small steps into workflows, and run them. A workflow is a
graph of nodes: each node's outputs feed other nodes' inputs, through typed
sockets (`text`, `number`, `image`, and the classic nodes' handles
`model`, `clip`, `vae`, `conditioning`, `latent`). Runs go on in the background when the
page closes, and any page follows them live. Advanced mode only; each
person sees only their own workflows, runs and pictures.

## Slots

| Slot      | Capability | Notes |
| --------- | ---------- | ----- |
| `writer`  | `chat`     | No tiers: uses `chat.default`. The Chat node, without thinking. |
| `painter` | `image`    | No tiers: uses `image.default`. The Generate image node and the classic nodes. |

## Nodes

The node types, their inputs and outputs are listed in the
documentation: `apps/docs/content/docs/reference/lab-workflows.mdx`,
which a test holds to `workflow.NODE_TYPES`.

`GET /node-types` gives each with its labels, sockets and fields. A
`number` output also feeds a `text` input. Generate image's settings
other than the prompt, size and seed work where the painter's model
declares them (`GET /painter`, as in Images); otherwise the node fails with
the model manager's `feature_unsupported` or `parameter_out_of_range`. One
side of the size alone makes a square; neither is the model's own size.

The `sd.*` nodes are ComfyUI's classic pipeline under its names. A VAE
Decode and the nodes feeding it through handles are one segment, which a
run sends whole to the model manager's `POST /v1/images/graph` as one
picture request: they share its events, and a refusal (`not_expressible`,
`invalid_graph`) shows on the node the model manager names. A segment is
cached by its structure and settings, not its node ids. The `comfy.*`
nodes are ComfyUI's picture, mask and value nodes under its names, each
the twin of a simple `lab.*` node (`workflow.TWINS`): it runs as that
node's op, its inputs and outputs renamed. The `comfy.<pack>.*` nodes
are node packs' picture, mask, text and number nodes (`packs.py`, with
their steps in `pack_ops.py` and expressions worked out, never run, in
`expressions.py`), rgthree's Display Any and Image Comparer among them.
A Reroute (`comfy.reroute`, socket `any`) carries the type of what is
wired into it; a run takes it out of the graph first (`workflow.bypass`),
so it is never a step. A node type's
`version` moves on when its inputs change; `workflow.MIGRATIONS` brings a
saved node up to date when it is read or saved.

## Endpoints

All paths are under `/api/modules/lab` and act for the signed-in person
only.

| Method | Path | Operation | What it does |
| ------ | ---- | --------- | ------------ |
| `GET` | `/node-types` | `list_node_types` | Every node type. |
| `GET` | `/painter` | `get_painter` | What the painter's model can do; `null` when none serves it. |
| `GET` | `/loras` | `list_loras` | The library's LoRAs the painter's model takes, and whether its family takes any. |
| `GET` | `/starters` | `list_starters` | Workflows to start from. |
| `GET` | `/workflows` | `list_workflows` | Their workflows, the most recently saved first, with their latest run's `state`. |
| `POST` | `/workflows` | `create_workflow` | Saves a new workflow. `201`; `422 invalid_workflow` when its shape is wrong. |
| `GET` | `/workflows/{id}` | `get_workflow` | A workflow, its `revision` and its `last_run`. |
| `PUT` | `/workflows/{id}` | `update_workflow` | Saves it whole, with the `revision` it was made from, as the next. `409 workflow_changed` when one was saved since. |
| `POST` | `/workflows/{id}/duplicate` | `duplicate_workflow` | A copy, named "… (copy)". `201`. |
| `DELETE` | `/workflows/{id}` | `delete_workflow` | Deletes it and its runs, stopping one at work. `204`. |
| `POST` | `/workflows/{id}/runs` | `start_run` | `{"revision", "to"?: node}`. `202` with the run. `409 workflow_changed` when a newer revision is saved; `422 invalid_workflow` when an input it needs is missing; `422 too_large` past 16 model nodes; `422 not_runnable` when `to` is a node that runs only inside a VAE Decode's call; `429 too_many_waiting` with three waiting. |
| `GET` | `/runs/{id}` | `get_run` | A run and its `state`. |
| `GET` | `/runs/{id}/events` | `stream_run_events` | Server-sent events after `after` or `Last-Event-ID`, then live; ends with the run. |
| `POST` | `/runs/{id}/cancel` | `cancel_run` | Stops it, waiting or working. |
| `GET` | `/runs/{id}/nodes/{node}/outputs/{output}/text` | `get_output_text` | The whole text a node made in the run; `404 output_not_found` when it made none by that name. |
| `POST` | `/pictures` | `upload_picture` | `{"data"}`, a PNG, JPEG or WebP in base64 or a `data:` URL. `201` with its `id`, `width`, `height`. |
| `GET` | `/pictures/{id}` | `get_picture` | A picture of theirs, PNG. |
| `GET` | `/pictures/{id}/thumbnail` | `get_picture_thumbnail` | The same, at most 512 pixels, WebP. |
| `GET` | `/gallery` | `list_gallery` | Pictures they saved, the newest first. |
| `DELETE` | `/gallery/{id}` | `delete_gallery_picture` | Takes one out of the gallery. `204`. |

Workflows are also the module's items (`Workflows`), with rename and
delete; an item is `working` while its latest run waits or works and
`failed` when it failed.

## Workflows

```json
{"bloom_workflow": 1, "name": "Chat writes the prompt",
 "nodes": {
   "idea": {"type": "lab.text", "version": 1, "inputs": {"text": "a fox"},
            "ui": {"x": 0, "y": 40}},
   "draw": {"type": "model.generate_image", "version": 1,
            "inputs": {"prompt": {"from": "idea", "output": "text"},
                       "seed": 7},
            "ui": {"x": 340, "y": 0}}}}
```

Saving checks the shape: node types, input names, links and their types,
literals against their fields, loops, at most 200 nodes and a million
characters. A model's settings have no range here: the model manager
checks them and its refusal is the node's. Inputs may be missing while a
workflow is being built; a run needs every input of the nodes it runs.

## Runs

A run runs a snapshot of the saved workflow in order, one node at a time,
and asks the models at most 16 times. One run per person works; up to
three more wait. A Chat, Generate image or Resize node whose inputs (and
slot's model) are the same as in an earlier run of the person's, within a
day, is `cached`: its result is reused. Chat and Generate image without a
seed ask again each time. A model busy with other work is asked again,
the node `waiting`, for up to ten minutes (then `queue_full`). A node's
text is at most 100,000 characters (`text_too_long`). A node that fails
says why in its `error`, the nodes it feeds are `skipped`, and the rest go
on; the run then ends `failed`. A run that breaks outside any node ends
`failed` with `run_failed`. A run the module's stop cut short ends
`interrupted`.

Events: `run` with `state` and `error`, and `node` with `node`, `state`,
`outputs` (`text`, `number`, or `image` with `id`, `width`, `height`) and
`error`. The stream carries at most the first 10,000 characters of a
text (`runlog.SHOWN_TEXT`), with its whole `length` in characters when
cut; the nodes it feeds, the cache and the log have it whole, and
`get_output_text` serves it, for the page's Show all and Copy.
Progress (`progress`, a chat's `text` so far, and the `preview` of a
picture as it samples, on its Generate image or KSampler) comes with
`live: true` and no id, and is not kept. Each node shows under itself
what it made, pictures and masks, texts and numbers one a line (a Display
Any what it is given, an Image Comparer its two pictures), unless its
`ui.pictures_hidden` folds them; a value its own field shows is not shown
again.

## Pictures

Uploads are refused over 40 megapixels before they are decoded, turned
upright and kept as PNG at most 2048 pixels on a side, once however often
they are given. A picture is forgotten a day after nothing of its person's
names it: a workflow, a cached result, a workflow's latest run, the
gallery. Results are kept a day, the latest run of each workflow as long
as the workflow.
