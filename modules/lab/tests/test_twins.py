"""Tests of ComfyUI's picture, mask and value nodes: twins of simple ones."""

from typing import Any

from bloom_sdk import testing
from PIL import Image
import pytest

import starters
from tests import test_masks
from tests import test_runs
import workflow

_link = test_runs._link
# What a twin is given where the simple node and it take another literal.
_GIVEN: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "comfy.image_scale": (
        {"width": 24, "height": 40, "mode": "fill"},
        {"width": 24, "height": 40, "crop": "center"},
    ),
}


def _inputs(
    spec: workflow.NodeType, photo: str, literals: dict[str, Any]
) -> dict[str, Any]:
    """A node's inputs: the photo and its mask where it takes them."""
    inputs: dict[str, Any] = dict(literals)
    for each in spec.inputs:
        if each.type == "image":
            inputs[each.name] = _link("photo", "image")
        elif each.type == "mask":
            inputs[each.name] = _link("mask", "mask")
        elif each.field and each.field.kind == "picture":
            inputs[each.name] = photo
        elif each.required and each.field and each.field.default is None:
            inputs[each.name] = "a fox"
    return inputs


@pytest.mark.parametrize("twin_type", sorted(workflow.TWINS))
def test_a_twin_makes_what_its_simple_node_makes(
    core: testing.FakeCore, twin_type: str
) -> None:
    twin = workflow.TWINS[twin_type]
    simple_given, twin_given = _GIVEN.get(twin_type, ({}, {}))
    gradient = Image.linear_gradient("L").resize((32, 48)).convert("RGB")
    with core.client() as client:
        photo = test_masks._upload(client, gradient)
        document = {
            "name": "Twins",
            "nodes": {
                "photo": {"type": "lab.picture", "inputs": {"picture": photo}},
                "mask": {
                    "type": "lab.image_to_mask",
                    "inputs": {"image": _link("photo", "image")},
                },
                "simple": {
                    "type": twin.of,
                    "inputs": _inputs(
                        workflow.TYPES[twin.of], photo, simple_given
                    ),
                },
                "twin": {
                    "type": twin_type,
                    "inputs": _inputs(
                        workflow.TYPES[twin_type], photo, twin_given
                    ),
                },
            },
        }
        run, entries = test_runs._run(client, test_runs._save(client, document))

    assert run["state"] == "done"
    # Reused, where the simple node is the one that makes the mask.
    done = {
        e["event"]["node"]: e["event"]["outputs"]
        for e in entries
        if e["event"]["type"] == "node"
        and e["event"]["state"] in {"done", "cached"}
    }
    renamed = {
        twin.outputs.get(name, name): output
        for name, output in done["simple"].items()
    }
    # A picture's id is its content's hash: the same picture, made once.
    assert done["twin"] == renamed


def test_a_twin_has_its_simple_nodes_sockets_under_comfyuis_names() -> None:
    for twin_type, twin in workflow.TWINS.items():
        spec, simple = workflow.TYPES[twin_type], workflow.TYPES[twin.of]
        named = {mine: theirs for theirs, mine in twin.inputs.items()}

        assert (spec.advanced, simple.advanced) == (True, False)
        assert spec.category in {"Image", "Mask", "Utilities"}
        assert [named.get(i.name, i.name) for i in simple.inputs] == [
            i.name for i in spec.inputs
        ]
        assert [(i.type, i.required) for i in spec.inputs] == [
            (i.type, i.required) for i in simple.inputs
        ]
        assert [twin.outputs.get(o.name, o.name) for o in simple.outputs] == [
            o.name for o in spec.outputs
        ]
        assert spec.cached == simple.cached
        # ComfyUI's names find the twin, never the simple node.
        assert not set(spec.aliases) & set(simple.aliases)


def test_a_workflow_saved_before_the_twins_opens_and_runs(
    core: testing.FakeCore,
) -> None:
    # Saved with the simple nodes alone, as every workflow was, and a Save
    # to gallery of its first version.
    with core.client() as client:
        photo = test_masks._upload(client, Image.new("RGB", (8, 8), "white"))
        document = {
            "name": "Before",
            "nodes": {
                "photo": {"type": "lab.picture", "inputs": {"picture": photo}},
                "mask": {
                    "type": "lab.image_to_mask",
                    "inputs": {"image": _link("photo", "image")},
                },
                "shown": {
                    "type": "lab.mask_to_image",
                    "inputs": {"mask": _link("mask", "mask")},
                },
                "keep": {
                    "type": "lab.save_image",
                    "version": 1,
                    "inputs": {"image": _link("shown", "image")},
                },
            },
        }
        workflow_id = test_runs._save(client, document)
        saved = client.get(f"/workflows/{workflow_id}").json()
        run, entries = test_runs._run(client, workflow_id)
        gallery = client.get("/gallery").json()

    assert {node["type"] for node in saved["nodes"].values()} == {
        "lab.picture",
        "lab.image_to_mask",
        "lab.mask_to_image",
        "lab.save_image",
    }
    assert run["state"] == "done"
    assert test_runs._nodes(entries)[-1] == ("keep", "done")
    assert len(gallery) == 1


def test_the_node_starters_read_as_comfyui_throughout() -> None:
    for starter in starters.STARTERS:
        types = [node.type for node in starter.workflow.nodes.values()]
        classic = any(each.startswith("sd.") for each in types)
        # The simple starters keep simple nodes; the others, ComfyUI's.
        assert all(
            workflow.TYPES[each].advanced == classic
            or each.startswith("model.")
            for each in types
        ), starter.id
