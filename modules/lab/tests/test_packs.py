"""Tests of the node packs' nodes, as a run runs them."""

import http
import pathlib
import random
from typing import Any

import bloom_sdk
from bloom_sdk import testing
from PIL import Image
import pytest

import packs
import runlog
from tests import test_masks
from tests import test_runs
import workflow

_link = test_runs._link
_MAX = workflow.MAX_RESOLUTION
_SEED = workflow.MAX_SEED
_WHITE = test_masks._WHITE
_SEVEN = 7
_DOCS = (
    pathlib.Path(__file__).parents[3]
    / "apps/docs/content/docs/reference/lab-workflows.mdx"
)
_YES_NO = ["true", "false"]
# Each pack node's fields as its pack declares them: a number's default,
# least and most; a choice's default and choices. Read from each pack's
# source; what the Lab leaves out is not here.
_FIELDS: dict[str, dict[str, tuple]] = {
    "comfy.essentials.simple_math": {"value": (None,)},
    "comfy.essentials.get_image_size": {},
    "comfy.essentials.image_resize": {
        "width": (512, 0, _MAX),
        "height": (512, 0, _MAX),
        "interpolation": (
            "nearest",
            [
                "nearest",
                "bilinear",
                "bicubic",
                "area",
                "nearest-exact",
                "lanczos",
            ],
        ),
        "method": (
            "stretch",
            ["stretch", "keep proportion", "fill / crop", "pad"],
        ),
        "condition": (
            "always",
            [
                "always",
                "downscale if bigger",
                "upscale if smaller",
                "if bigger area",
                "if smaller area",
            ],
        ),
        "multiple_of": (0, 0, 512),
    },
    "comfy.essentials.image_crop": {
        "width": (256, 0, _MAX),
        "height": (256, 0, _MAX),
        "position": (
            "top-left",
            [
                "top-left",
                "top-center",
                "top-right",
                "right-center",
                "bottom-right",
                "bottom-center",
                "bottom-left",
                "left-center",
                "center",
            ],
        ),
        "x_offset": (0, -99999, None),
        "y_offset": (0, -99999, None),
    },
    "comfy.essentials.image_flip": {"axis": ("x", ["x", "y", "xy"])},
    "comfy.essentials.image_composite": {
        "x": (0, -_MAX, _MAX),
        "y": (0, -_MAX, _MAX),
        "offset_x": (0, -_MAX, _MAX),
        "offset_y": (0, -_MAX, _MAX),
    },
    "comfy.essentials.image_color_match": {
        "color_space": ("LAB", ["LAB", "YCbCr", "RGB", "YUV", "XYZ"]),
        "factor": (1, 0, 1),
    },
    "comfy.essentials.image_cas": {"amount": (0.8, 0, 1)},
    "comfy.essentials.mask_blur": {"amount": (6, 0, 256)},
    "comfy.essentials.mask_fix": {
        "erode_dilate": (0, -256, 256),
        "fill_holes": (0, 0, 128),
        "remove_isolated_pixels": (0, 0, 32),
        "smooth": (0, 0, 256),
        "blur": (0, 0, 256),
    },
    "comfy.essentials.mask_bounding_box": {
        "padding": (0, 0, 4096),
        "blur": (0, 0, 256),
    },
    "comfy.essentials.mask_from_color": {
        "red": (255, 0, 255),
        "green": (255, 0, 255),
        "blue": (255, 0, 255),
        "threshold": (0, 0, 127),
    },
    "comfy.custom_scripts.math_expression": {"expression": (None,)},
    "comfy.custom_scripts.constrain_image": {
        "max_width": (1024, 0, None),
        "max_height": (1024, 0, None),
        "min_width": (0, 0, None),
        "min_height": (0, 0, None),
        "crop_if_required": ("no", ["yes", "no"]),
    },
    "comfy.custom_scripts.string_function": {
        "action": ("append", ["append", "replace"]),
        "tidy_tags": ("yes", ["yes", "no"]),
        "text_a": ("",),
        "text_b": ("",),
        "text_c": ("",),
    },
    "comfy.custom_scripts.show_text": {},
    "comfy.was.image_blank": {
        "width": (512, 8, 4096),
        "height": (512, 8, 4096),
        "red": (255, 0, 255),
        "green": (255, 0, 255),
        "blue": (255, 0, 255),
    },
    "comfy.was.image_levels_adjustment": {
        "black_level": (0, 0, 255),
        "mid_level": (127.5, 0, 255),
        "white_level": (255, 0, 255),
    },
    "comfy.was.image_filter_adjustments": {
        "brightness": (0, -1, 1),
        "contrast": (1, -1, 2),
        "saturation": (1, 0, 5),
        "sharpness": (1, -5, 5),
        "blur": (0, 0, 16),
        "gaussian_blur": (0, 0, 1024),
        "edge_enhance": (0, 0, 1),
        "detail_enhance": ("false", _YES_NO),
    },
    "comfy.was.text_concatenate": {
        "delimiter": (", ",),
        "clean_whitespace": ("true", _YES_NO),
    },
    "comfy.was.text_find_and_replace": {"find": ("",), "replace": ("",)},
    "comfy.was.text_random_line": {"seed": (0, 0, _SEED)},
    "comfy.kjnodes.grow_mask_with_blur": {
        "expand": (0, -_MAX, _MAX),
        "tapered_corners": ("true", _YES_NO),
        "flip_input": ("false", _YES_NO),
        "blur_radius": (0, 0, 100),
        "fill_holes": ("false", _YES_NO),
    },
    "comfy.kjnodes.color_match_v2": {
        "method": ("mkl", ["mkl", "hm", "hm-mkl-hm", "reinhard_lab_gpu"]),
        "strength": (1, 0, 10),
    },
    "comfy.kjnodes.image_concatenate": {
        "direction": ("right", ["right", "down", "left", "up"]),
        "match_image_size": ("true", _YES_NO),
    },
    "comfy.rgthree.display_any": {},
    "comfy.rgthree.image_comparer": {},
}


def _fields(spec: workflow.NodeType) -> dict[str, tuple]:
    found = {}
    for each in spec.inputs:
        field = each.field
        if field is None:
            continue
        if field.kind == "number":
            found[each.name] = (field.default, field.minimum, field.maximum)
        elif field.kind == "choice":
            found[each.name] = (
                field.default,
                [choice.value for choice in field.choices],
            )
        else:
            found[each.name] = (field.default,)
    return found


def test_each_pack_node_has_its_packs_fields() -> None:
    assert [spec.type for spec in packs.NODE_TYPES] == list(_FIELDS)
    for spec in packs.NODE_TYPES:
        assert _fields(spec) == _FIELDS[spec.type], spec.type


def test_each_pack_node_is_advanced_in_its_packs_section() -> None:
    sections = {
        "essentials": ("Essentials", "ComfyUI_essentials"),
        "custom_scripts": ("Custom Scripts", "ComfyUI-Custom-Scripts"),
        "was": ("WAS Suite", "WAS Node Suite"),
        "kjnodes": ("KJNodes", "ComfyUI-KJNodes"),
        "rgthree": ("rgthree", "rgthree-comfy"),
    }
    for spec in packs.NODE_TYPES:
        _, pack, _ = spec.type.split(".")
        assert (spec.category, spec.pack) == sections[pack], spec.type
        assert spec.advanced
        assert spec.version == 1
        assert len(spec.aliases) == 1
        assert workflow.TYPES[spec.type] is spec
        # The pack's emoji are not part of the name.
        assert spec.title.isascii(), spec.title


def _inputs(spec: workflow.NodeType) -> dict[str, Any]:
    """A pack node's required inputs: from the Lab's nodes, or written."""
    given: dict[str, Any] = {}
    for each in spec.inputs:
        if not each.required:
            continue
        if each.type == "image":
            given[each.name] = _link("photo", "image")
        elif each.type == "mask":
            given[each.name] = _link("mask", "mask")
        elif each.type == "text" and each.field is None:
            given[each.name] = _link("words", "text")
        elif each.field is not None and each.field.default is None:
            given[each.name] = "2 + 3"
    return given


@pytest.mark.parametrize("spec", packs.NODE_TYPES, ids=lambda spec: spec.type)
def test_each_pack_node_runs_with_its_defaults(
    core: testing.FakeCore, spec: workflow.NodeType
) -> None:
    gradient = Image.linear_gradient("L").resize((48, 32)).convert("RGB")
    with core.client() as client:
        photo = test_masks._upload(client, gradient)
        document = {
            "name": spec.title,
            "nodes": {
                "photo": {"type": "lab.picture", "inputs": {"picture": photo}},
                "mask": {
                    "type": "lab.image_to_mask",
                    "inputs": {"image": _link("photo", "image")},
                },
                "words": {
                    "type": "lab.text",
                    "inputs": {"text": "a fox\na heron"},
                },
                "node": {"type": spec.type, "inputs": _inputs(spec)},
            },
        }
        run, entries = test_runs._run(client, test_runs._save(client, document))

    assert run["state"] == "done", entries
    made = test_runs._done(entries)["node"]
    sockets = {"text": "text", "number": "number", "image": "image"}
    assert {name: out["type"] for name, out in made.items()} == {
        out.name: sockets.get(out.type, "image") for out in spec.outputs
    }


def _ran(
    client: Any, nodes: dict[str, Any]
) -> tuple[dict[str, Any], list[dict]]:
    return test_runs._run(
        client, test_runs._save(client, {"name": "Packs", "nodes": nodes})
    )


def _failed(entries: list[dict]) -> dict[str, str]:
    [failed] = [
        e["event"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "failed"
    ]
    return failed["error"]


def test_expressions_take_numbers_from_other_nodes(
    core: testing.FakeCore,
) -> None:
    nodes = {
        "seven": {"type": "lab.number", "inputs": {"value": _SEVEN}},
        "simple": {
            "type": "comfy.essentials.simple_math",
            "inputs": {"value": "a / 2 + c", "a": _link("seven", "number")},
        },
        "math": {
            "type": "comfy.custom_scripts.math_expression",
            "inputs": {
                "expression": "iif(a > 5, a ^ 1, 0)",
                "a": _link("seven", "number"),
            },
        },
    }
    with core.client() as client:
        run, entries = _ran(client, nodes)

    done = test_runs._done(entries)
    assert run["state"] == "done"
    # c not connected is 0, and 7 / 2 rounds half to even.
    assert done["simple"]["int"]["value"] == round(_SEVEN / 2)
    assert done["simple"]["float"]["value"] == _SEVEN / 2
    assert done["math"]["int"]["value"] == _SEVEN ^ 1


@pytest.mark.parametrize(
    ("node", "says"),
    [
        (
            {
                "type": "comfy.custom_scripts.math_expression",
                "inputs": {"expression": "__import__('os').getcwd()"},
            },
            "Math Expression does not understand “__import__('os').getcwd()”",
        ),
        (
            {
                "type": "comfy.essentials.simple_math",
                "inputs": {"value": "9 ** 9 ** 9"},
            },
            "9 ** 387420489 is past 2^63 − 1",
        ),
        (
            {
                "type": "comfy.custom_scripts.math_expression",
                "inputs": {"expression": "a * 2"},
            },
            "connect a number to a",
        ),
    ],
)
def test_an_expression_it_cannot_take_fails_its_node(
    core: testing.FakeCore, node: dict[str, Any], says: str
) -> None:
    with core.client() as client:
        run, entries = _ran(client, {"math": node})

    assert run["state"] == "failed"
    failed = _failed(entries)
    assert failed["code"] == "invalid_expression"
    assert says in failed["detail"]


def test_text_nodes_join_replace_and_draw_lines(core: testing.FakeCore) -> None:
    words = {"type": "lab.text", "inputs": {"text": "  red, blue,, red  "}}
    nodes = {
        "words": words,
        "lines": {"type": "lab.text", "inputs": {"text": "one\ntwo\nthree"}},
        "joined": {
            "type": "comfy.was.text_concatenate",
            "inputs": {
                "delimiter": "\\n",
                "text_a": _link("words", "text"),
                "text_c": _link("lines", "text"),
            },
        },
        "replaced": {
            "type": "comfy.was.text_find_and_replace",
            "inputs": {
                "text": _link("words", "text"),
                "find": "red",
                "replace": "green",
            },
        },
        "tidied": {
            "type": "comfy.custom_scripts.string_function",
            "inputs": {
                "action": "replace",
                "text_a": _link("words", "text"),
                "text_b": "blue",
                "text_c": "",
            },
        },
        "drawn": {
            "type": "comfy.was.text_random_line",
            "inputs": {"text": _link("lines", "text"), "seed": 4},
        },
        "again": {
            "type": "comfy.was.text_random_line",
            "inputs": {"text": _link("lines", "text"), "seed": 4},
        },
    }
    with core.client() as client:
        run, entries = _ran(client, nodes)

    done = test_runs._done(entries)
    assert run["state"] == "done"
    assert (
        done["joined"]["string"]["value"] == "red, blue,, red\none\ntwo\nthree"
    )
    assert done["replaced"]["result_text"]["value"] == (
        "  green, blue,, green  "
    )
    assert done["replaced"]["replacement_count_int"]["value"] == (
        words["inputs"]["text"].count("red")
    )
    assert done["tidied"]["string"]["value"] == "red, red"
    # The same seed draws the same line.
    assert done["drawn"]["string"] == done["again"]["string"]
    assert done["drawn"]["string"]["value"] in {"one", "two", "three"}


def _pack_line(text: str, seed: int) -> str:
    """The line WAS's Text Random Line draws: Python's generator, seeded."""
    drawn = random.Random()
    drawn.seed(seed)
    return drawn.choice(text.split("\n"))


@pytest.mark.parametrize("seed", [0, 1, 2, 5, _SEED])
def test_text_random_line_draws_the_packs_line(
    core: testing.FakeCore, seed: int
) -> None:
    # An empty line is a line, as in the pack: seed 1 draws it.
    text = "one\n\ntwo\nthree"
    nodes = {
        "lines": {"type": "lab.text", "inputs": {"text": text}},
        "drawn": {
            "type": "comfy.was.text_random_line",
            "inputs": {"text": _link("lines", "text"), "seed": seed},
        },
    }
    with core.client() as client:
        _, entries = _ran(client, nodes)

    drawn = test_runs._done(entries)["drawn"]["string"]["value"]
    assert drawn == _pack_line(text, seed)


@pytest.mark.parametrize(
    ("delimiter", "joined"),
    [
        ("\\n", "a\nb"),
        (",\\n", "a,\nb"),
        ("\\t|\\t", "a\t|\tb"),
        ("\\n\\n", "a\n\nb"),
        ("; ", "a; b"),
    ],
)
def test_text_concatenate_takes_typed_breaks_anywhere(
    core: testing.FakeCore, delimiter: str, joined: str
) -> None:
    nodes = {
        "a": {"type": "lab.text", "inputs": {"text": "a"}},
        "b": {"type": "lab.text", "inputs": {"text": "b"}},
        "joined": {
            "type": "comfy.was.text_concatenate",
            "inputs": {
                "delimiter": delimiter,
                "text_a": _link("a", "text"),
                "text_b": _link("b", "text"),
            },
        },
    }
    with core.client() as client:
        _, entries = _ran(client, nodes)

    assert test_runs._done(entries)["joined"]["string"]["value"] == joined


def test_string_function_does_not_run_patterns(core: testing.FakeCore) -> None:
    node = {
        "type": "comfy.custom_scripts.string_function",
        "inputs": {"action": "replace", "text_a": "aaa", "text_b": "/(a+)+$/"},
    }
    with core.client() as client:
        run, entries = _ran(client, {"replace": node})

    assert run["state"] == "failed"
    assert _failed(entries)["code"] == "pattern_unsupported"


def test_text_past_the_most_a_node_makes_fails(core: testing.FakeCore) -> None:
    long = "x" * workflow.MAX_TEXT
    node = {
        "type": "comfy.was.text_find_and_replace",
        "inputs": {"text": _link("long", "text"), "find": "x", "replace": long},
    }
    with core.client() as client:
        run, entries = _ran(
            client,
            {
                "long": {"type": "lab.text", "inputs": {"text": long}},
                "rep": node,
            },
        )

    assert run["state"] == "failed"
    assert _failed(entries)["code"] == "text_too_long"


def test_show_text_passes_on_what_it_shows(core: testing.FakeCore) -> None:
    nodes = {
        "words": {"type": "lab.text", "inputs": {"text": "a heron\nat dusk"}},
        "seven": {"type": "lab.number", "inputs": {"value": _SEVEN}},
        "shown": {
            "type": "comfy.custom_scripts.show_text",
            "inputs": {"text": _link("words", "text")},
        },
        "number": {
            "type": "comfy.custom_scripts.show_text",
            "inputs": {"text": _link("seven", "number")},
        },
        "on": {
            "type": "comfy.was.text_concatenate",
            "inputs": {
                "text_a": _link("shown", "string"),
                "text_b": _link("bang", "text"),
            },
        },
        "bang": {"type": "lab.text", "inputs": {"text": "!"}},
        "any": {
            "type": "comfy.rgthree.display_any",
            "inputs": {"source": _link("seven", "number")},
        },
    }
    with core.client() as client:
        run, entries = _ran(client, nodes)

    done = test_runs._done(entries)
    assert run["state"] == "done"
    assert done["shown"]["string"]["value"] == "a heron\nat dusk"
    assert done["number"]["string"]["value"] == str(_SEVEN)
    assert done["on"]["string"]["value"] == "a heron\nat dusk, !"
    # Display Any makes nothing: the canvas shows what feeds it.
    assert done["any"] == {}


def test_image_comparer_needs_both_pictures(core: testing.FakeCore) -> None:
    gradient = Image.linear_gradient("L").resize((8, 8)).convert("RGB")
    with core.client() as client:
        photo = test_masks._upload(client, gradient)
        nodes = {
            "photo": {"type": "lab.picture", "inputs": {"picture": photo}},
            "flip": {
                "type": "comfy.essentials.image_flip",
                "inputs": {"image": _link("photo", "image")},
            },
            "compare": {
                "type": "comfy.rgthree.image_comparer",
                "inputs": {
                    "image_a": _link("photo", "image"),
                    "image_b": _link("flip", "image"),
                },
            },
        }
        run, entries = _ran(client, nodes)
        del nodes["compare"]["inputs"]["image_b"]
        missing = test_runs._post_run(
            client, test_runs._save(client, {"name": "One", "nodes": nodes})
        )

    assert run["state"] == "done"
    assert test_runs._done(entries)["compare"] == {}
    [problem] = missing.json()["errors"]
    assert (problem["node"], problem["input"], problem["code"]) == (
        "compare",
        "image_b",
        "missing_input",
    )


def test_an_event_carries_the_start_of_a_long_text(
    core: testing.FakeCore,
) -> None:
    # Past what an event carries, within what a node may make.
    long = "a" * (runlog.SHOWN_TEXT - 1) + "b" * _SEVEN + "c" * _SEVEN
    nodes = {
        "long": {"type": "lab.text", "inputs": {"text": long}},
        "shown": {
            "type": "comfy.custom_scripts.show_text",
            "inputs": {"text": _link("long", "text")},
        },
        "count": {
            "type": "comfy.was.text_find_and_replace",
            "inputs": {"text": _link("shown", "string"), "find": "c"},
        },
    }
    with core.client() as client:
        run, entries = _ran(client, nodes)

    done = test_runs._done(entries)
    assert run["state"] == "done"
    for node, output in (("long", "text"), ("shown", "string")):
        assert done[node][output] == {
            "type": "text",
            "value": long[: runlog.SHOWN_TEXT],
            "length": len(long),
        }
    # What it feeds gets all of it.
    assert done["count"]["replacement_count_int"]["value"] == _SEVEN
    assert done["count"]["result_text"]["length"] == len(long) - _SEVEN


def test_the_whole_of_a_long_text_is_read_on_request(
    core: testing.FakeCore,
) -> None:
    long = "a" * runlog.SHOWN_TEXT + "b" * _SEVEN
    nodes = {
        "long": {"type": "lab.text", "inputs": {"text": long}},
        "seven": {"type": "lab.number", "inputs": {"value": _SEVEN}},
    }
    other = testing.headers(
        bloom_sdk.UserInfo("u-2", "Grace Hopper", "grace@example.com", "member")
    )
    with core.client() as client:
        run, _ = _ran(client, nodes)
        path = f"/runs/{run['id']}/nodes/{{}}/outputs/{{}}/text"
        whole = client.get(path.format("long", "text"))
        number = client.get(path.format("seven", "number"))
        missing = client.get(path.format("gone", "text"))
        theirs = client.get(path.format("long", "text"), headers=other)

    assert whole.status_code == http.HTTPStatus.OK
    assert whole.json() == {"text": long}
    assert {number.status_code, missing.status_code} == {
        http.HTTPStatus.NOT_FOUND
    }
    assert number.json()["code"] == "output_not_found"
    assert (theirs.status_code, theirs.json()["code"]) == (
        http.HTTPStatus.NOT_FOUND,
        "run_not_found",
    )


def test_live_text_is_cut_as_made_text_is() -> None:
    def sent(event: runlog.NodeEvent) -> runlog.NodeEvent:
        entry = runlog.Entry(seq=1, at=runlog.now(), event=event)
        cut = runlog.sent(entry).event
        assert isinstance(cut, runlog.NodeEvent)
        return cut

    live = runlog.NodeEvent(
        node="writer", state="running", text="x" * (runlog.SHOWN_TEXT + 1)
    )
    # Counted in characters, as Python and the page count them alike.
    emoji = runlog.NodeEvent(
        node="writer",
        state="done",
        outputs={
            "text": runlog.TextOutput(value="🦊" * (runlog.SHOWN_TEXT + 1))
        },
    )
    short = runlog.NodeEvent(
        node="writer",
        state="done",
        outputs={"text": runlog.TextOutput(value="short")},
    )

    assert len(sent(live).text or "") == runlog.SHOWN_TEXT
    assert len(live.text or "") == runlog.SHOWN_TEXT + 1
    cut = sent(emoji).model_dump()["outputs"]["text"]
    assert (len(cut["value"]), cut["length"]) == (
        runlog.SHOWN_TEXT,
        runlog.SHOWN_TEXT + 1,
    )
    assert sent(short).model_dump(exclude_none=True)["outputs"] == {
        "text": {"type": "text", "value": "short"}
    }


def test_grow_mask_with_blur_grows_the_flipped_mask(
    core: testing.FakeCore,
) -> None:
    dot = Image.new("RGB", (9, 9))
    dot.putpixel((4, 4), (255, 255, 255))
    with core.client() as client:
        photo = test_masks._upload(client, dot)
        nodes = {
            "photo": {"type": "lab.picture", "inputs": {"picture": photo}},
            "mask": {
                "type": "lab.image_to_mask",
                "inputs": {"image": _link("photo", "image")},
            },
            "grown": {
                "type": "comfy.kjnodes.grow_mask_with_blur",
                "inputs": {
                    "mask": _link("mask", "mask"),
                    "expand": 1,
                    "tapered_corners": "false",
                },
            },
            "flipped": {
                "type": "comfy.kjnodes.grow_mask_with_blur",
                "inputs": {
                    "mask": _link("mask", "mask"),
                    "expand": 1,
                    "flip_input": "true",
                },
            },
        }
        run, entries = _ran(client, nodes)
        done = test_runs._done(entries)
        grown = test_masks._fetched(client, done["grown"]["mask"])
        inverse = test_masks._fetched(client, done["grown"]["mask_inverted"])
        flipped = test_masks._fetched(client, done["flipped"]["mask"])

    assert run["state"] == "done"
    assert grown.getbbox() == (3, 3, 6, 6)
    assert inverse.getpixel((4, 4)) == 0
    assert inverse.getpixel((0, 0)) == _WHITE
    # The dot flipped is a hole, which grows over it.
    assert flipped.getpixel((4, 4)) == _WHITE
    assert flipped.getpixel((0, 0)) == _WHITE


@pytest.mark.parametrize(
    ("node", "code", "says"),
    [
        (
            {
                "type": "comfy.was.image_blank",
                "inputs": {"width": 4096, "height": 4096},
            },
            "picture_too_large",
            "This would make a picture of 4,096 × 4,096 pixels",
        ),
        (
            {
                "type": "comfy.essentials.image_resize",
                "inputs": {
                    "image": _link("photo", "image"),
                    "width": _MAX,
                    "height": _MAX,
                },
            },
            "picture_too_large",
            "16,384 × 16,384",
        ),
        (
            # Filled and cropped: the picture is first scaled far past.
            {
                "type": "comfy.essentials.image_resize",
                "inputs": {
                    "image": _link("photo", "image"),
                    "width": 8000,
                    "height": 8,
                    "method": "fill / crop",
                },
            },
            "picture_too_large",
            "8,000 × 4,000",
        ),
        (
            {
                "type": "comfy.kjnodes.image_concatenate",
                "inputs": {
                    "image1": _link("wide", "image"),
                    "image2": _link("wide", "image"),
                    "direction": "down",
                },
            },
            "picture_too_large",
            "4,000 × 8,000",
        ),
        (
            {
                "type": "comfy.essentials.image_crop",
                "inputs": {"image": _link("photo", "image"), "x_offset": 99},
            },
            "picture_too_small",
            "Nothing of the picture is inside this crop.",
        ),
        (
            {
                "type": "comfy.custom_scripts.constrain_image",
                "inputs": {"images": _link("photo", "image"), "max_height": 0},
            },
            "picture_too_small",
            "Raise its largest width and height.",
        ),
        (
            {
                "type": "comfy.essentials.mask_bounding_box",
                "inputs": {"mask": _link("black", "mask")},
            },
            "mask_empty",
            "This mask is black everywhere",
        ),
        (
            {
                "type": "comfy.was.image_levels_adjustment",
                "inputs": {
                    "image": _link("photo", "image"),
                    "black_level": 200,
                    "white_level": 100,
                },
            },
            "invalid_levels",
            "The white level must be above the black level",
        ),
    ],
)
def test_a_pack_step_that_cannot_be_made_fails_before_it_is(
    core: testing.FakeCore, node: dict[str, Any], code: str, says: str
) -> None:
    with core.client() as client:
        photo = test_masks._upload(client, Image.new("RGB", (8, 4)))
        nodes = {
            "photo": {"type": "lab.picture", "inputs": {"picture": photo}},
            "black": {
                "type": "lab.solid_mask",
                "inputs": {"value": 0, "width": 4, "height": 4},
            },
            "wide": {
                "type": "comfy.was.image_blank",
                "inputs": {"width": 4000, "height": 4000},
            },
            "step": node,
        }
        run, entries = _ran(client, nodes)

    assert run["state"] == "failed"
    failed = _failed(entries)
    assert failed["code"] == code
    assert says in failed["detail"]


@pytest.mark.parametrize(
    ("inputs", "name"),
    [
        ({"value": "a", "color_space": "LUV"}, "color_space"),
        ({"value": "a", "factor": 2}, "factor"),
        ({"value": "x" * 1001}, "value"),
    ],
)
def test_saving_holds_a_pack_node_to_its_fields(
    inputs: dict[str, Any], name: str
) -> None:
    spec = "comfy.essentials.image_color_match"
    if name == "value":
        spec = "comfy.essentials.simple_math"
    found = workflow.WorkflowIn.model_validate(
        {
            "name": "Fields",
            "nodes": {
                "node": {
                    "type": spec,
                    "inputs": {
                        k: v
                        for k, v in inputs.items()
                        if k in {i.name for i in workflow.TYPES[spec].inputs}
                    },
                }
            },
        }
    )

    problems = workflow.validate(found, complete=False)

    assert [(p.input, p.code) for p in problems] == [(name, "invalid_value")]


def test_the_reference_names_each_pack_node_in_its_packs_table() -> None:
    docs = _DOCS.read_text()
    for spec in packs.NODE_TYPES:
        section = docs[docs.index(f"#### {spec.category} [#") :]
        table = section[: section.index("\n\n", section.index("| ---"))]
        assert f"| {spec.title} (`{spec.type}`) |" in table, spec.type


@pytest.mark.parametrize(
    ("value", "step", "into", "says"),
    [
        (
            "4000",
            "comfy.essentials.mask_blur",
            "amount",
            "Amount must be from 0 to 256. “math” gives it 4,000",
        ),
        (
            "-1",
            "comfy.essentials.mask_bounding_box",
            "padding",
            "Padding must be from 0 to 4,096. “math” gives it -1",
        ),
        (
            # Cut to a whole 4,097 first, as a linked number always is.
            "4097.5",
            "comfy.was.image_blank",
            "width",
            "Width must be from 8 to 4,096. “math” gives it 4097.5",
        ),
        # The Lab's own nodes are held to their fields alike.
        (
            "1e6",
            "lab.solid_mask",
            "width",
            "Width must be from 1 to 16,384. “math” gives it 1,000,000",
        ),
    ],
)
def test_a_linked_number_its_input_would_refuse_fails_the_node(
    core: testing.FakeCore, value: str, step: str, into: str, says: str
) -> None:
    inputs: dict[str, Any] = {into: _link("math", "float")}
    if any(each.name == "mask" for each in workflow.TYPES[step].inputs):
        inputs["mask"] = _link("mask", "mask")
    with core.client() as client:
        photo = test_masks._upload(client, Image.new("RGB", (4, 4), "white"))
        nodes = {
            "photo": {"type": "lab.picture", "inputs": {"picture": photo}},
            "mask": {
                "type": "lab.image_to_mask",
                "inputs": {"image": _link("photo", "image")},
            },
            "math": {
                "type": "comfy.essentials.simple_math",
                "inputs": {"value": value},
            },
            "step": {"type": step, "inputs": inputs},
        }
        run, entries = _ran(client, nodes)

    assert run["state"] == "failed"
    [failed] = [
        e["event"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "failed"
    ]
    assert failed["node"] == "step"
    assert failed["error"]["code"] == "invalid_value"
    assert says in failed["error"]["detail"]


def test_a_linked_number_is_cut_to_whole_for_a_whole_input(
    core: testing.FakeCore,
) -> None:
    nodes = {
        "math": {
            "type": "comfy.essentials.simple_math",
            "inputs": {"value": "4096.5"},
        },
        "blank": {
            "type": "comfy.was.image_blank",
            "inputs": {"width": _link("math", "float"), "height": 8},
        },
    }
    with core.client() as client:
        run, entries = _ran(client, nodes)

    assert run["state"] == "done"
    assert test_runs._done(entries)["blank"]["image"]["width"] == _MAX // 4
