"""Tests of ComfyUI's classic nodes: segments, their one call, the cache."""

import base64
import http
import io
import json
import pathlib
from typing import Any

from bloom_sdk import testing
import httpx
from PIL import Image
import pytest

import executor
import nodes
from tests import test_runs
import workflow

_GRAPH = "/inference/v1/images/graph"
_SEED = 7
# The model manager's contract, as `make api` exports it. A module never
# imports from `apps/`, and the repository has no suite of its own for a
# contract between two of its parts, so the Lab's tests read the file.
_MANAGER = pathlib.Path(__file__).parents[3] / "apps/models/openapi.json"


def _link(node: str, output: str) -> dict[str, str]:
    return {"from": node, "output": output}


def _png(colour: str = "teal") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), colour).save(out, format="PNG")
    return out.getvalue()


def _painter(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    seed = next(
        (
            each["inputs"].get("seed", 42)
            for each in body["nodes"].values()
            if each["type"] == "sd.sampler"
        ),
        42,
    )
    return testing.image_reply(_png(f"#{seed % 256:02x}4060"), seed=seed)


def _chain(seed: int | None = _SEED, **renamed: str) -> dict[str, Any]:
    """Text to image as ComfyUI draws it, ids renamed `old="new"`."""

    def at(name: str) -> str:
        return renamed.get(name, name)

    sampler: dict[str, Any] = {
        "model": _link(at("checkpoint"), "model"),
        "positive": _link(at("positive"), "conditioning"),
        "negative": _link(at("negative"), "conditioning"),
        "latent_image": _link(at("latent"), "latent"),
        "steps": 4,
        "denoise": 1,
    }
    if seed is not None:
        sampler["seed"] = seed
    nodes = {
        "idea": {"type": "lab.text", "inputs": {"text": "a fox"}},
        "checkpoint": {"type": "sd.load_checkpoint"},
        "positive": {
            "type": "sd.encode_prompt",
            "inputs": {
                "clip": _link(at("checkpoint"), "clip"),
                "text": _link(at("idea"), "text"),
            },
        },
        "negative": {
            "type": "sd.encode_prompt",
            "inputs": {"clip": _link(at("checkpoint"), "clip"), "text": "blur"},
        },
        "latent": {"type": "sd.empty_latent", "inputs": {"width": 512}},
        "sampler": {"type": "sd.sampler", "inputs": sampler},
        "decode": {
            "type": "sd.vae_decode",
            "inputs": {
                "samples": _link(at("sampler"), "latent"),
                "vae": _link(at("checkpoint"), "vae"),
            },
        },
        "keep": {
            "type": "lab.preview_image",
            "inputs": {"images": _link(at("decode"), "image")},
        },
    }
    return {
        "name": "Classic",
        "nodes": {at(node_id): node for node_id, node in nodes.items()},
    }


# In the order of their links' names, ids aside.
_SEGMENT = ["latent", "checkpoint", "negative", "positive", "sampler", "decode"]


def test_a_classic_chain_is_one_call(core: testing.FakeCore) -> None:
    core.on("POST", _GRAPH, _painter)
    with core.client() as client:
        workflow_id = test_runs._save(client, _chain())
        run, entries = test_runs._run(client, workflow_id)

    assert run["state"] == "done"
    states = test_runs._nodes(entries)
    assert states == [
        ("idea", "running"),
        ("idea", "done"),
        *[(node, "running") for node in _SEGMENT],
        *[(node, "done") for node in _SEGMENT],
        ("keep", "running"),
        ("keep", "done"),
    ]
    picture = test_runs._done(entries)["decode"]["image"]
    assert (picture["width"], picture["height"]) == (64, 48)
    [asked] = test_runs._calls(core, _GRAPH)
    assert asked["model"] == "painter"
    assert set(asked["nodes"]) == set(_SEGMENT)
    # Data from outside the segment is given as values; handles as links.
    assert asked["nodes"]["positive"] == {
        "type": "sd.encode_prompt",
        "inputs": {"clip": _link("checkpoint", "clip"), "text": "a fox"},
    }
    assert asked["nodes"]["latent"]["inputs"] == {"width": 512}
    assert asked["nodes"]["sampler"]["inputs"]["seed"] == _SEED
    assert asked["nodes"]["checkpoint"] == {
        "type": "sd.load_checkpoint",
        "inputs": {},
    }


def test_a_segment_is_cached_whatever_its_nodes_are_called(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GRAPH, _painter)
    renamed = _chain(
        checkpoint="model_a", sampler="k", positive="z", negative="a"
    )
    with core.client() as client:
        first = test_runs._save(client, _chain())
        test_runs._run(client, first)
        second = test_runs._save(client, renamed)
        _, again = test_runs._run(client, second)

    assert ("decode", "cached") in test_runs._nodes(again)
    assert ("k", "cached") in test_runs._nodes(again)
    assert len(test_runs._calls(core, _GRAPH)) == 1


def test_a_new_way_of_folding_draws_again(
    core: testing.FakeCore, monkeypatch: pytest.MonkeyPatch
) -> None:
    core.on("POST", _GRAPH, _painter)
    with core.client() as client:
        workflow_id = test_runs._save(client, _chain())
        test_runs._run(client, workflow_id)
        monkeypatch.setattr(executor, "_FOLD", executor._FOLD + 1)
        _, again = test_runs._run(client, workflow_id)

    assert ("decode", "done") in test_runs._nodes(again)
    assert [len(test_runs._calls(core, _GRAPH))] == [2]


def test_a_changed_setting_draws_again(core: testing.FakeCore) -> None:
    core.on("POST", _GRAPH, _painter)
    changed = _chain()
    changed["nodes"]["latent"]["inputs"]["width"] = 768
    with core.client() as client:
        test_runs._run(client, test_runs._save(client, _chain()))
        _, again = test_runs._run(client, test_runs._save(client, changed))

    assert ("decode", "done") in test_runs._nodes(again)
    assert [len(test_runs._calls(core, _GRAPH))] == [2]


def test_a_sampler_without_a_seed_draws_each_run(
    core: testing.FakeCore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drawn = iter([11, 12])
    monkeypatch.setattr(nodes, "draw_seed", lambda: next(drawn))
    core.on("POST", _GRAPH, _painter)
    with core.client() as client:
        workflow_id = test_runs._save(client, _chain(seed=None))
        _, first = test_runs._run(client, workflow_id)
        _, again = test_runs._run(client, workflow_id)

    # A new seed each run, said, so it can be kept.
    assert ("decode", "done") in test_runs._nodes(again)
    calls = test_runs._calls(core, _GRAPH)
    assert [c["nodes"]["sampler"]["inputs"]["seed"] for c in calls] == [11, 12]
    seeds = [test_runs._done(each)["sampler"] for each in (first, again)]
    assert seeds == [
        {"seed": {"type": "number", "value": 11}},
        {"seed": {"type": "number", "value": 12}},
    ]


def test_keeping_a_drawn_seed_reuses_its_picture(
    core: testing.FakeCore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nodes, "draw_seed", lambda: 11)
    core.on("POST", _GRAPH, _painter)
    with core.client() as client:
        test_runs._run(client, test_runs._save(client, _chain(seed=None)))
        _, kept = test_runs._run(
            client, test_runs._save(client, _chain(seed=11))
        )

    assert len(test_runs._calls(core, _GRAPH)) == 1
    assert ("decode", "cached") in test_runs._nodes(kept)


def test_a_sampler_without_a_seed_is_one_picture_however_decoded(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GRAPH, _painter)
    both = _chain(seed=None)
    both["nodes"]["again"] = both["nodes"]["decode"]
    with core.client() as client:
        _, entries = test_runs._run(client, test_runs._save(client, both))

    calls = test_runs._calls(core, _GRAPH)
    seeds = {c["nodes"]["sampler"]["inputs"]["seed"] for c in calls}
    # The second decode is the same picture: it is the first's, reused.
    assert [len(calls), len(seeds)] == [1, 1]
    assert ("again", "cached") in test_runs._nodes(entries)


def test_a_node_two_decodes_share_settles_once(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GRAPH, _painter)
    both = _chain()
    both["nodes"]["again"] = both["nodes"]["decode"]
    with core.client() as client:
        _, entries = test_runs._run(client, test_runs._save(client, both))

    shared = [s for n, s in test_runs._nodes(entries) if n == "checkpoint"]
    assert shared == ["running", "done"]


def test_a_busy_model_keeps_the_whole_segment_waiting(
    core: testing.FakeCore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executor, "WAIT_FIRST", 0.01)
    answers = iter([http.HTTPStatus.TOO_MANY_REQUESTS])

    def busy_then_free(request: httpx.Request) -> httpx.Response:
        if next(answers, None) is not None:
            return testing.problem(
                http.HTTPStatus.TOO_MANY_REQUESTS, "queue_full", "Busy."
            )
        return _painter(request)

    core.on("POST", _GRAPH, busy_then_free)
    with core.client() as client:
        _, entries = test_runs._run(client, test_runs._save(client, _chain()))

    waiting = {n for n, s in test_runs._nodes(entries) if s == "waiting"}
    assert waiting == set(_SEGMENT)


def test_a_linked_number_into_a_whole_setting_is_whole(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GRAPH, _painter)
    chain = _chain()
    chain["nodes"]["four"] = {"type": "lab.number", "inputs": {"value": 4.7}}
    chain["nodes"]["sampler"]["inputs"]["steps"] = _link("four", "number")
    with core.client() as client:
        test_runs._run(client, test_runs._save(client, chain))

    [asked] = test_runs._calls(core, _GRAPH)
    assert [asked["nodes"]["sampler"]["inputs"]["steps"]] == [4]


def test_a_refusal_is_shown_on_the_node_it_names(
    core: testing.FakeCore,
) -> None:
    core.on(
        "POST",
        _GRAPH,
        lambda _: testing.problem(
            http.HTTPStatus.UNPROCESSABLE_CONTENT,
            "not_expressible",
            "This KSampler starts from a latent another KSampler made. "
            "Start it from an Empty Latent Image or a VAE Encode.",
            node="sampler",
        ),
    )
    with core.client() as client:
        workflow_id = test_runs._save(client, _chain())
        run, entries = test_runs._run(client, workflow_id)

    assert run["state"] == "failed"
    [failed] = [
        e["event"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "failed"
    ]
    assert failed["node"] == "sampler"
    assert failed["error"]["code"] == "not_expressible"
    states = test_runs._nodes(entries)
    assert ("decode", "skipped") in states
    assert ("keep", "skipped") in states


def test_a_refusal_naming_no_node_is_the_decodes(
    core: testing.FakeCore,
) -> None:
    core.on(
        "POST",
        _GRAPH,
        lambda _: testing.problem(
            http.HTTPStatus.SERVICE_UNAVAILABLE, "no_model", "No painter."
        ),
    )
    with core.client() as client:
        _, entries = test_runs._run(client, test_runs._save(client, _chain()))

    assert ("decode", "failed") in test_runs._nodes(entries)


def _with_loras() -> dict[str, Any]:
    """The classic chain through a Load LoRA and a Load LoRA (model only)."""
    document = _chain()
    found = document["nodes"]
    found["style"] = {
        "type": "sd.load_lora",
        "inputs": {
            "model": _link("checkpoint", "model"),
            "clip": _link("checkpoint", "clip"),
            "lora_name": "paper-cut",
            "strength_model": 0.8,
            "strength_clip": 0.8,
        },
    }
    found["detail"] = {
        "type": "sd.load_lora_model_only",
        "inputs": {
            "model": _link("style", "model"),
            "lora_name": "fine-lines",
        },
    }
    found["sampler"]["inputs"]["model"] = _link("detail", "model")
    for prompt in ("positive", "negative"):
        found[prompt]["inputs"]["clip"] = _link("style", "clip")
    return document


def test_a_chain_of_loras_is_in_the_one_call(core: testing.FakeCore) -> None:
    core.on("POST", _GRAPH, _painter)
    with core.client() as client:
        run, _ = test_runs._run(client, test_runs._save(client, _with_loras()))

    assert run["state"] == "done"
    [asked] = test_runs._calls(core, _GRAPH)
    assert set(asked["nodes"]) == {*_SEGMENT, "style", "detail"}
    assert asked["nodes"]["style"]["inputs"] == {
        "model": _link("checkpoint", "model"),
        "clip": _link("checkpoint", "clip"),
        "lora_name": "paper-cut",
        "strength_model": 0.8,
        "strength_clip": 0.8,
    }
    # A strength left empty is ComfyUI's default, as trained.
    assert asked["nodes"]["detail"]["inputs"] == {
        "model": _link("style", "model"),
        "lora_name": "fine-lines",
        "strength_model": 1,
    }
    assert asked["nodes"]["sampler"]["inputs"]["model"] == _link(
        "detail", "model"
    )


def test_another_lora_draws_again(core: testing.FakeCore) -> None:
    core.on("POST", _GRAPH, _painter)
    changed = _with_loras()
    changed["nodes"]["detail"]["inputs"]["lora_name"] = "ink"
    with core.client() as client:
        test_runs._run(client, test_runs._save(client, _with_loras()))
        _, again = test_runs._run(client, test_runs._save(client, changed))

    assert ("decode", "done") in test_runs._nodes(again)
    assert [len(test_runs._calls(core, _GRAPH))] == [2]


@pytest.mark.parametrize(
    ("code", "detail"),
    [
        (
            "not_expressible",
            "This LoRA changes the text encoder too, and Bloom applies one "
            "strength to both. Use Load LoRA with its two strengths equal.",
        ),
        (
            "lora_not_found",
            "The library has no LoRA “paper-cut”. Pick another, or add it "
            "in Models › Find.",
        ),
    ],
)
def test_a_lora_refused_is_said_on_its_node(
    core: testing.FakeCore, code: str, detail: str
) -> None:
    core.on(
        "POST",
        _GRAPH,
        lambda _: testing.problem(
            http.HTTPStatus.UNPROCESSABLE_CONTENT, code, detail, node="style"
        ),
    )
    with core.client() as client:
        run, entries = test_runs._run(
            client, test_runs._save(client, _with_loras())
        )

    assert run["state"] == "failed"
    [failed] = [
        e["event"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "failed"
    ]
    assert failed["node"] == "style"
    assert failed["error"] == {"code": code, "detail": detail}
    states = test_runs._nodes(entries)
    assert ("detail", "skipped") in states
    assert ("decode", "skipped") in states


def test_vae_encode_sends_its_picture(core: testing.FakeCore) -> None:
    core.on("POST", _GRAPH, _painter)
    document = _chain()
    document["nodes"]["photo"] = {
        "type": "lab.picture",
        "inputs": {"picture": "0" * 64},
    }
    document["nodes"]["encode"] = {
        "type": "sd.vae_encode",
        "inputs": {
            "pixels": _link("photo", "image"),
            "vae": _link("checkpoint", "vae"),
        },
    }
    document["nodes"]["sampler"]["inputs"]["latent_image"] = _link(
        "encode", "latent"
    )
    document["nodes"]["sampler"]["inputs"]["denoise"] = 0.5
    del document["nodes"]["latent"]
    with core.client() as client:
        data = "data:image/png;base64," + base64.b64encode(_png()).decode()
        uploaded = client.post("/pictures", json={"data": data}).json()
        document["nodes"]["photo"]["inputs"]["picture"] = uploaded["id"]
        run, _ = test_runs._run(client, test_runs._save(client, document))

    assert run["state"] == "done"
    [asked] = test_runs._calls(core, _GRAPH)
    pixels = asked["nodes"]["encode"]["inputs"]["pixels"]
    sent = Image.open(io.BytesIO(base64.b64decode(pixels.split(",")[-1])))
    assert sent.size == (64, 48)


def test_a_folded_node_is_not_a_target(core: testing.FakeCore) -> None:
    with core.client() as client:
        workflow_id = test_runs._save(client, _chain())
        refused = test_runs._post_run(client, workflow_id, to="sampler")

    assert refused.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT
    assert refused.json()["code"] == "not_runnable"


def test_a_workflow_saved_before_is_read_as_made_now(
    core: testing.FakeCore,
) -> None:
    document = {
        "name": "Old",
        "nodes": {
            "photo": {"type": "lab.picture"},
            "keep": {
                "type": "lab.save_image",
                "version": 1,
                "inputs": {"image": _link("photo", "image")},
            },
        },
    }
    with core.client() as client:
        workflow_id = test_runs._save(client, document)
        found = client.get(f"/workflows/{workflow_id}").json()

    assert (
        found["nodes"]["keep"]["version"]
        == workflow.TYPES["lab.save_image"].version
    )
    assert found["nodes"]["keep"]["inputs"] == {
        "images": _link("photo", "image")
    }


def _manager_inputs() -> dict[str, dict[str, dict[str, Any]]]:
    """Each classic node's inputs, as the model manager's schema has them."""
    schemas = json.loads(_MANAGER.read_text())["components"]["schemas"]
    found = {}
    for schema in schemas.values():
        node_type = schema.get("properties", {}).get("type", {}).get("const")
        if node_type and node_type.startswith("sd."):
            inputs = schema["properties"]["inputs"]
            name = (inputs.get("$ref") or inputs["anyOf"][0]["$ref"]).split(
                "/"
            )[-1]
            found[node_type] = schemas[name].get("properties", {})
    return found


def _contract(prop: dict[str, Any]) -> dict[str, Any]:
    """An input's socket and range, from its schema, null left out."""
    kinds = [k for k in prop.get("anyOf", [prop]) if k.get("type") != "null"]
    [kind] = kinds
    most = kind.get("maximum")
    if "exclusiveMaximum" in kind:
        most = kind["exclusiveMaximum"] - 1
    return {
        "socket": prop.get("x-bloom-socket"),
        "minimum": kind.get("minimum"),
        "maximum": most,
        "integer": kind.get("type") == "integer",
        "max_length": kind.get("maxLength"),
    }


def _lab_contract(spec: workflow.InputSpec) -> dict[str, Any]:
    field = spec.field
    number = field is not None and field.kind == "number"
    return {
        "socket": spec.type if spec.type in workflow.HANDLES else None,
        "minimum": field.minimum if number else None,
        "maximum": field.maximum if number else None,
        "integer": bool(field and field.integer),
    }


def test_classic_nodes_match_the_model_managers() -> None:
    manager = _manager_inputs()

    assert set(manager) == {
        t.type for t in workflow.NODE_TYPES if t.type.startswith("sd.")
    }
    for node_type, props in manager.items():
        lab = {each.name: each for each in workflow.TYPES[node_type].inputs}
        assert set(lab) == set(props), node_type
        for name, prop in props.items():
            theirs = _contract(prop)
            length = theirs.pop("max_length")
            # Whatever the Lab sends, the manager takes: a choice is the
            # model's own, a picture is checked by the manager.
            if lab[name].field and lab[name].field.kind != "number":
                theirs |= {"minimum": None, "maximum": None, "integer": False}
            assert _lab_contract(lab[name]) == theirs, (node_type, name)
            if lab[name].type == "text":
                # Text made by a node, such as a Chat's answer, can feed it.
                assert length >= workflow.MAX_MADE_TEXT, (node_type, name)


@pytest.mark.parametrize("node_type", ["sd.sampler", "sd.encode_prompt"])
def test_classic_node_sockets_are_handles(node_type: str) -> None:
    spec = workflow.TYPES[node_type]

    assert spec.folded
    assert all(o.type in workflow.HANDLES for o in spec.outputs)
