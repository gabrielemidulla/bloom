"""Tests of the workflow format, the validator and the order of a run."""

import pathlib

import pydantic
import pytest

import starters
import workflow

# The node types' reference, which says what `NODE_TYPES` says.
# Read rather than generated into the page, which has prose around it.
# A module never imports from `apps/`; this only reads a file there.
_DOCS = (
    pathlib.Path(__file__).parents[3]
    / "apps/docs/content/docs/reference/lab-workflows.mdx"
)


def _workflow(**nodes: dict) -> workflow.WorkflowIn:
    return workflow.WorkflowIn.model_validate({"name": "Test", "nodes": nodes})


def _link(node: str, output: str) -> dict[str, str]:
    return {"from": node, "output": output}


def _codes(found: workflow.WorkflowIn, *, complete: bool = True) -> list:
    return [
        (p.node, p.input, p.code)
        for p in workflow.validate(found, complete=complete)
    ]


def test_a_connected_workflow_has_no_problems() -> None:
    found = _workflow(
        idea={"type": "lab.text", "inputs": {"text": "a fox"}},
        draw={
            "type": "model.generate_image",
            "inputs": {"prompt": _link("idea", "text"), "steps": 4},
        },
    )

    assert workflow.validate(found, complete=True) == []


def test_links_are_saved_by_name_with_from() -> None:
    found = _workflow(
        idea={"type": "lab.text", "inputs": {"text": "a fox"}},
        ask={"type": "model.chat", "inputs": {"prompt": _link("idea", "text")}},
    )

    saved = found.model_dump(mode="json")

    assert saved["nodes"]["ask"]["inputs"]["prompt"] == _link("idea", "text")
    assert saved["bloom_workflow"] == 1


@pytest.mark.parametrize("starter", starters.STARTERS, ids=lambda s: s.id)
def test_starters_are_valid_workflows(starter: starters.Starter) -> None:
    problems = workflow.validate(starter.workflow, complete=False)

    assert problems == []


def test_an_unknown_node_type_is_named() -> None:
    found = _workflow(odd={"type": "lab.teleport"})

    [problem] = workflow.validate(found, complete=True)

    assert (problem.node, problem.code) == ("odd", "unknown_node_type")
    assert "lab.teleport" in problem.detail


def test_a_node_from_a_newer_lab_is_unknown() -> None:
    found = _workflow(idea={"type": "lab.text", "version": 2})

    assert _codes(found) == [("idea", None, "unknown_node_type")]


def test_an_unknown_input_is_named() -> None:
    found = _workflow(idea={"type": "lab.text", "inputs": {"txt": "x"}})

    assert ("idea", "txt", "unknown_input") in _codes(found)


def test_types_must_match() -> None:
    found = _workflow(
        idea={"type": "lab.text", "inputs": {"text": "x"}},
        draw={
            "type": "model.generate_image",
            "inputs": {"prompt": "x", "init_image": _link("idea", "text")},
        },
    )

    [problem] = workflow.validate(found, complete=True)

    assert (problem.node, problem.input, problem.code) == (
        "draw",
        "init_image",
        "type_mismatch",
    )
    assert problem.detail == (
        "Starting picture takes a picture, and “idea” gives text. Connect "
        "another output."
    )


def test_a_number_feeds_text() -> None:
    found = _workflow(
        seed={"type": "lab.seed", "inputs": {"seed": 7}},
        ask={"type": "model.chat", "inputs": {"prompt": _link("seed", "seed")}},
    )

    assert workflow.validate(found, complete=True) == []


def test_a_link_to_a_missing_node_or_output_is_named() -> None:
    found = _workflow(
        idea={"type": "lab.text", "inputs": {"text": "x"}},
        ask={
            "type": "model.chat",
            "inputs": {
                "prompt": _link("gone", "text"),
                "instructions": _link("idea", "answer"),
            },
        },
    )

    assert _codes(found) == [
        ("ask", "prompt", "missing_node"),
        ("ask", "instructions", "unknown_output"),
    ]


@pytest.mark.parametrize(
    ("inputs", "detail"),
    [
        ({"prompt": "x", "seed": -1}, "Seed must be from 0 to 2,147,483,647."),
        ({"prompt": "x", "steps": 2.5}, "Steps must be a whole number."),
        ({"prompt": "x", "seed": "seven"}, "Seed must be a number."),
        ({"prompt": "x", "seed": float("inf")}, "Seed must be a number."),
        ({"prompt": "x", "steps": float("nan")}, "Steps must be a number."),
        ({"prompt": 3}, "Prompt must be text."),
        ({"prompt": "x" * 20_001}, "Prompt may be at most 20,000 characters."),
        (
            {"prompt": "x", "init_image": "a" * 64},
            "Starting picture must be connected to a picture.",
        ),
        (
            {"prompt": "x", "sampler": _link("x", "text")},
            "Sampler cannot be connected; set it on the node.",
        ),
    ],
)
def test_literals_are_checked(inputs: dict, detail: str) -> None:
    found = _workflow(
        x={"type": "lab.text", "inputs": {"text": "x"}},
        draw={"type": "model.generate_image", "inputs": inputs},
    )

    [problem] = workflow.validate(found, complete=True)

    assert problem.code == "invalid_value"
    assert problem.detail == detail


def test_choices_are_checked() -> None:
    found = _workflow(
        square={"type": "lab.resize", "inputs": {"mode": "squash"}},
    )

    assert ("square", "mode", "invalid_value") in _codes(found)


def test_a_picture_is_named_by_its_hash() -> None:
    found = _workflow(photo={"type": "lab.picture", "inputs": {"picture": "x"}})

    assert _codes(found) == [("photo", "picture", "invalid_value")]


def test_missing_inputs_matter_only_to_run() -> None:
    found = _workflow(
        draw={"type": "model.generate_image"},
        square={"type": "lab.resize"},
    )

    assert _codes(found, complete=False) == []
    # Width and height have defaults; the picture must be connected.
    assert _codes(found) == [
        ("draw", "prompt", "missing_input"),
        ("square", "image", "missing_input"),
    ]
    assert workflow.validate(found, complete=True)[1].detail == (
        "“Resize” needs its picture connected."
    )


def test_a_templates_fields_are_its_inputs() -> None:
    found = _workflow(
        idea={"type": "lab.text", "inputs": {"text": "a fox"}},
        say={
            "type": "lab.template",
            "inputs": {
                "template": "{subject} in {style}, {subject} again",
                "subject": _link("idea", "text"),
            },
        },
    )

    assert workflow.template_fields(found.nodes["say"].inputs["template"]) == [
        "subject",
        "style",
    ]
    assert _codes(found) == [("say", "style", "missing_input")]


def test_a_templates_field_may_not_be_named_as_an_input() -> None:
    found = _workflow(
        say={"type": "lab.template", "inputs": {"template": "{template}"}},
    )

    assert _codes(found) == [("say", "template", "invalid_value")]


def test_model_settings_are_the_model_managers_to_check() -> None:
    found = _workflow(
        draw={
            "type": "model.generate_image",
            "inputs": {
                "prompt": "x",
                "steps": 500,
                "cfg_scale": 99,
                "width": 8192,
            },
        },
    )

    assert _codes(found) == []


def test_a_node_keeps_no_unknown_layout() -> None:
    with pytest.raises(pydantic.ValidationError):
        workflow.Node.model_validate(
            {"type": "lab.text", "ui": {"x": 1, "width": 300}}
        )


def test_a_node_keeps_its_pictures_hidden_and_says_so_only_then() -> None:
    hidden = workflow.Node.model_validate(
        {"type": "lab.text", "ui": {"x": 1, "y": 2, "pictures_hidden": True}}
    )
    shown = workflow.Node.model_validate(
        {"type": "lab.text", "ui": {"pictures_hidden": False}}
    )

    assert hidden.model_dump()["ui"] == {
        "x": 1,
        "y": 2,
        "pictures_hidden": True,
    }
    assert shown.model_dump()["ui"] == {"x": 0, "y": 0}


def test_node_ids_are_names() -> None:
    found = _workflow(**{"Big Node": {"type": "lab.text"}})

    assert _codes(found) == [("Big Node", None, "invalid_node_id")]


def test_a_loop_is_refused() -> None:
    found = _workflow(
        a={"type": "model.chat", "inputs": {"prompt": _link("b", "text")}},
        b={"type": "model.chat", "inputs": {"prompt": _link("a", "text")}},
        c={"type": "lab.text", "inputs": {"text": "x"}},
    )

    assert _codes(found) == [("a", None, "cycle"), ("b", None, "cycle")]


def test_too_many_nodes_are_refused() -> None:
    found = _workflow(**{f"n{i}": {"type": "lab.number"} for i in range(201)})

    assert _codes(found) == [("", None, "too_large")]


def test_a_document_too_long_is_refused() -> None:
    long_text = "x" * workflow.MAX_TEXT
    found = _workflow(
        **{
            f"n{i}": {"type": "lab.text", "inputs": {"text": long_text}}
            for i in range(51)
        }
    )

    assert _codes(found) == [("", None, "too_large")]


def test_order_puts_each_node_after_what_feeds_it() -> None:
    found = _workflow(
        draw={
            "type": "model.generate_image",
            "inputs": {
                "prompt": _link("ask", "text"),
                "seed": _link("s", "seed"),
            },
        },
        ask={"type": "model.chat", "inputs": {"prompt": _link("idea", "text")}},
        idea={"type": "lab.text"},
        s={"type": "lab.seed"},
        other={"type": "lab.text"},
    )

    everything = workflow.order(found)
    to_ask = workflow.order(found, "ask")

    assert everything.index("idea") < everything.index("ask")
    assert everything.index("ask") < everything.index("draw")
    assert everything.index("s") < everything.index("draw")
    assert set(everything) == set(found.nodes)
    assert to_ask == ["idea", "ask"]


def _classic() -> workflow.WorkflowIn:
    return _workflow(
        idea={"type": "lab.text", "inputs": {"text": "a fox"}},
        ckpt={"type": "sd.load_checkpoint"},
        pos={
            "type": "sd.encode_prompt",
            "inputs": {
                "clip": _link("ckpt", "clip"),
                "text": _link("idea", "text"),
            },
        },
        neg={
            "type": "sd.encode_prompt",
            "inputs": {"clip": _link("ckpt", "clip")},
        },
        empty={"type": "sd.empty_latent"},
        k={
            "type": "sd.sampler",
            "inputs": {
                "model": _link("ckpt", "model"),
                "positive": _link("pos", "conditioning"),
                "negative": _link("neg", "conditioning"),
                "latent_image": _link("empty", "latent"),
            },
        },
        out={
            "type": "sd.vae_decode",
            "inputs": {
                "samples": _link("k", "latent"),
                "vae": _link("ckpt", "vae"),
            },
        },
    )


def test_a_segment_is_a_decode_and_its_handles() -> None:
    found = _classic()

    members = workflow.segment(found, "out")

    assert workflow.validate(found, complete=True) == []
    assert members == ["empty", "ckpt", "neg", "pos", "k", "out"]
    assert workflow.segment(found, "idea") == ["idea"]
    folded = [
        node_id
        for node_id, node in found.nodes.items()
        if workflow.TYPES[node.type].folded
    ]
    assert folded == ["ckpt", "pos", "neg", "empty", "k"]


def test_a_handle_takes_only_its_own_socket() -> None:
    found = _classic()
    found.nodes["k"].inputs["model"] = workflow.Link(from_="ckpt", output="vae")

    assert _codes(found) == [("k", "model", "type_mismatch")]


def test_save_image_version_one_is_migrated() -> None:
    found = _workflow(
        photo={"type": "lab.picture"},
        keep={
            "type": "lab.save_image",
            "inputs": {"image": _link("photo", "image")},
        },
    )

    migrated = workflow.migrate(found)

    current = workflow.TYPES["lab.save_image"].version
    assert migrated.nodes["keep"].version == current
    assert migrated.nodes["keep"].inputs == {
        "images": workflow.Link(from_="photo", output="image")
    }
    assert _codes(migrated, complete=False) == []


def _table() -> str:
    """The reference's table of node types, as the types are."""

    def names(items: list) -> str:
        return ", ".join(f"`{each.name}`" for each in items)

    rows = ["| Type | Title | Inputs | Outputs |", "| --- | --- | --- | --- |"]
    for spec in workflow.NODE_TYPES:
        cells = [f"`{spec.type}`", spec.title, names(spec.inputs)]
        cells.append(names(spec.outputs))
        rows.append("|" + "".join(f" {c} |" if c else " |" for c in cells))
    return "\n".join(rows)


def test_the_reference_lists_every_node_type_as_it_is() -> None:
    assert _table() in _DOCS.read_text()


def test_a_migration_never_drops_a_link() -> None:
    found = _workflow(
        photo={"type": "lab.picture"},
        keep={
            "type": "lab.save_image",
            "version": 1,
            "inputs": {
                "image": _link("photo", "image"),
                "images": _link("photo", "image"),
            },
        },
    )

    migrated = workflow.migrate(found)

    assert set(migrated.nodes["keep"].inputs) == {"image", "images"}
    assert ("keep", "image", "unknown_input") in _codes(migrated)


def test_every_older_version_has_a_migration() -> None:
    for spec in workflow.NODE_TYPES:
        for version in range(1, spec.version):
            assert (spec.type, version) in workflow.MIGRATIONS
    for node_type, version in workflow.MIGRATIONS:
        assert version < workflow.TYPES[node_type].version
