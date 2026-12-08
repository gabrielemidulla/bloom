"""Tests of Reroute: it takes the type it is fed, and is no step of a run."""

from typing import Any

from bloom_sdk import testing
import pytest

from tests import test_classic
from tests import test_runs
import workflow

_link = test_runs._link
_SEVEN = 7


def _reroute(given: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "type": "comfy.reroute",
        "inputs": {"input": given} if given else {},
    }


def _problems(nodes: dict[str, Any], *, complete: bool = False) -> list:
    found = workflow.validate(
        workflow.WorkflowIn.model_validate({"name": "R", "nodes": nodes}),
        complete=complete,
    )
    return [(p.node, p.input, p.code) for p in found]


_NUMBER = {"type": "lab.number", "inputs": {"value": _SEVEN}}


def test_a_reroute_gives_the_type_it_is_fed() -> None:
    nodes = {
        "seven": _NUMBER,
        "on": _reroute(_link("seven", "number")),
        "further": _reroute(_link("on", "output")),
        "math": {
            "type": "comfy.essentials.simple_math",
            "inputs": {"value": "a", "a": _link("further", "output")},
        },
        # A number feeds text, through Reroutes as well.
        "words": {
            "type": "comfy.custom_scripts.show_text",
            "inputs": {"text": _link("further", "output")},
        },
    }

    assert _problems(nodes, complete=True) == []
    document = workflow.WorkflowIn.model_validate({"name": "R", "nodes": nodes})
    assert (
        workflow.output_type(
            document, workflow.Link(from_="further", output="output")
        )
        == "number"
    )


def test_a_reroute_feeds_only_what_takes_its_type() -> None:
    nodes = {
        "seven": _NUMBER,
        "on": _reroute(_link("seven", "number")),
        "mask": {
            "type": "lab.invert_mask",
            "inputs": {"mask": _link("on", "output")},
        },
    }

    assert _problems(nodes) == [("mask", "mask", "type_mismatch")]


def test_a_reroute_fed_by_nothing_feeds_anything_until_a_run() -> None:
    nodes = {
        "on": _reroute(),
        "mask": {
            "type": "lab.invert_mask",
            "inputs": {"mask": _link("on", "output")},
        },
    }

    assert _problems(nodes) == []
    assert _problems(nodes, complete=True) == [("on", "input", "missing_input")]


def test_a_reroute_that_leads_nowhere_is_left_out(
    core: testing.FakeCore,
) -> None:
    nodes = {
        "seven": _NUMBER,
        "stray": _reroute(),
        "after": _reroute(_link("stray", "output")),
    }
    with core.client() as client:
        run, entries = test_runs._run(
            client, test_runs._save(client, {"name": "R", "nodes": nodes})
        )

    assert _problems(nodes, complete=True) == []
    assert run["state"] == "done"
    assert test_runs._nodes(entries) == [
        ("seven", "running"),
        ("seven", "done"),
    ]


def test_a_loop_of_reroutes_is_a_cycle() -> None:
    nodes = {
        "one": _reroute(_link("two", "output")),
        "two": _reroute(_link("one", "output")),
    }

    assert {code for _, _, code in _problems(nodes)} == {"cycle"}


def test_a_reroute_takes_no_value_set_on_it() -> None:
    nodes = {"on": {"type": "comfy.reroute", "inputs": {"input": "text"}}}

    [problem] = workflow.validate(
        workflow.WorkflowIn.model_validate({"name": "R", "nodes": nodes}),
        complete=False,
    )
    assert (problem.node, problem.input, problem.code) == (
        "on",
        "input",
        "invalid_value",
    )
    assert problem.detail == "A Reroute takes only a wire. Connect its input."


def test_a_reroute_is_no_step_of_a_run(core: testing.FakeCore) -> None:
    nodes = {
        "seven": _NUMBER,
        "on": _reroute(_link("seven", "number")),
        "math": {
            "type": "comfy.essentials.simple_math",
            "inputs": {"value": "a * 2", "a": _link("on", "output")},
        },
    }
    with core.client() as client:
        workflow_id = test_runs._save(client, {"name": "R", "nodes": nodes})
        run, entries = test_runs._run(client, workflow_id)
        # Up to a Reroute is up to what feeds it.
        _, upto = test_runs._run(client, workflow_id, to="on")

    assert run["state"] == "done"
    assert "on" not in {node for node, _ in test_runs._nodes(entries)}
    assert test_runs._done(entries)["math"]["int"]["value"] == _SEVEN * 2
    assert test_runs._nodes(upto) == [("seven", "running"), ("seven", "done")]


def test_a_reroute_holds_a_linked_number_to_its_range(
    core: testing.FakeCore,
) -> None:
    nodes = {
        "big": {"type": "lab.number", "inputs": {"value": 99999}},
        "on": _reroute(_link("big", "number")),
        "blur": {
            "type": "comfy.essentials.mask_blur",
            "inputs": {
                "mask": _link("mask", "mask"),
                "amount": _link("on", "output"),
            },
        },
        "mask": {"type": "lab.solid_mask", "inputs": {"width": 8, "height": 8}},
    }
    with core.client() as client:
        workflow_id = test_runs._save(client, {"name": "R", "nodes": nodes})
        run, entries = test_runs._run(client, workflow_id)

    assert run["state"] == "failed"
    [failed] = [
        e["event"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "failed"
    ]
    assert (failed["node"], failed["error"]["code"]) == (
        "blur",
        "invalid_value",
    )


@pytest.mark.parametrize("output", ["model", "clip"])
def test_a_reroute_carries_a_handle_inside_its_segment(
    core: testing.FakeCore, output: str
) -> None:
    core.on("POST", test_classic._GRAPH, test_classic._painter)
    rerouted = test_classic._chain()
    nodes = rerouted["nodes"]
    nodes["on"] = _reroute(_link("checkpoint", output))
    for node in nodes.values():
        for name, given in node.get("inputs", {}).items():
            if given == _link("checkpoint", output) and node is not nodes["on"]:
                node["inputs"][name] = _link("on", "output")
    with core.client() as client:
        _, entries = test_runs._run(client, test_runs._save(client, rerouted))
        _, plain = test_runs._run(
            client, test_runs._save(client, test_classic._chain())
        )

    # The same call: the second, without the Reroute, is the first's.
    assert ("decode", "done") in test_runs._nodes(entries)
    assert ("decode", "cached") in test_runs._nodes(plain)
    [asked] = test_runs._calls(core, test_classic._GRAPH)
    assert "on" not in asked["nodes"]
    assert asked["nodes"]["sampler"]["inputs"]["model"] == _link(
        "checkpoint", "model"
    )
