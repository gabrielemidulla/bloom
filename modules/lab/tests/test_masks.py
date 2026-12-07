"""Tests of masks and the Lab's picture steps, run, and of two passes."""

import base64
import io
import json
from typing import Any

from bloom_sdk import testing
from PIL import Image
import pytest

import nodes
from tests import test_classic
from tests import test_runs
import workflow

_GRAPH = "/inference/v1/images/graph"
_link = test_runs._link
_WHITE = 255


def _upload(client: Any, picture: Image.Image) -> str:
    out = io.BytesIO()
    picture.save(out, format="PNG")
    data = "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()
    return client.post("/pictures", json={"data": data}).json()["id"]


def _fetched(client: Any, output: dict[str, Any]) -> Image.Image:
    found = client.get(f"/pictures/{output['id']}")
    return Image.open(io.BytesIO(found.content))


def test_mask_steps_run_in_the_lab(core: testing.FakeCore) -> None:
    document = {
        "name": "Masks",
        "nodes": {
            "solid": {
                "type": "lab.solid_mask",
                "inputs": {"value": 0, "width": 9, "height": 9},
            },
            "dot": {
                "type": "lab.solid_mask",
                "inputs": {"value": 1, "width": 1, "height": 1},
            },
            "placed": {
                "type": "lab.composite_masks",
                "inputs": {
                    "destination": _link("solid", "mask"),
                    "source": _link("dot", "mask"),
                    "x": 4,
                    "y": 4,
                    "operation": "add",
                },
            },
            "grown": {
                "type": "lab.grow_mask",
                "inputs": {"mask": _link("placed", "mask"), "expand": 2},
            },
            "shown": {
                "type": "lab.mask_to_image",
                "inputs": {"mask": _link("grown", "mask")},
            },
            "back": {
                "type": "lab.image_to_mask",
                "inputs": {"image": _link("shown", "image")},
            },
            "inverted": {
                "type": "lab.invert_mask",
                "inputs": {"mask": _link("back", "mask")},
            },
        },
    }
    with core.client() as client:
        run, entries = test_runs._run(client, test_runs._save(client, document))
        done = test_runs._done(entries)
        grown = _fetched(client, done["grown"]["mask"])
        inverted = _fetched(client, done["inverted"]["mask"])

    assert run["state"] == "done"
    assert done["grown"]["mask"]["type"] == "image"
    # Tapered by default: a diamond two pixels out.
    assert grown.mode == "L"
    assert [grown.getpixel((x, 4)) for x in range(9)] == [0, 0] + [255] * 5 + [
        0,
        0,
    ]
    assert grown.getpixel((2, 2)) == 0
    assert inverted.getpixel((0, 0)) == _WHITE
    assert inverted.getpixel((4, 4)) == 0


def test_picture_steps_run_in_the_lab(core: testing.FakeCore) -> None:
    with core.client() as client:
        photo = _upload(client, Image.new("RGB", (40, 20), (200, 100, 0)))
        document = {
            "name": "Pictures",
            "nodes": {
                "photo": {"type": "lab.picture", "inputs": {"picture": photo}},
                "crop": {
                    "type": "lab.crop",
                    "inputs": {
                        "image": _link("photo", "image"),
                        "width": 10,
                        "height": 10,
                        "x": 35,
                        "y": 0,
                    },
                },
                "scaled": {
                    "type": "lab.scale_by",
                    "inputs": {"image": _link("photo", "image"), "scale_by": 2},
                },
                "inverted": {
                    "type": "lab.invert",
                    "inputs": {"image": _link("photo", "image")},
                },
                "blend": {
                    "type": "lab.blend",
                    "inputs": {
                        "image1": _link("photo", "image"),
                        "image2": _link("inverted", "image"),
                        "blend_factor": 1,
                        "blend_mode": "normal",
                    },
                },
                "pad": {
                    "type": "lab.pad_for_outpaint",
                    "inputs": {"image": _link("photo", "image"), "left": 8},
                },
            },
        }
        run, entries = test_runs._run(client, test_runs._save(client, document))
        done = test_runs._done(entries)
        blended = _fetched(client, done["blend"]["image"])
        mask = _fetched(client, done["pad"]["mask"])

    assert run["state"] == "done"
    sizes = [
        (done[name][output]["width"], done[name][output]["height"])
        for name, output in (
            ("crop", "image"),
            ("scaled", "image"),
            ("pad", "image"),
            ("pad", "mask"),
        )
    ]
    # The crop runs off the picture's right.
    assert sizes == [(5, 10), (80, 40), (48, 20), (48, 20)]
    assert blended.convert("RGB").getpixel((0, 0)) == (55, 155, 255)
    # White over the margin; the feathering of 40 is too wide for the
    # picture, so none inside it.
    assert mask.getpixel((0, 10)) == _WHITE
    assert mask.getpixel((8, 10)) == 0


def test_a_step_too_large_fails_before_it_is_made(
    core: testing.FakeCore,
) -> None:
    document = {
        "name": "Large",
        "nodes": {
            "solid": {
                "type": "lab.solid_mask",
                "inputs": {"width": 16384, "height": 16384},
            }
        },
    }
    with core.client() as client:
        run, entries = test_runs._run(client, test_runs._save(client, document))

    assert run["state"] == "failed"
    [failed] = [
        e["event"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "failed"
    ]
    assert failed["error"]["code"] == "picture_too_large"
    assert "16,384 × 16,384" in failed["error"]["detail"]


@pytest.mark.parametrize(
    ("document", "code", "says"),
    [
        (
            {
                "solid": {
                    "type": "lab.solid_mask",
                    "inputs": {"width": 4000, "height": 4000},
                },
                "grown": {
                    "type": "lab.grow_mask",
                    "inputs": {"mask": _link("solid", "mask"), "expand": 3000},
                },
            },
            "picture_too_large",
            "Growing this 4,000 × 4,000 mask by 3,000 pixels with tapered "
            "corners takes more memory than the Lab gives a step. Grow it by "
            "less, or set Tapered to false.",
        ),
        (
            {
                "solid": {
                    "type": "lab.solid_mask",
                    "inputs": {"width": 8, "height": 300},
                },
                "image": {
                    "type": "lab.mask_to_image",
                    "inputs": {"mask": _link("solid", "mask")},
                },
                "scaled": {
                    "type": "lab.scale_by",
                    "inputs": {
                        "image": _link("image", "image"),
                        "scale_by": 0.01,
                    },
                },
            },
            "picture_too_small",
            "This would make a picture 0 pixels wide. Scale it by more.",
        ),
    ],
)
def test_a_step_that_cannot_be_made_fails_before_it_is(
    core: testing.FakeCore, document: dict[str, Any], code: str, says: str
) -> None:
    with core.client() as client:
        run, entries = test_runs._run(
            client,
            test_runs._save(client, {"name": "Steps", "nodes": document}),
        )

    assert run["state"] == "failed"
    [failed] = [
        e["event"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "failed"
    ]
    assert (failed["error"]["code"], failed["error"]["detail"]) == (code, says)


def test_a_picture_drawn_smaller_says_so_on_its_vae_decode(
    core: testing.FakeCore,
) -> None:
    said = "Drawn at 336 × 336, then 512 × 512: the second pass is kept."

    def painter(request: Any) -> Any:
        return testing.image_reply(
            test_classic._png("#123456"),
            notes=[{"code": "scaled", "message": said}],
        )

    core.on("POST", _GRAPH, painter)
    with core.client() as client:
        run, entries = test_runs._run(
            client, test_runs._save(client, _hires(5, None))
        )

    assert run["state"] == "done"
    done = {
        e["event"]["node"]: e["event"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "done"
    }
    assert done["decode"]["notes"] == [said]
    assert done["finish"].get("notes") is None


def test_a_mask_feeds_only_a_mask() -> None:
    document = workflow.WorkflowIn(
        name="Wrong",
        nodes={
            "solid": workflow.Node(type="lab.solid_mask"),
            "shown": workflow.Node(
                type="lab.invert",
                inputs={"image": workflow.Link(from_="solid", output="mask")},
            ),
        },
    )

    [problem] = workflow.validate(document, complete=False)

    assert problem.code == "type_mismatch"
    assert problem.detail == (
        "Picture takes a picture, and “solid” gives a mask. Connect another "
        "output."
    )


def test_a_missing_handle_is_named_as_written() -> None:
    document = workflow.WorkflowIn(
        name="Unlinked",
        nodes={"prompt": workflow.Node(type="sd.encode_prompt")},
    )

    [problem] = workflow.validate(document, complete=True)

    assert problem.detail == "“CLIP Text Encode” needs its CLIP connected."


def _hires(first: int | None, second: int | None) -> dict[str, Any]:
    body = test_classic._chain(seed=first)
    graph = body["nodes"]
    graph["upscale"] = {
        "type": "sd.latent_upscale_by",
        "inputs": {"samples": _link("sampler", "latent")},
    }
    finish: dict[str, Any] = {
        **graph["sampler"]["inputs"],
        "latent_image": _link("upscale", "latent"),
        "denoise": 0.5,
    }
    finish.pop("seed", None)
    if second is not None:
        finish["seed"] = second
    graph["finish"] = {"type": "sd.sampler", "inputs": finish}
    graph["decode"]["inputs"]["samples"] = _link("finish", "latent")
    return body


@pytest.mark.parametrize(
    ("first", "second", "sent"),
    [(None, None, 11), (5, None, 5), (None, 6, 6), (5, 5, 5)],
)
def test_two_passes_are_drawn_with_one_seed(
    core: testing.FakeCore,
    monkeypatch: pytest.MonkeyPatch,
    first: int | None,
    second: int | None,
    sent: int,
) -> None:
    monkeypatch.setattr(nodes, "draw_seed", lambda: 11)
    core.on("POST", _GRAPH, test_classic._painter)
    with core.client() as client:
        _, entries = test_runs._run(
            client, test_runs._save(client, _hires(first, second))
        )

    [asked] = test_runs._calls(core, _GRAPH)
    seeds = [
        asked["nodes"][each]["inputs"]["seed"] for each in ("sampler", "finish")
    ]
    assert seeds == [sent, sent]
    # Each KSampler the Lab drew for says so, for Keep.
    done = test_runs._done(entries)
    shown = [(done[each] or {}).get("seed") for each in ("sampler", "finish")]
    drew = {"type": "number", "value": 11}
    assert shown == [drew if first is None and second is None else None] * 2
    assert asked["nodes"]["upscale"] == {
        "type": "sd.latent_upscale_by",
        "inputs": {
            "samples": _link("sampler", "latent"),
            "upscale_method": "nearest-exact",
            "scale_by": 1.5,
        },
    }


def test_two_seeds_set_apart_are_sent_as_set(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GRAPH, test_classic._painter)
    with core.client() as client:
        test_runs._run(client, test_runs._save(client, _hires(5, 6)))

    # The model manager refuses them, naming the second KSampler.
    [asked] = test_runs._calls(core, _GRAPH)
    assert [
        asked["nodes"][each]["inputs"]["seed"] for each in ("sampler", "finish")
    ] == [5, 6]


def test_a_mask_is_sent_with_the_segment(core: testing.FakeCore) -> None:
    core.on("POST", _GRAPH, test_classic._painter)
    with core.client() as client:
        photo = _upload(client, Image.new("RGB", (64, 48), "teal"))
        body = test_classic._chain()
        graph = body["nodes"]
        graph["photo"] = {"type": "lab.picture", "inputs": {"picture": photo}}
        graph["solid"] = {
            "type": "lab.solid_mask",
            "inputs": {"value": 1, "width": 64, "height": 48},
        }
        graph["encode"] = {
            "type": "sd.vae_encode_inpaint",
            "inputs": {
                "pixels": _link("photo", "image"),
                "vae": _link("checkpoint", "vae"),
                "mask": _link("solid", "mask"),
            },
        }
        graph["sampler"]["inputs"]["latent_image"] = _link("encode", "latent")
        run, _ = test_runs._run(client, test_runs._save(client, body))

    assert run["state"] == "done"
    [asked] = test_runs._calls(core, _GRAPH)
    encode = asked["nodes"]["encode"]["inputs"]
    # ComfyUI's default, sent as set.
    assert (
        encode["grow_mask_by"]
        == workflow.TYPES["sd.vae_encode_inpaint"].inputs[3].field.default
    )
    mask = Image.open(io.BytesIO(base64.b64decode(encode["mask"])))
    assert mask.size == (64, 48)
    assert set(mask.convert("L").get_flattened_data()) == {255}
    assert json.dumps(asked).count('"sd.vae_encode_inpaint"') == 1
