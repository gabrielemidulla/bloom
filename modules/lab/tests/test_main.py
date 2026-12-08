"""Tests of the Lab's API: workflows, pictures, the gallery and items."""

import base64
import http
import io
import json
import os
import pathlib

import bloom_sdk
from bloom_sdk import testing
import httpx
from PIL import Image

import nodes
import workflow

_OTHER = testing.headers(
    bloom_sdk.UserInfo("u-2", "Grace Hopper", "grace@example.com", "member")
)
_DRAW = {
    "bloom_workflow": 1,
    "name": "Draw a fox",
    "nodes": {
        "idea": {"type": "lab.text", "inputs": {"text": "a fox"}},
        "draw": {
            "type": "model.generate_image",
            "version": 1,
            "inputs": {"prompt": {"from": "idea", "output": "text"}},
            "ui": {"x": 300, "y": 20},
        },
    },
}


def _data_url(width: int = 64, height: int = 48, kind: str = "PNG") -> str:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "teal").save(out, format=kind)
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


def test_every_node_that_runs_on_its_own_has_its_run() -> None:
    assert set(nodes.RUNS) == {
        spec.type
        for spec in workflow.NODE_TYPES
        if not spec.folded and not spec.passes_on
    }


# The UI's tests convert nodes against this copy of `/node-types`, so a
# renamed input fails them. BLOOM_UPDATE_NODE_TYPES=1 writes it anew.
_NODE_TYPES = (
    pathlib.Path(__file__).parents[1] / "ui/src/testdata/node-types.json"
)


def test_the_ui_tests_hold_the_node_types_served(
    core: testing.FakeCore,
) -> None:
    with core.client() as client:
        served = client.get("/node-types").json()

    if os.environ.get("BLOOM_UPDATE_NODE_TYPES"):
        _NODE_TYPES.write_text(json.dumps(served, indent=2) + "\n")
    held = json.loads(_NODE_TYPES.read_text())
    assert held == served, (
        "The UI's copy of /node-types is stale: run "
        "BLOOM_UPDATE_NODE_TYPES=1 uv run pytest -k node_types_served."
    )


def test_node_types_list_every_node(core: testing.FakeCore) -> None:
    with core.client() as client:
        found = client.get("/node-types").json()

    types = {each["type"]: each for each in found}
    assert set(types) == {
        "lab.text",
        "lab.template",
        "lab.number",
        "lab.seed",
        "lab.picture",
        "lab.resize",
        "lab.save_image",
        "lab.preview_image",
        "lab.crop",
        "lab.scale_by",
        "lab.invert",
        "lab.blend",
        "lab.pad_for_outpaint",
        "lab.solid_mask",
        "lab.invert_mask",
        "lab.grow_mask",
        "lab.feather_mask",
        "lab.composite_masks",
        "lab.threshold_mask",
        "lab.image_to_mask",
        "lab.mask_to_image",
        "model.chat",
        "model.generate_image",
        "sd.load_checkpoint",
        "sd.load_lora",
        "sd.load_lora_model_only",
        "sd.encode_prompt",
        "sd.empty_latent",
        "sd.sampler",
        "sd.vae_encode",
        "sd.vae_encode_inpaint",
        "sd.set_latent_noise_mask",
        "sd.latent_upscale",
        "sd.latent_upscale_by",
        "sd.clip_set_last_layer",
        "sd.model_sampling_sd3",
        "sd.model_sampling_auraflow",
        "sd.model_sampling_flux",
        "sd.flux_guidance",
        "sd.vae_decode",
        "comfy.load_image",
        "comfy.save_image",
        "comfy.preview_image",
        "comfy.image_scale",
        "comfy.image_scale_by",
        "comfy.image_crop",
        "comfy.image_invert",
        "comfy.image_blend",
        "comfy.image_pad_for_outpaint",
        "comfy.solid_mask",
        "comfy.invert_mask",
        "comfy.grow_mask",
        "comfy.feather_mask",
        "comfy.mask_composite",
        "comfy.threshold_mask",
        "comfy.image_to_mask",
        "comfy.mask_to_image",
        "comfy.primitive_string",
        "comfy.primitive_string_multiline",
        "comfy.primitive_int",
        "comfy.primitive_float",
        "comfy.reroute",
        "comfy.essentials.simple_math",
        "comfy.essentials.get_image_size",
        "comfy.essentials.image_resize",
        "comfy.essentials.image_crop",
        "comfy.essentials.image_flip",
        "comfy.essentials.image_composite",
        "comfy.essentials.image_color_match",
        "comfy.essentials.image_cas",
        "comfy.essentials.mask_blur",
        "comfy.essentials.mask_fix",
        "comfy.essentials.mask_bounding_box",
        "comfy.essentials.mask_from_color",
        "comfy.custom_scripts.math_expression",
        "comfy.custom_scripts.constrain_image",
        "comfy.custom_scripts.string_function",
        "comfy.custom_scripts.show_text",
        "comfy.was.image_blank",
        "comfy.was.image_levels_adjustment",
        "comfy.was.image_filter_adjustments",
        "comfy.was.text_concatenate",
        "comfy.was.text_find_and_replace",
        "comfy.was.text_random_line",
        "comfy.kjnodes.grow_mask_with_blur",
        "comfy.kjnodes.color_match_v2",
        "comfy.kjnodes.image_concatenate",
        "comfy.rgthree.display_any",
        "comfy.rgthree.image_comparer",
    }
    # A pack's node says its pack, and is found by the pack's class name.
    resize = types["comfy.essentials.image_resize"]
    assert (resize["pack"], resize["category"]) == (
        "ComfyUI_essentials",
        "Essentials",
    )
    assert resize["aliases"] == ["ImageResize+"]
    assert resize["advanced"] is True
    assert types["lab.resize"]["pack"] is None
    assert "KSampler" in types["sd.sampler"]["aliases"]
    draw = types["model.generate_image"]
    assert draw["slot"] == "painter"
    steps = next(i for i in draw["inputs"] if i["name"] == "steps")
    assert steps["feature"] == "steps"
    assert steps["field"]["integer"] is True
    assert types["lab.template"]["template_fields"] is True
    assert types["sd.load_lora"]["aliases"] == ["LoraLoader"]
    assert types["sd.load_lora_model_only"]["aliases"] == [
        "LoraLoaderModelOnly"
    ]
    lora = types["sd.load_lora"]
    assert [i["name"] for i in lora["inputs"]] == [
        "model",
        "clip",
        "lora_name",
        "strength_model",
        "strength_clip",
    ]
    assert lora["inputs"][2]["field"]["kind"] == "lora"
    assert lora["folded"] is True
    # The menu lists the classic nodes apart.
    assert lora["advanced"] is True
    assert draw["advanced"] is False

    # Each simple picture node has its twin among ComfyUI's, under its name
    # and section; ComfyUI's names find the twin alone.
    picture, load = types["lab.picture"], types["comfy.load_image"]
    assert (picture["title"], picture["category"]) == ("Picture", "Pictures")
    assert (load["title"], load["category"]) == ("Load Image", "Image")
    assert (picture["advanced"], load["advanced"]) == (False, True)
    assert picture["aliases"] == []
    assert load["aliases"] == ["LoadImage"]
    assert [i["name"] for i in load["inputs"]] == ["image"]
    mask = types["comfy.grow_mask"]
    assert (mask["title"], mask["category"]) == ("Grow Mask", "Mask")
    assert types["lab.grow_mask"]["title"] == "Grow or shrink mask"
    number = types["comfy.primitive_int"]
    assert (number["title"], number["category"]) == ("Int", "Utilities")
    assert [o["name"] for o in number["outputs"]] == ["int"]


def test_loras_are_the_painters(core: testing.FakeCore) -> None:
    sdxl = {
        "family": "sdxl",
        "family_name": "SDXL",
        "supported": True,
        "why_not": None,
        "loras": [
            {
                "id": "paper-cut",
                "name": "Paper Cut",
                "trained_words": ["papercut"],
                "covers": ["model"],
            }
        ],
    }
    core.on(
        "GET",
        "/module/models/painter/loras",
        lambda _: httpx.Response(http.HTTPStatus.OK, json=sdxl),
    )
    with core.client() as client:
        found = client.get("/loras").json()

    assert found == sdxl


def test_the_painter_says_what_its_model_takes(core: testing.FakeCore) -> None:
    core.images["painter"] = {
        "model": "flux.2-klein-4b",
        "model_name": "FLUX.2 klein 4B",
        "variant": "flux.2-klein-4b-q4_0",
        "size": 1024,
        "steps": 4,
        "max_steps": 12,
        "init_image": True,
        "ref_images": 4,
    }
    with core.client() as client:
        painter = client.get("/painter").json()
        core.images.clear()
        none = client.get("/painter").json()

    assert painter["model_name"] == "FLUX.2 klein 4B"
    assert (painter["max_steps"], painter["ref_images"]) == (12, 4)
    assert none is None


def test_starters_are_offered(core: testing.FakeCore) -> None:
    with core.client() as client:
        offered = client.get("/starters").json()

    assert [s["id"] for s in offered] == [
        "prompt_writer",
        "variation",
        "classic_nodes",
        "hires_fix",
        "inpaint",
    ]
    assert offered[0]["workflow"]["nodes"]["draw"]["inputs"]["prompt"] == {
        "from": "writer",
        "output": "text",
    }


def test_a_workflow_is_saved_and_read_back(core: testing.FakeCore) -> None:
    with core.client() as client:
        made = client.post("/workflows", json=_DRAW)
        found = client.get(f"/workflows/{made.json()['id']}").json()
        listed = client.get("/workflows").json()

    assert made.status_code == http.HTTPStatus.CREATED
    assert found["name"] == "Draw a fox"
    assert found["nodes"] == {
        "idea": {
            "type": "lab.text",
            "version": 1,
            "inputs": {"text": "a fox"},
            "ui": {"x": 0, "y": 0},
        },
        "draw": _DRAW["nodes"]["draw"],
    }
    assert found["last_run"] is None
    assert [(w["id"], w["name"], w["state"]) for w in listed] == [
        (found["id"], "Draw a fox", None)
    ]


def test_a_workflow_with_problems_is_refused(core: testing.FakeCore) -> None:
    broken = {
        **_DRAW,
        "nodes": {
            **_DRAW["nodes"],
            "odd": {"type": "lab.nothing"},
            "loop": {"type": "model.chat", "inputs": {"prompt": 7}},
        },
    }
    with core.client() as client:
        refused = client.post("/workflows", json=broken)
        listed = client.get("/workflows").json()

    assert refused.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT
    assert refused.headers["content-type"] == "application/problem+json"
    problem = refused.json()
    assert problem["code"] == "invalid_workflow"
    assert problem["detail"] == (
        "The workflow cannot be saved (2 problems). This Lab has no node "
        "“lab.nothing”. Remove it, or update Bloom."
    )
    assert [(e["node"], e["input"], e["code"]) for e in problem["errors"]] == [
        ("odd", None, "unknown_node_type"),
        ("loop", "prompt", "invalid_value"),
    ]
    assert listed == []


def test_a_workflow_being_built_may_miss_inputs(core: testing.FakeCore) -> None:
    unfinished = {
        "name": "Half done",
        "nodes": {"draw": {"type": "model.chat"}},
    }
    with core.client() as client:
        made = client.post("/workflows", json=unfinished)

    assert made.status_code == http.HTTPStatus.CREATED


def test_saving_replaces_the_workflow(core: testing.FakeCore) -> None:
    with core.client() as client:
        made = client.post("/workflows", json=_DRAW).json()
        changed = {**_DRAW, "name": "Draw a cat", "nodes": {}, "revision": 1}
        saved = client.put(f"/workflows/{made['id']}", json=changed)
        found = client.get(f"/workflows/{made['id']}").json()
        refused = client.put(
            f"/workflows/{made['id']}",
            json={**_DRAW, "nodes": {"x": {"type": "lab.x"}}, "revision": 2},
        )

    assert saved.status_code == http.HTTPStatus.OK
    assert made["revision"] == 1
    assert (found["name"], found["nodes"], found["revision"]) == (
        "Draw a cat",
        {},
        2,
    )
    assert found["updated_at"] >= made["updated_at"]
    assert refused.json()["code"] == "invalid_workflow"


def test_a_save_from_an_older_revision_is_refused(
    core: testing.FakeCore,
) -> None:
    with core.client() as client:
        made = client.post("/workflows", json=_DRAW).json()
        path = f"/workflows/{made['id']}"
        # Another tab saves first.
        client.put(path, json={**_DRAW, "name": "Theirs", "revision": 1})
        mine = client.put(path, json={**_DRAW, "name": "Mine", "revision": 1})
        run = client.post(f"{path}/runs", json={"revision": 1})
        kept = client.get(path).json()

    for refused in (mine, run):
        assert refused.status_code == http.HTTPStatus.CONFLICT
        assert refused.json()["code"] == "workflow_changed"
    assert mine.json()["detail"].startswith("This workflow was changed")
    assert (kept["name"], kept["revision"]) == ("Theirs", 2)


def test_a_workflow_is_duplicated(core: testing.FakeCore) -> None:
    with core.client() as client:
        made = client.post("/workflows", json=_DRAW).json()
        copy = client.post(f"/workflows/{made['id']}/duplicate")

    assert copy.status_code == http.HTTPStatus.CREATED
    assert copy.json()["id"] != made["id"]
    assert copy.json()["name"] == "Draw a fox (copy)"
    assert copy.json()["nodes"] == made["nodes"]


def test_a_workflow_is_deleted(core: testing.FakeCore) -> None:
    with core.client() as client:
        made = client.post("/workflows", json=_DRAW).json()
        deleted = client.delete(f"/workflows/{made['id']}")
        gone = client.get(f"/workflows/{made['id']}")

    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert gone.status_code == http.HTTPStatus.NOT_FOUND
    assert gone.json()["code"] == "workflow_not_found"


def test_workflows_are_private_to_their_user(core: testing.FakeCore) -> None:
    with core.client() as client:
        made = client.post("/workflows", json=_DRAW).json()
        path = f"/workflows/{made['id']}"
        theirs = client.get("/workflows", headers=_OTHER).json()
        answers = [
            client.get(path, headers=_OTHER),
            client.put(path, json={**_DRAW, "revision": 1}, headers=_OTHER),
            client.post(f"{path}/duplicate", headers=_OTHER),
            client.post(f"{path}/runs", json={"revision": 1}, headers=_OTHER),
            client.delete(path, headers=_OTHER),
        ]
        still = client.get(path)

    assert theirs == []
    assert {a.status_code for a in answers} == {http.HTTPStatus.NOT_FOUND}
    assert still.status_code == http.HTTPStatus.OK


def test_a_picture_is_uploaded_and_read(core: testing.FakeCore) -> None:
    with core.client() as client:
        kept = client.post("/pictures", json={"data": _data_url()})
        again = client.post("/pictures", json={"data": _data_url()}).json()
        png = client.get(f"/pictures/{again['id']}")
        thumbnail = client.get(f"/pictures/{again['id']}/thumbnail")
        theirs = client.get(f"/pictures/{again['id']}", headers=_OTHER)

    assert kept.status_code == http.HTTPStatus.CREATED
    assert kept.json() == again
    assert (again["width"], again["height"]) == (64, 48)
    assert png.headers["content-type"] == "image/png"
    assert thumbnail.headers["content-type"] == "image/webp"
    assert theirs.status_code == http.HTTPStatus.NOT_FOUND
    assert theirs.json()["code"] == "picture_not_found"


def test_a_large_upload_is_kept_smaller(core: testing.FakeCore) -> None:
    with core.client() as client:
        kept = client.post(
            "/pictures", json={"data": _data_url(4000, 1000, "JPEG")}
        ).json()

    assert (kept["width"], kept["height"]) == (2048, 512)


def test_what_is_no_picture_is_refused(core: testing.FakeCore) -> None:
    gif = io.BytesIO()
    Image.new("RGB", (8, 8)).save(gif, format="GIF")
    with core.client() as client:
        answers = [
            client.post("/pictures", json={"data": data})
            for data in (
                "not base64!",
                base64.b64encode(b"hello").decode(),
                base64.b64encode(gif.getvalue()).decode(),
            )
        ]

    assert {a.status_code for a in answers} == {http.HTTPStatus.BAD_REQUEST}
    assert {a.json()["code"] for a in answers} == {"invalid_image"}


def test_a_picture_over_the_pixel_cap_is_refused_before_decoding(
    core: testing.FakeCore,
) -> None:
    # A PNG's header says its size: one that claims 50 MP is refused
    # without its pixels being read.
    out = io.BytesIO()
    Image.new("1", (10_000, 5_000)).save(out, format="PNG")
    data = base64.b64encode(out.getvalue()).decode()
    with core.client() as client:
        refused = client.post("/pictures", json={"data": data})

    assert refused.status_code == http.HTTPStatus.BAD_REQUEST
    assert "larger than 40 megapixels" in refused.json()["detail"]


def test_workflows_are_items(core: testing.FakeCore) -> None:
    with core.client() as client:
        made = client.post("/workflows", json=_DRAW).json()
        client.post("/workflows", json={**_DRAW, "name": "Sketch a cat"})
        found = client.get("/_bloom/items", params={"q": "fox"}).json()
        renamed = client.patch(
            f"/_bloom/items/{made['id']}", json={"title": "Draw a wolf"}
        )
        named = client.get(f"/workflows/{made['id']}").json()
        deleted = client.delete(f"/_bloom/items/{made['id']}")
        left = client.get("/_bloom/items").json()

    assert [(i["title"], i["path"]) for i in found["items"]] == [
        ("Draw a fox", f"/w/{made['id']}")
    ]
    assert renamed.status_code == http.HTTPStatus.NO_CONTENT
    # A page open on it may no longer save over the new name.
    assert (named["name"], named["revision"]) == ("Draw a wolf", 2)
    assert deleted.status_code == http.HTTPStatus.NO_CONTENT
    assert [i["title"] for i in left["items"]] == ["Sketch a cat"]


def test_deleting_what_is_not_in_the_gallery_says_so(
    core: testing.FakeCore,
) -> None:
    with core.client() as client:
        missing = client.delete("/gallery/nothing")

    assert missing.status_code == http.HTTPStatus.NOT_FOUND
    assert missing.json()["code"] == "picture_not_found"
