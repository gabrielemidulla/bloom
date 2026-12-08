"""Tests of image graphs: ComfyUI's classic nodes folded into one request.

The compiler is pure, so most of these call `lower` and `fold` directly;
property tests run them over random graphs. The endpoint's tests check
that a graph is drawn as the request it folds into would be.
"""

import base64
import io
import math
import pathlib
import random
import struct
import typing
from typing import Any

from fastapi import testclient
import hypothesis
from hypothesis import strategies
from PIL import Image
import pydantic
import pytest

from app import catalog
from app import graph
from app import problems
from app import schemas
from app.engines import sdcpp
from tests import conftest

_IMAGE = catalog.ImageDefaults(
    size=512,
    steps=4,
    max_steps=40,
    max_cfg_scale=8,
    negative_prompt=True,
    samplers=["euler", "euler_a"],
    schedulers=["discrete", "karras"],
    init_image=True,
    strength=0.75,
)
_ROLE = "image.default"


def _picture(width: int, height: int) -> str:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "teal").save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode()


def _link(node: str, output: str) -> dict[str, str]:
    return {"from": node, "output": output}


# Settings of a picture as the Lab's Generate image node takes them.
_ROLES = ("checkpoint", "positive", "negative", "start", "sampler", "decode")


def _chain(
    settings: dict[str, Any], ids: dict[str, str] | None = None
) -> dict[str, Any]:
    """The classic chain that draws what `settings` ask.

    It is the chain "Convert to nodes" makes, its nodes named by `ids`.
    """
    ids = ids or {role: role for role in _ROLES}
    sampler = {
        "model": _link(ids["checkpoint"], "model"),
        "positive": _link(ids["positive"], "conditioning"),
        "negative": _link(ids["negative"], "conditioning"),
        "latent_image": _link(ids["start"], "latent"),
        "seed": settings.get("seed"),
        "steps": settings.get("steps"),
        "cfg": settings.get("cfg_scale"),
        "sampler_name": settings.get("sampler"),
        "scheduler": settings.get("scheduler"),
    }
    if "denoise" in settings:
        sampler["denoise"] = settings["denoise"]
    if "pixels" in settings:
        start = {
            "type": "sd.vae_encode",
            "inputs": {
                "pixels": settings["pixels"],
                "vae": _link(ids["checkpoint"], "vae"),
            },
        }
    else:
        start = {
            "type": "sd.empty_latent",
            "inputs": {
                "width": settings.get("width"),
                "height": settings.get("height"),
            },
        }
    nodes = {
        ids["checkpoint"]: {"type": "sd.load_checkpoint", "inputs": {}},
        ids["positive"]: {
            "type": "sd.encode_prompt",
            "inputs": {
                "clip": _link(ids["checkpoint"], "clip"),
                "text": settings["prompt"],
            },
        },
        ids["negative"]: {
            "type": "sd.encode_prompt",
            "inputs": {
                "clip": _link(ids["checkpoint"], "clip"),
                "text": settings.get("negative_prompt") or "",
            },
        },
        ids["start"]: start,
        ids["sampler"]: {"type": "sd.sampler", "inputs": sampler},
        ids["decode"]: {
            "type": "sd.vae_decode",
            "inputs": {
                "samples": _link(ids["sampler"], "latent"),
                "vae": _link(ids["checkpoint"], "vae"),
            },
        },
    }
    return {"model": _ROLE, "nodes": nodes}


def _generate_image(settings: dict[str, Any]) -> schemas.ImagesIn:
    """The request the Lab's Generate image sends for the same settings."""
    width, height = settings.get("width"), settings.get("height")
    size = f"{width or height}x{height or width}" if width or height else None
    sent = {
        "model": _ROLE,
        "prompt": settings["prompt"],
        "size": size,
        "seed": settings.get("seed"),
        "steps": settings.get("steps"),
        "cfg_scale": settings.get("cfg_scale"),
        "negative_prompt": settings.get("negative_prompt") or None,
        "sampler": settings.get("sampler"),
        "scheduler": settings.get("scheduler"),
    }
    return schemas.ImagesIn(
        **{name: value for name, value in sent.items() if value is not None}
    )


def _compile(body: dict[str, Any]) -> schemas.ImagesIn:
    return graph.fold(
        graph.lower(graph.ImageGraphIn.model_validate(body)),
        _IMAGE,
        name="Painter",
        role=_ROLE,
    )


def _refusal(body: dict[str, Any]) -> problems.Problem:
    with pytest.raises(problems.ProblemError) as caught:
        _compile(body)
    return caught.value.problem


_words = strategies.text(
    strategies.characters(codec="utf-8", exclude_categories=["Cs"]),
    max_size=40,
)
_settings = strategies.fixed_dictionaries(
    {"prompt": _words.filter(str.strip)},
    optional={
        "negative_prompt": _words,
        "width": strategies.integers(16, 4096),
        "height": strategies.integers(16, 4096),
        "seed": strategies.integers(0, 2**31 - 1),
        "steps": strategies.integers(1, 40),
        "cfg_scale": strategies.floats(1, 8),
        "sampler": strategies.sampled_from(["euler", "euler_a"]),
        "scheduler": strategies.sampled_from(["discrete", "karras"]),
    },
)
_ids = strategies.lists(
    strategies.from_regex(r"[a-z][a-z0-9_]{0,10}", fullmatch=True),
    min_size=len(_ROLES),
    max_size=len(_ROLES),
    unique=True,
).map(lambda names: dict(zip(_ROLES, names, strict=True)))


@hypothesis.given(_settings, _ids, strategies.randoms())
def test_a_chain_folds_into_the_request_generate_image_sends(
    settings: dict[str, Any], ids: dict[str, str], order: random.Random
) -> None:
    body = _chain(settings, ids)
    shuffled = list(body["nodes"].items())
    order.shuffle(shuffled)
    body["nodes"] = dict(shuffled)

    assert _compile(body) == _generate_image(settings)


def _float32(number: float) -> float:
    return struct.unpack("f", struct.pack("f", number))[0]


def _comfyui_schedule(steps: int, denoise: float) -> int:
    """The schedule ComfyUI's KSampler runs part of, as it behaves.

    Read from ComfyUI's own sampler, then written here from that
    behaviour: a denoise close enough to 1 (above 0.9999) is the whole
    schedule; below it, the schedule is `steps / denoise` steps truncated
    toward zero, of which the KSampler runs the last `steps`.
    """
    if denoise > 0.9999:
        return steps
    return int(steps / denoise)


def _sd_server_keeps(total: int, strength: float) -> int:
    """The steps sd-server's image templates run of `total`.

    As the DGL at the pin says, `min(floor(steps * strength) + 1, steps)`,
    the strength a float32.
    """
    return min(math.floor(total * _float32(strength)) + 1, total)


@hypothesis.given(
    steps=strategies.integers(1, 20),
    denoise=strategies.floats(0.05, 1),
    width=strategies.integers(16, 1024),
    height=strategies.integers(16, 1024),
)
def test_denoise_runs_its_steps_of_a_longer_schedule_as_in_comfyui(
    steps: int, denoise: float, width: int, height: int
) -> None:
    total = _comfyui_schedule(steps, denoise)
    hypothesis.assume(total <= _IMAGE.max_steps)
    settings = {
        "prompt": "a fox",
        "steps": steps,
        "denoise": denoise,
        "pixels": _picture(width, height),
    }

    request = _compile(_chain(settings))

    assert request.steps == total
    assert request.strength is not None
    assert _sd_server_keeps(total, request.strength) == steps
    assert request.init_image == settings["pixels"]
    assert request.size == "x".join(
        map(str, sdcpp.fit_size(f"{width}x{height}", _IMAGE.size))
    )


@pytest.mark.parametrize(
    ("steps", "denoise", "total"),
    [(20, 0.5, 40), (1, 0.2, 5), (10, 0.3, 33), (7, 0.28, 24), (3, 1, 3)],
)
def test_denoise_keeps_the_steps_comfyui_runs(
    steps: int, denoise: float, total: int
) -> None:
    request = _compile(
        _chain(
            {
                "prompt": "a fox",
                "steps": steps,
                "denoise": denoise,
                "pixels": _picture(64, 64),
            }
        )
    )

    assert request.steps == total
    assert request.strength is not None
    assert _sd_server_keeps(total, request.strength) == steps


def test_a_picture_at_denoise_one_is_drawn_anew_at_its_own_size() -> None:
    settings = {"prompt": "a fox", "pixels": _picture(1024, 512)}

    request = _compile(_chain(settings))

    assert (request.size, request.steps, request.strength) == (
        "720x352",
        4,
        1.0,
    )


def test_a_schedule_too_long_for_the_model_names_the_sampler() -> None:
    settings = {
        "prompt": "a fox",
        "steps": 30,
        "denoise": 0.5,
        "pixels": _picture(64, 64),
    }

    problem = _refusal(_chain(settings))

    assert (problem.code, problem.node) == ("parameter_out_of_range", "sampler")
    assert "schedule of 60" in problem.detail


def _three_samplers() -> dict[str, Any]:
    body = _chain({"prompt": "a fox"})
    for before, sampler in (("sampler", "again"), ("again", "third")):
        body["nodes"][sampler] = {
            "type": "sd.sampler",
            "inputs": {
                **body["nodes"]["sampler"]["inputs"],
                "latent_image": _link(before, "latent"),
            },
        }
    body["nodes"]["decode"]["inputs"]["samples"] = _link("third", "latent")
    return body


def _decoded_straight(body: dict[str, Any]) -> dict[str, Any]:
    body["nodes"]["decode"]["inputs"]["samples"] = _link("start", "latent")
    return body


@pytest.mark.parametrize(
    ("body", "code", "node", "says"),
    [
        (
            _three_samplers(),
            "not_expressible",
            "third",
            "samples a third time what other KSamplers made",
        ),
        (
            _chain({"prompt": "a fox", "denoise": 0.5}),
            "not_expressible",
            "sampler",
            "Set denoise to 1",
        ),
        (
            _decoded_straight(_chain({"prompt": "a fox"})),
            "not_expressible",
            "decode",
            "Put a KSampler between them",
        ),
        (
            _chain({"prompt": "a fox", "pixels": "bm90IGEgcGljdHVyZQ=="}),
            "invalid_image",
            "start",
            "not a base64 PNG",
        ),
        (
            _chain({"prompt": "a fox", "pixels": _picture(100_000, 1)}),
            "invalid_image",
            "start",
            "too long and thin to draw",
        ),
        (
            _chain({"prompt": "a fox", "negative_prompt": "x" * 2001}),
            "invalid_graph",
            "negative",
            "at most 2,000 characters",
        ),
        (
            _chain({"prompt": "   "}),
            "invalid_graph",
            "positive",
            "Write what to draw",
        ),
    ],
)
def test_what_one_request_cannot_say_is_refused_naming_the_node(
    body: dict[str, Any], code: str, node: str, says: str
) -> None:
    problem = _refusal(body)

    assert (problem.code, problem.node) == (code, node)
    assert says in problem.detail


def _rewired(input_name: str, link: dict[str, str]) -> dict[str, Any]:
    body = _chain({"prompt": "a fox"})
    body["nodes"]["sampler"]["inputs"][input_name] = link
    return body


def _two_decodes() -> dict[str, Any]:
    body = _chain({"prompt": "a fox"})
    body["nodes"]["decode_2"] = body["nodes"]["decode"]
    return body


def _no_decode() -> dict[str, Any]:
    body = _chain({"prompt": "a fox"})
    del body["nodes"]["decode"]
    return body


def _loop() -> dict[str, Any]:
    body = _chain({"prompt": "a fox"})
    body["nodes"]["sampler"]["inputs"]["latent_image"] = _link(
        "sampler", "latent"
    )
    return body


@pytest.mark.parametrize(
    ("body", "node", "says"),
    [
        (
            _rewired("positive", _link("gone", "conditioning")),
            "sampler",
            "from “gone”, which is not in the graph",
        ),
        (
            _rewired("positive", _link("positive", "latent")),
            "sampler",
            "which has no such output",
        ),
        (
            _rewired("positive", _link("checkpoint", "clip")),
            "sampler",
            "takes a CONDITIONING as its positive, and “checkpoint” gives a "
            "CLIP",
        ),
        (_two_decodes(), "decode_2", "exactly one VAE Decode (this one has 2)"),
        (_no_decode(), "sampler", "exactly one VAE Decode (this one has 0)"),
        (
            _rewired("latent_image", _link("decode", "image")),
            "sampler",
            "is a VAE Decode: it gives the graph's picture",
        ),
        (_loop(), "sampler", "takes from itself"),
    ],
)
def test_a_broken_graph_is_refused_naming_the_node(
    body: dict[str, Any], node: str, says: str
) -> None:
    problem = _refusal(body)

    assert (problem.code, problem.node) == ("invalid_graph", node)
    assert says in problem.detail


def test_nodes_the_picture_does_not_take_from_are_left_out() -> None:
    body = _chain({"prompt": "a fox", "seed": 3})
    body["nodes"]["unused"] = {
        "type": "sd.encode_prompt",
        "inputs": {"clip": _link("nowhere", "clip"), "text": "never read"},
    }

    assert _compile(body) == _generate_image({"prompt": "a fox", "seed": 3})


# Random graphs from the node grammar: any type, links to any node (some
# missing) and any output, literals in range.
_NAMES = ["a", "b", "c", "d", "e", "f", "g"]
_OUTPUTS = ["model", "clip", "vae", "conditioning", "latent", "image"]
_any_link = strategies.builds(
    _link,
    strategies.sampled_from([*_NAMES, "zz"]),
    strategies.sampled_from(_OUTPUTS),
)
_any_node = strategies.one_of(
    strategies.just({"type": "sd.load_checkpoint", "inputs": {}}),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.encode_prompt"),
            "inputs": strategies.fixed_dictionaries(
                {"clip": _any_link, "text": _words}
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.empty_latent"),
            "inputs": strategies.fixed_dictionaries(
                {},
                optional={
                    "width": strategies.integers(16, 4096),
                    "height": strategies.integers(16, 4096),
                },
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.sampler"),
            "inputs": strategies.fixed_dictionaries(
                {
                    "model": _any_link,
                    "positive": _any_link,
                    "negative": _any_link,
                    "latent_image": _any_link,
                },
                optional={
                    "seed": strategies.integers(0, 2**31 - 1),
                    "steps": strategies.integers(1, 100),
                    "cfg": strategies.floats(1, 30),
                    "denoise": strategies.floats(0.01, 1),
                },
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.vae_encode"),
            "inputs": strategies.fixed_dictionaries(
                {
                    "pixels": strategies.sampled_from(
                        [
                            _picture(32, 48),
                            _picture(100_000, 1),
                            "bm90IGEgcGljdHVyZQ==",
                        ]
                    ),
                    "vae": _any_link,
                }
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.vae_decode"),
            "inputs": strategies.fixed_dictionaries(
                {"samples": _any_link, "vae": _any_link}
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.vae_encode_inpaint"),
            "inputs": strategies.fixed_dictionaries(
                {
                    "pixels": strategies.just(_picture(32, 48)),
                    "vae": _any_link,
                    "mask": strategies.sampled_from(
                        [_picture(8, 8), "bm90IGEgcGljdHVyZQ=="]
                    ),
                    "grow_mask_by": strategies.integers(0, 64),
                }
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.set_latent_noise_mask"),
            "inputs": strategies.fixed_dictionaries(
                {"samples": _any_link, "mask": strategies.just(_picture(8, 8))}
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.latent_upscale"),
            "inputs": strategies.fixed_dictionaries(
                {
                    "samples": _any_link,
                    "upscale_method": strategies.sampled_from(
                        ["nearest-exact", "bilinear", "area"]
                    ),
                    "width": strategies.integers(0, 16384),
                    "height": strategies.integers(0, 16384),
                    "crop": strategies.sampled_from(["disabled", "center"]),
                }
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.latent_upscale_by"),
            "inputs": strategies.fixed_dictionaries(
                {"samples": _any_link, "scale_by": strategies.floats(0.01, 8)}
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.clip_set_last_layer"),
            "inputs": strategies.fixed_dictionaries(
                {
                    "clip": _any_link,
                    "stop_at_clip_layer": strategies.integers(-24, -1),
                }
            ),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.sampled_from(
                [
                    "sd.model_sampling_sd3",
                    "sd.model_sampling_auraflow",
                    "sd.model_sampling_flux",
                ]
            ),
            "inputs": strategies.fixed_dictionaries({"model": _any_link}),
        }
    ),
    strategies.fixed_dictionaries(
        {
            "type": strategies.just("sd.flux_guidance"),
            "inputs": strategies.fixed_dictionaries(
                {
                    "conditioning": _any_link,
                    "guidance": strategies.floats(0, 100),
                }
            ),
        }
    ),
)
_CHAIN_IDS = dict(zip(_ROLES, _NAMES, strict=False))


@strategies.composite
def _rewired_chain(draw: strategies.DrawFn) -> dict[str, Any]:
    """A chain with a link or two moved, a node added or one replaced."""
    pixels = strategies.sampled_from([_picture(32, 48), _picture(100_000, 1)])
    settings = draw(
        _settings.map(lambda s: s | {"denoise": 0.5})
        | _settings.flatmap(
            lambda s: pixels.map(lambda p: s | {"pixels": p, "denoise": 0.5})
        )
        | _settings
    )
    nodes = _chain(settings, _CHAIN_IDS)["nodes"]
    for _ in range(draw(strategies.integers(0, 2))):
        node = draw(strategies.sampled_from(sorted(nodes)))
        linked = [
            name
            for name, value in nodes[node]["inputs"].items()
            if isinstance(value, dict)
        ]
        if linked:
            name = draw(strategies.sampled_from(linked))
            nodes[node]["inputs"][name] = draw(_any_link)
    if draw(strategies.booleans()):
        nodes[draw(strategies.sampled_from(_NAMES))] = draw(_any_node)
    return nodes


_any_graph = (
    strategies.dictionaries(
        strategies.sampled_from(_NAMES), _any_node, min_size=1
    )
    | _rewired_chain()
)
_REFUSALS = {
    "invalid_graph",
    "not_expressible",
    "invalid_image",
    "parameter_out_of_range",
}


def _outcome(nodes: dict[str, Any]) -> schemas.ImagesIn | problems.Problem:
    try:
        return _compile({"model": _ROLE, "nodes": nodes})
    except problems.ProblemError as error:
        return error.problem


def _renamed(nodes: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    def rename(value: Any) -> Any:  # noqa: ANN401
        if isinstance(value, dict) and set(value) == {"from", "output"}:
            return {**value, "from": names.get(value["from"], value["from"])}
        return value

    return {
        names[node]: {
            **each,
            "inputs": {k: rename(v) for k, v in each["inputs"].items()},
        }
        for node, each in reversed(nodes.items())
    }


@hypothesis.settings(max_examples=400)
@hypothesis.given(_any_graph, strategies.permutations(_NAMES))
def test_lowering_any_graph_is_total_deterministic_and_blind_to_ids(
    nodes: dict[str, Any], permuted: list[str]
) -> None:
    outcome = _outcome(nodes)

    assert outcome == _outcome(nodes)
    if isinstance(outcome, schemas.ImagesIn):
        hypothesis.event("folded")
    else:
        hypothesis.event(outcome.code)
        assert outcome.code in _REFUSALS
        assert outcome.node in nodes
    names = dict(zip(_NAMES, [f"n_{name}" for name in permuted], strict=True))
    renamed = _outcome(_renamed(nodes, names))
    if isinstance(outcome, schemas.ImagesIn):
        assert renamed == outcome
    else:
        assert isinstance(renamed, problems.Problem)
        assert renamed.code == outcome.code
        one_decode = [e["type"] for e in nodes.values()].count("sd.vae_decode")
        if one_decode == 1:
            assert renamed.node == names[outcome.node or ""]


def test_the_schema_refuses_a_node_it_does_not_know() -> None:
    body = _chain({"prompt": "a fox"})
    body["nodes"]["lora"] = {"type": "sd.load_lora", "inputs": {}}

    with pytest.raises(pydantic.ValidationError):
        graph.ImageGraphIn.model_validate(body)


def test_every_link_input_says_its_socket_in_the_schema() -> None:
    schema = graph.ImageGraphIn.model_json_schema()["$defs"]

    assert schema["SamplerInputs"]["properties"]["positive"][
        "x-bloom-socket"
    ] == ("conditioning")
    assert "x-bloom-socket" not in schema["SamplerInputs"]["properties"]["seed"]


# The reference documents each node as the schema has it.
_REFERENCE = (
    pathlib.Path(__file__).parents[3]
    / "apps/docs/content/docs/reference/model-manager-api.mdx"
)


def _table() -> str:
    def names(items: list[str]) -> str:
        return ", ".join(f"`{name}`" for name in items)

    rows = ["| Type | Title | Inputs | Outputs |", "| --- | --- | --- | --- |"]
    for node in typing.get_args(typing.get_args(graph.Node)[0]):
        [node_type] = typing.get_args(node.model_fields["type"].annotation)
        inputs = node.model_fields["inputs"].annotation
        cells = [
            f"`{node_type}`",
            node.title,
            names(list(inputs.model_fields)),
            names(list(node.outputs)),
        ]
        rows.append("|" + "".join(f" {c} |" if c else " |" for c in cells))
    return "\n".join(rows)


def test_the_reference_lists_every_node_as_it_is() -> None:
    assert _table() in _REFERENCE.read_text()


# The endpoint.


def _bind(client: testclient.TestClient) -> None:
    assert conftest.download(client, "painter-q4")["status"] == "completed"
    client.put("/roles/image.default", json={"variant": "painter-q4"})


def test_a_graph_is_drawn_as_the_request_it_folds_into(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client)
    settings = {
        "prompt": "a fox",
        "negative_prompt": "blur",
        "seed": 7,
        "steps": 2,
        "cfg_scale": 3,
        "width": 1024,
        "height": 512,
        "sampler": "euler_a",
    }

    drawn = client.post("/v1/images/graph", json=_chain(settings))
    asked = client.post(
        "/v1/images/generations",
        json=_generate_image(settings).model_dump(exclude_none=True),
    )

    assert drawn.status_code == 200
    assert engine.generations[0] == engine.generations[1]
    assert {**drawn.json(), "created": 0} == {**asked.json(), "created": 0}


def test_a_graph_reserves_memory_as_its_request_does(
    client: testclient.TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind(client)
    priced = []
    price = sdcpp.for_references

    def for_references(spec: Any, memory: Any, count: int) -> Any:  # noqa: ANN401
        priced.append((spec, memory, count))
        return price(spec, memory, count)

    monkeypatch.setattr(sdcpp, "for_references", for_references)
    settings = {"prompt": "a fox", "seed": 7}

    client.post("/v1/images/graph", json=_chain(settings))
    client.post(
        "/v1/images/generations",
        json=_generate_image(settings).model_dump(exclude_none=True),
    )

    assert len(priced) == 2
    assert priced[0] == priced[1]


def test_a_graph_names_no_model_to_those_who_may_not_see_it(
    client: testclient.TestClient,
) -> None:
    assert conftest.download(client, "tiny-q8")["status"] == "completed"
    client.put("/roles/chat.default", json={"variant": "tiny-q8"})
    _bind(client)
    client.post(
        "/v1/chat/completions",
        json={
            "model": "chat.default",
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )

    response = client.post(
        "/v1/images/graph",
        json=_chain({"prompt": "a fox"}),
        headers={"X-Bloom-Unnamed": "true"},
    )

    assert response.json()["notes"][0]["message"] == (
        "Runs in 5.9 GB of the 6.3 GB it wants on the GPU, next to other "
        "models, so it is slower."
    )


def test_both_routes_take_the_same_longest_prompt(
    client: testclient.TestClient,
) -> None:
    _bind(client)
    longest = "a" * schemas.PROMPT_LENGTH

    for prompt, status in ((longest, 200), (longest + "a", 422)):
        graph_ = client.post(
            "/v1/images/graph", json=_chain({"prompt": prompt})
        )
        plain = client.post(
            "/v1/images/generations",
            json={"model": "image.default", "prompt": prompt},
        )
        assert [graph_.status_code, plain.status_code] == [status, status]


@hypothesis.settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[hypothesis.HealthCheck.function_scoped_fixture],
)
@hypothesis.given(_any_graph)
def test_any_graph_is_drawn_or_refused_never_a_failure(
    client: testclient.TestClient, nodes: dict[str, Any]
) -> None:
    _bind(client)

    response = client.post(
        "/v1/images/graph", json={"model": _ROLE, "nodes": nodes}
    )

    assert response.status_code in {200, 400, 422}, response.text
    if response.status_code != 200:
        assert response.headers["content-type"] == problems.MEDIA_TYPE


def test_a_graph_streams_as_images_do(client: testclient.TestClient) -> None:
    _bind(client)

    with client.stream(
        "POST",
        "/v1/images/graph",
        json={**_chain({"prompt": "a fox", "seed": 1}), "stream": True},
    ) as response:
        kinds = [line for line in response.iter_lines() if line]

    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"image_generation.completed"' in kinds[-1]


def test_a_graph_streams_previews_when_asked(
    client: testclient.TestClient,
) -> None:
    _bind(client)
    body = {**_chain({"prompt": "a fox"}), "stream": True, "previews": True}

    with client.stream("POST", "/v1/images/graph", json=body) as response:
        kinds = [line for line in response.iter_lines() if line]

    assert any('"image_generation.preview"' in line for line in kinds)


def test_a_graph_refused_names_its_node_before_anything_loads(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client)

    response = client.post("/v1/images/graph", json=_three_samplers())

    assert response.status_code == 400
    assert response.headers["content-type"] == problems.MEDIA_TYPE
    assert (response.json()["code"], response.json()["node"]) == (
        "not_expressible",
        "third",
    )
    assert engine.generations == []


@pytest.mark.parametrize(
    ("settings", "code", "node"),
    [
        ({"sampler": "lcm"}, "feature_unsupported", "sampler"),
        ({"steps": 99}, "parameter_out_of_range", "sampler"),
        (
            {"negative_prompt": "blur", "cfg_scale": 1},
            "negative_prompt_unused",
            "negative",
        ),
        ({"cfg_scale": 9}, "parameter_out_of_range", "sampler"),
        ({"scheduler": "nonesuch"}, "feature_unsupported", "sampler"),
        ({"pixels": "bm90IGEgcGljdHVyZQ=="}, "invalid_image", "start"),
    ],
)
def test_a_graph_the_model_cannot_take_is_refused_on_its_node(
    client: testclient.TestClient,
    settings: dict[str, Any],
    code: str,
    node: str,
) -> None:
    _bind(client)

    response = client.post(
        "/v1/images/graph", json=_chain({"prompt": "a fox", **settings})
    )

    assert response.status_code == 400
    assert (response.json()["code"], response.json()["node"]) == (code, node)


def test_a_graph_of_unknown_nodes_fails_validation(
    client: testclient.TestClient,
) -> None:
    _bind(client)
    body = _chain({"prompt": "a fox"})
    body["nodes"]["sampler"]["inputs"]["lora"] = "nope"

    response = client.post("/v1/images/graph", json=body)

    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"
    assert response.json()["node"] == "sampler"


# LoRAs a graph may name, and the parts of a model each changes.
_COVERS = {
    "detail": ("model", "text_encoder"),
    "style": ("model",),
}


def _with_loras(*loras: dict[str, Any]) -> dict[str, Any]:
    """The classic chain with Load LoRA nodes after its checkpoint.

    Each LoRA is its node's `type` and inputs; they chain in order.
    """
    body = _chain({"prompt": "a fox", "negative_prompt": "blur"})
    nodes = body["nodes"]
    model, clip = _link("checkpoint", "model"), _link("checkpoint", "clip")
    for index, given in enumerate(loras):
        node = f"lora{index}"
        inputs = {key: value for key, value in given.items() if key != "type"}
        inputs["model"] = model
        if given["type"] == "sd.load_lora":
            inputs["clip"] = clip
            clip = _link(node, "clip")
        nodes[node] = {"type": given["type"], "inputs": inputs}
        model = _link(node, "model")
    nodes["sampler"]["inputs"]["model"] = model
    nodes["positive"]["inputs"]["clip"] = clip
    nodes["negative"]["inputs"]["clip"] = clip
    return body


def _fold_loras(body: dict[str, Any]) -> schemas.ImagesIn:
    return graph.fold(
        graph.lower(graph.ImageGraphIn.model_validate(body)),
        _IMAGE,
        name="Painter",
        role=_ROLE,
        covers=_COVERS,
    )


def _lora_refusal(body: dict[str, Any]) -> problems.Problem:
    with pytest.raises(problems.ProblemError) as caught:
        _fold_loras(body)
    return caught.value.problem


def _strengths(body: dict[str, Any]) -> list[tuple[str, float]]:
    return [(lora.id, lora.strength) for lora in _fold_loras(body).loras]


def test_a_chain_of_loras_folds_into_the_request_in_order() -> None:
    body = _with_loras(
        {
            "type": "sd.load_lora",
            "lora_name": "detail",
            "strength_model": 0.6,
            "strength_clip": 0.6,
        },
        {
            "type": "sd.load_lora_model_only",
            "lora_name": "style",
            "strength_model": 1.2,
        },
    )

    assert _strengths(body) == [("detail", 0.6), ("style", 1.2)]


def test_a_lora_met_twice_adds_its_strengths() -> None:
    once = {"type": "sd.load_lora_model_only", "lora_name": "style"}

    body = _with_loras(
        {**once, "strength_model": 0.5}, {**once, "strength_model": 0.25}
    )

    assert _strengths(body) == [("style", 0.75)]


def test_the_clip_strength_of_a_lora_for_the_model_alone_does_nothing() -> None:
    body = _with_loras(
        {
            "type": "sd.load_lora",
            "lora_name": "style",
            "strength_model": 1,
            "strength_clip": 0.2,
        }
    )

    assert _strengths(body) == [("style", 1)]


@pytest.mark.parametrize(
    "lora",
    [
        {
            "type": "sd.load_lora",
            "lora_name": "detail",
            "strength_model": 1,
            "strength_clip": 0.5,
        },
        # It changes the text encoder too, which this node leaves alone.
        {"type": "sd.load_lora_model_only", "lora_name": "detail"},
    ],
)
def test_a_lora_at_two_strengths_is_not_expressible(
    lora: dict[str, Any],
) -> None:
    found = _lora_refusal(_with_loras(lora))

    assert (found.code, found.node) == ("not_expressible", "lora0")
    assert "two strengths equal" in found.detail


def test_a_lora_not_in_the_library_is_refused_on_its_node() -> None:
    found = _lora_refusal(
        _with_loras({"type": "sd.load_lora_model_only", "lora_name": "gone"})
    )

    assert (found.code, found.node) == ("lora_not_found", "lora0")


def test_a_lora_name_is_never_a_path() -> None:
    body = _with_loras(
        {"type": "sd.load_lora_model_only", "lora_name": "../../x.pt"}
    )

    with pytest.raises(pydantic.ValidationError):
        graph.ImageGraphIn.model_validate(body)


def test_prompts_through_different_loras_are_not_expressible() -> None:
    body = _with_loras({"type": "sd.load_lora", "lora_name": "detail"})
    body["nodes"]["negative"]["inputs"]["clip"] = _link("checkpoint", "clip")

    found = _lora_refusal(body)

    assert (found.code, found.node) == ("not_expressible", "lora0")


def test_strengths_that_add_up_past_the_engines_are_refused() -> None:
    once = {"type": "sd.load_lora_model_only", "lora_name": "style"}

    found = _lora_refusal(
        _with_loras(
            {**once, "strength_model": 60}, {**once, "strength_model": 60}
        )
    )

    assert (found.code, found.node) == ("not_expressible", "lora0")
    assert "at 120 in all" in found.detail


def test_more_loras_than_the_engine_takes_are_refused_on_the_ninth() -> None:
    names = [f"style{index}" for index in range(9)]
    body = _with_loras(
        *(
            {"type": "sd.load_lora_model_only", "lora_name": name}
            for name in names
        )
    )

    with pytest.raises(problems.ProblemError) as caught:
        graph.fold(
            graph.lower(graph.ImageGraphIn.model_validate(body)),
            _IMAGE,
            name="Painter",
            role=_ROLE,
            covers=dict.fromkeys(names, ("model",)),
        )

    found = caught.value.problem
    assert (found.code, found.node) == ("not_expressible", "lora8")
    assert "at most 8" in found.detail
