"""Tests of runs: order, the cache, run to here, failures, cancel, events."""

import asyncio
import base64
from collections.abc import AsyncIterator
import datetime
import http
import io
import json
import os
import sqlite3
import threading
import time
from typing import Any

import bloom_sdk
from bloom_sdk import testing
from fastapi import testclient
import httpx
from PIL import Image

_CHAT = "/inference/v1/chat/completions"
_GENERATE = "/inference/v1/images/generations"
_ENDED = ("done", "failed", "cancelled", "interrupted")
_PART = 0.4
_STRENGTH = 0.5


def _link(node: str, output: str) -> dict[str, str]:
    return {"from": node, "output": output}


def _png(width: int = 96, height: int = 64, colour: str = "teal") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(out, format="PNG")
    return out.getvalue()


def _painter(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    seed = body.get("seed", 42)
    return testing.image_reply(_png(colour=f"#{seed % 256:02x}4060"), seed=seed)


def _writer(_: httpx.Request) -> httpx.Response:
    return testing.chat_stream_reply(["A red fox ", "in deep snow"])


def _calls(core: testing.FakeCore, path: str) -> list[dict[str, Any]]:
    return [
        json.loads(r.content)
        for r in core.requests
        if r.url.path == f"/api/v1{path}"
    ]


_PROMPT_WRITER = {
    "name": "Prompt writer",
    "nodes": {
        "idea": {"type": "lab.text", "inputs": {"text": "a fox"}},
        "writer": {
            "type": "model.chat",
            "inputs": {
                "prompt": _link("idea", "text"),
                "instructions": "Write an image prompt.",
            },
        },
        "draw": {
            "type": "model.generate_image",
            "inputs": {"prompt": _link("writer", "text"), "seed": 7},
        },
        "keep": {
            "type": "lab.save_image",
            "inputs": {"image": _link("draw", "image")},
        },
    },
}


def _save(client: testclient.TestClient, document: dict) -> str:
    made = client.post("/workflows", json=document)
    assert made.status_code == http.HTTPStatus.CREATED, made.text
    return made.json()["id"]


def _start(client: testclient.TestClient, workflow_id: str, **body: Any) -> str:
    started = client.post(f"/workflows/{workflow_id}/runs", json=body)
    assert started.status_code == http.HTTPStatus.ACCEPTED, started.text
    return started.json()["id"]


def _settled(client: testclient.TestClient, run_id: str) -> dict:
    for _ in range(500):
        run = client.get(f"/runs/{run_id}").json()
        if run["state"] in _ENDED:
            return run
        time.sleep(0.01)
    raise AssertionError(f"Run {run_id} is still {run['state']}.")


def _entries(lines: Any) -> list[dict]:
    """Reads server-sent events into entries, with their ids."""
    found, data, event_id = [], [], None
    for line in lines:
        if line.startswith("data:"):
            data.append(line[5:].strip())
        elif line.startswith("id:"):
            event_id = line[3:].strip()
        elif not line and data:
            found.append({**json.loads("".join(data)), "_id": event_id})
            data, event_id = [], None
    return found


def _events(client: testclient.TestClient, run_id: str, after: int = 0) -> list:
    """A run's events, once it has ended (the stream then ends)."""
    response = client.get(f"/runs/{run_id}/events", params={"after": after})
    assert response.headers["content-type"].startswith("text/event-stream")
    return _entries(response.text.splitlines())


def _nodes(entries: list[dict]) -> list[tuple[str, str]]:
    return [
        (e["event"]["node"], e["event"]["state"])
        for e in entries
        if e["event"]["type"] == "node"
    ]


def _done(entries: list[dict]) -> dict[str, dict]:
    """What each node that ran made."""
    return {
        e["event"]["node"]: e["event"]["outputs"]
        for e in entries
        if e["event"]["type"] == "node" and e["event"]["state"] == "done"
    }


def _run(
    client: testclient.TestClient, workflow_id: str, **body: Any
) -> tuple[dict, list[dict]]:
    run_id = _start(client, workflow_id, **body)
    return _settled(client, run_id), _events(client, run_id)


def test_a_workflow_runs_in_order(core: testing.FakeCore) -> None:
    core.on("POST", _CHAT, _writer)
    core.on("POST", _GENERATE, _painter)
    with core.client() as client:
        workflow_id = _save(client, _PROMPT_WRITER)
        run, entries = _run(client, workflow_id)
        found = client.get(f"/workflows/{workflow_id}").json()
        gallery = client.get("/gallery").json()

    assert run["state"] == "done"
    assert run["target"] is None
    assert [
        e["event"]["state"] for e in entries if e["event"]["type"] == "run"
    ] == [
        "queued",
        "running",
        "done",
    ]
    assert _nodes(entries) == [
        ("idea", "running"),
        ("idea", "done"),
        ("writer", "running"),
        ("writer", "done"),
        ("draw", "running"),
        ("draw", "done"),
        ("keep", "running"),
        ("keep", "done"),
    ]
    assert [e["seq"] for e in entries] == list(range(1, len(entries) + 1))
    assert all(e["_id"] == str(e["seq"]) for e in entries)
    outputs = _done(entries)
    assert outputs["writer"] == {
        "text": {"type": "text", "value": "A red fox in deep snow"}
    }
    picture = outputs["draw"]["image"]
    assert (picture["width"], picture["height"]) == (96, 64)
    assert outputs["draw"]["seed"] == {"type": "number", "value": 7}
    [asked] = _calls(core, _CHAT)
    assert asked["messages"] == [
        {"role": "system", "content": "Write an image prompt."},
        {"role": "user", "content": "a fox"},
    ]
    assert asked["thinking"] is False
    [drawn] = _calls(core, _GENERATE)
    assert drawn["prompt"] == "A red fox in deep snow"
    assert (drawn["seed"], drawn["size"]) == (7, "auto")
    assert found["last_run"]["id"] == run["id"]
    assert [g["picture"]["id"] for g in gallery] == [picture["id"]]
    assert gallery[0]["workflow_id"] == workflow_id


def test_a_run_again_reuses_what_did_not_change(core: testing.FakeCore) -> None:
    core.on("POST", _CHAT, _writer)
    core.on("POST", _GENERATE, _painter)
    with core.client() as client:
        workflow_id = _save(client, _PROMPT_WRITER)
        _, first = _run(client, workflow_id)
        _, again = _run(client, workflow_id)
        changed = json.loads(json.dumps(_PROMPT_WRITER))
        changed["nodes"]["draw"]["inputs"]["seed"] = 8
        client.put(f"/workflows/{workflow_id}", json=changed)
        _, reseeded = _run(client, workflow_id)

    assert _nodes(again) == [
        ("idea", "running"),
        ("idea", "done"),
        ("writer", "cached"),
        ("draw", "cached"),
        ("keep", "running"),
        ("keep", "done"),
    ]
    first_picture = next(
        e["event"]["outputs"]
        for e in first
        if e["event"].get("node") == "draw" and e["event"]["state"] == "done"
    )
    cached_picture = next(
        e["event"]["outputs"]
        for e in again
        if e["event"]["state"] == "cached" and e["event"]["node"] == "draw"
    )
    assert cached_picture == first_picture
    # Only the picture changed: the text the chat wrote is reused.
    assert ("writer", "cached") in _nodes(reseeded)
    assert ("draw", "done") in _nodes(reseeded)
    assert [len(_calls(core, path)) for path in (_CHAT, _GENERATE)] == [1, 2]


def test_a_picture_without_a_seed_is_drawn_each_run(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GENERATE, _painter)
    document = {
        "name": "Fresh",
        "nodes": {
            "draw": {"type": "model.generate_image", "inputs": {"prompt": "x"}}
        },
    }
    with core.client() as client:
        workflow_id = _save(client, document)
        _run(client, workflow_id)
        _, again = _run(client, workflow_id)

    assert ("draw", "done") in _nodes(again)
    assert ["seed" in call for call in _calls(core, _GENERATE)] == [False] * 2


def test_a_seed_left_empty_is_drawn_and_shown(core: testing.FakeCore) -> None:
    core.on("POST", _GENERATE, _painter)
    document = {
        "name": "Seeded",
        "nodes": {
            "seed": {"type": "lab.seed"},
            "draw": {
                "type": "model.generate_image",
                "inputs": {"prompt": "x", "seed": _link("seed", "seed")},
            },
        },
    }
    with core.client() as client:
        workflow_id = _save(client, document)
        _, first = _run(client, workflow_id)
        _, second = _run(client, workflow_id)

    def seed(entries: list[dict]) -> float:
        return _done(entries)["seed"]["seed"]["value"]

    assert seed(first) != seed(second)
    assert [c["seed"] for c in _calls(core, _GENERATE)] == [
        seed(first),
        seed(second),
    ]


def test_a_new_model_draws_again(core: testing.FakeCore) -> None:
    core.on("POST", _GENERATE, _painter)
    image = {"model": "sdxs-512", "model_name": "SDXS", "size": 512, "steps": 1}
    core.images["painter"] = {**image, "variant": "sdxs-512"}
    document = {
        "name": "Same seed",
        "nodes": {
            "draw": {
                "type": "model.generate_image",
                "inputs": {"prompt": "x", "seed": 1},
            }
        },
    }
    with core.client() as client:
        workflow_id = _save(client, document)
        _run(client, workflow_id)
        core.images["painter"] = {**image, "variant": "flux.2-klein-4b-q4_0"}
        _, entries = _run(client, workflow_id)

    assert _nodes(entries) == [("draw", "running"), ("draw", "done")]


def test_run_to_here_runs_only_what_it_needs(core: testing.FakeCore) -> None:
    core.on("POST", _CHAT, _writer)
    core.on("POST", _GENERATE, _painter)
    with core.client() as client:
        workflow_id = _save(client, _PROMPT_WRITER)
        run, entries = _run(client, workflow_id, to="writer")
        unknown = client.post(
            f"/workflows/{workflow_id}/runs", json={"to": "nope"}
        )

    assert run["target"] == "writer"
    assert run["state"] == "done"
    assert _nodes(entries) == [
        ("idea", "running"),
        ("idea", "done"),
        ("writer", "running"),
        ("writer", "done"),
    ]
    assert _calls(core, _GENERATE) == []
    assert unknown.status_code == http.HTTPStatus.NOT_FOUND
    assert unknown.json()["code"] == "node_not_found"


def test_a_run_needs_every_input(core: testing.FakeCore) -> None:
    document = {
        "name": "Unfinished",
        "nodes": {
            "idea": {"type": "lab.text", "inputs": {"text": "x"}},
            "draw": {"type": "model.generate_image"},
        },
    }
    with core.client() as client:
        workflow_id = _save(client, document)
        refused = client.post(f"/workflows/{workflow_id}/runs", json={})
        # The node that misses one is not needed to get here.
        to_idea = client.post(
            f"/workflows/{workflow_id}/runs", json={"to": "idea"}
        )

    assert refused.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT
    assert refused.json()["detail"] == (
        "The workflow is not ready to run. “Generate image” needs its prompt."
    )
    assert refused.json()["errors"] == [
        {
            "node": "draw",
            "input": "prompt",
            "code": "missing_input",
            "detail": "“Generate image” needs its prompt.",
        }
    ]
    assert to_idea.status_code == http.HTTPStatus.ACCEPTED


def test_a_failing_node_skips_what_it_feeds(core: testing.FakeCore) -> None:
    core.on(
        "POST",
        _GENERATE,
        lambda _: testing.problem(
            http.HTTPStatus.UNPROCESSABLE_CONTENT,
            "feature_unsupported",
            "SDXS 512 does not take a starting picture.",
        ),
    )
    document = {
        "name": "Half fails",
        "nodes": {
            "draw": {
                "type": "model.generate_image",
                "inputs": {"prompt": "x", "seed": 1},
            },
            "keep": {
                "type": "lab.save_image",
                "inputs": {"image": _link("draw", "image")},
            },
            "note": {"type": "lab.text", "inputs": {"text": "still here"}},
        },
    }
    with core.client() as client:
        workflow_id = _save(client, document)
        run, entries = _run(client, workflow_id)
        listed = client.get("/workflows").json()

    assert run["state"] == "failed"
    assert _nodes(entries) == [
        ("draw", "running"),
        ("draw", "failed"),
        ("keep", "skipped"),
        ("note", "running"),
        ("note", "done"),
    ]
    failed = next(
        e["event"] for e in entries if e["event"].get("state") == "failed"
    )
    assert failed["error"] == {
        "code": "feature_unsupported",
        "detail": "SDXS 512 does not take a starting picture.",
    }
    assert listed[0]["state"] == "failed"


def test_an_unexpected_failure_says_so(core: testing.FakeCore) -> None:
    def broken(_: httpx.Request) -> httpx.Response:
        return testing.image_reply(b"not a png")

    core.on("POST", _GENERATE, broken)
    document = {
        "name": "Broken",
        "nodes": {
            "draw": {"type": "model.generate_image", "inputs": {"prompt": "x"}}
        },
    }
    with core.client() as client:
        _, entries = _run(client, _save(client, document))

    failed = next(
        e["event"] for e in entries if e["event"].get("state") == "failed"
    )
    assert failed["error"]["code"] == "invalid_image"


def test_cancel_stops_the_node_at_work(core: testing.FakeCore) -> None:
    drawing, stopped = threading.Event(), threading.Event()

    async def endless(_: httpx.Request) -> httpx.Response:
        drawing.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        raise AssertionError

    core.on("POST", _GENERATE, endless)
    with core.client() as client:
        workflow_id = _save(
            client,
            _PROMPT_WRITER
            | {
                "nodes": {
                    "draw": {
                        "type": "model.generate_image",
                        "inputs": {"prompt": "x"},
                    },
                }
            },
        )
        run_id = _start(client, workflow_id)
        assert drawing.wait(5), "The picture was never drawn."
        cancelled = client.post(f"/runs/{run_id}/cancel")
        entries = _events(client, run_id)
        again = client.post(f"/runs/{run_id}/cancel")

    assert cancelled.json()["state"] == "cancelled"
    assert cancelled.json()["ended_at"] is not None
    assert stopped.is_set()
    assert _nodes(entries) == [("draw", "running"), ("draw", "cancelled")]
    assert entries[-1]["event"] == {
        "type": "run",
        "state": "cancelled",
        "error": None,
    }
    assert again.json()["state"] == "cancelled"


def test_a_page_reattaches_to_a_run_at_work(core: testing.FakeCore) -> None:
    release = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        progress = {"type": "image_generation.progress", "progress": _PART}

        async def chunks() -> AsyncIterator[bytes]:
            yield f"data: {json.dumps(progress)}\n\n".encode()
            await asyncio.to_thread(release.wait, 5)
            yield _painter(request).content

        return httpx.Response(
            200, content=chunks(), headers={"content-type": "text/event-stream"}
        )

    core.on("POST", _GENERATE, slow)
    document = {
        "name": "Slow",
        "nodes": {
            "draw": {"type": "model.generate_image", "inputs": {"prompt": "x"}},
        },
    }
    with core.client() as client:
        run_id = _start(client, _save(client, document))
        # The first page sees the node start, then goes away.
        with client.stream("GET", f"/runs/{run_id}/events") as first:
            seen: list[str] = []
            for line in first.iter_lines():
                seen.append(line)
                if (
                    '"state":"running","progress":null' in line.replace(" ", "")
                    and '"node"' in line
                ):
                    break
        last = max(e["seq"] for e in _entries([*seen, ""]))
        # Another page joins after it: the progress so far, then the rest.
        with client.stream(
            "GET",
            f"/runs/{run_id}/events",
            headers={"Last-Event-ID": str(last)},
        ) as second:
            joined: list[str] = []
            for line in second.iter_lines():
                joined.append(line)
                if '"live":true' in line.replace(" ", ""):
                    release.set()
            rest = _entries(joined)

    told = rest[0]
    assert (told["live"], told["_id"], told["event"]["progress"]) == (
        True,
        None,
        _PART,
    )
    saved = [e for e in rest if not e["live"]]
    assert all(e["seq"] > last for e in saved)
    assert [(e["event"]["type"], e["event"]["state"]) for e in saved] == [
        ("node", "done"),
        ("run", "done"),
    ]


def test_one_run_works_per_person(core: testing.FakeCore) -> None:
    release = threading.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.to_thread(release.wait, 5)
        return _painter(request)

    core.on("POST", _GENERATE, slow)
    document = {
        "name": "Queue",
        "nodes": {
            "draw": {"type": "model.generate_image", "inputs": {"prompt": "x"}}
        },
    }
    with core.client() as client:
        workflow_id = _save(client, document)
        runs = [_start(client, workflow_id) for _ in range(4)]
        refused = client.post(f"/workflows/{workflow_id}/runs", json={})
        states = [client.get(f"/runs/{r}").json()["state"] for r in runs]
        release.set()
        ended = [_settled(client, r)["state"] for r in runs]

    assert states == ["running", "queued", "queued", "queued"]
    assert refused.status_code == http.HTTPStatus.TOO_MANY_REQUESTS
    assert refused.json()["code"] == "too_many_waiting"
    assert ended == ["done"] * 4


def test_the_module_stays_up_while_a_run_works(core: testing.FakeCore) -> None:
    release = threading.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.to_thread(release.wait, 5)
        return _painter(request)

    core.on("POST", _GENERATE, slow)
    document = {
        "name": "Busy",
        "nodes": {
            "draw": {"type": "model.generate_image", "inputs": {"prompt": "x"}}
        },
    }
    with core.client() as client:
        run_id = _start(client, _save(client, document))
        for _ in range(200):
            if any(r.url.path == "/api/v1/module/busy" for r in core.requests):
                break
            time.sleep(0.01)
        else:
            raise AssertionError("Nothing kept the module up while it ran.")
        release.set()
        _settled(client, run_id)


def test_runs_left_at_a_stop_are_interrupted(core: testing.FakeCore) -> None:
    async def endless(_: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError

    core.on("POST", _GENERATE, endless)
    document = {
        "name": "Stopped",
        "nodes": {
            "draw": {"type": "model.generate_image", "inputs": {"prompt": "x"}}
        },
    }
    with core.client() as client:
        run_id = _start(client, _save(client, document))
        for _ in range(200):
            if _calls(core, _GENERATE):
                break
            time.sleep(0.01)
    # The module stopped with the run at work; it starts again.
    with core.client() as client:
        run = client.get(f"/runs/{run_id}").json()
        entries = _events(client, run_id)

    assert run["state"] == "interrupted"
    assert entries[-1]["event"]["state"] == "interrupted"
    assert ("draw", "cancelled") in _nodes(entries)


def test_runs_are_private_to_their_user(core: testing.FakeCore) -> None:
    other = testing.headers(
        bloom_sdk.UserInfo("u-2", "Grace Hopper", "grace@example.com", "member")
    )
    with core.client() as client:
        document = {
            "name": "Mine",
            "nodes": {"t": {"type": "lab.text", "inputs": {"text": "x"}}},
        }
        run_id = _start(client, _save(client, document))
        answers = [
            client.get(f"/runs/{run_id}", headers=other),
            client.get(f"/runs/{run_id}/events", headers=other),
            client.post(f"/runs/{run_id}/cancel", headers=other),
        ]

    assert {a.status_code for a in answers} == {http.HTTPStatus.NOT_FOUND}
    assert {a.json()["code"] for a in answers} == {"run_not_found"}


def test_lab_ops_make_text_numbers_and_pictures(core: testing.FakeCore) -> None:
    with core.client() as client:
        photo = client.post(
            "/pictures",
            json={
                "data": "data:image/png;base64,"
                + base64.b64encode(_png(400, 200)).decode()
            },
        ).json()
        document = {
            "name": "Ops",
            "nodes": {
                "n": {"type": "lab.number", "inputs": {"value": 3}},
                "say": {
                    "type": "lab.template",
                    "inputs": {
                        "template": "{count} foxes, {count} times",
                        "count": _link("n", "number"),
                    },
                },
                "photo": {
                    "type": "lab.picture",
                    "inputs": {"picture": photo["id"]},
                },
                "fill": {
                    "type": "lab.resize",
                    "inputs": {
                        "image": _link("photo", "image"),
                        "width": 100,
                        "height": 100,
                    },
                },
                "fit": {
                    "type": "lab.resize",
                    "inputs": {
                        "image": _link("photo", "image"),
                        "width": 100,
                        "height": 100,
                        "mode": "fit",
                    },
                },
            },
        }
        _, entries = _run(client, _save(client, document))
        done = _done(entries)
        filled = client.get(f"/pictures/{done['fill']['image']['id']}")

    assert done["say"]["text"]["value"] == "3 foxes, 3 times"
    assert done["n"]["number"] == {"type": "number", "value": 3}
    assert (
        done["fill"]["image"]["width"],
        done["fill"]["image"]["height"],
    ) == (100, 100)
    assert (done["fit"]["image"]["width"], done["fit"]["image"]["height"]) == (
        100,
        50,
    )
    assert filled.status_code == http.HTTPStatus.OK


def test_a_picture_not_held_fails_its_node(core: testing.FakeCore) -> None:
    document = {
        "name": "Not mine",
        "nodes": {
            "photo": {"type": "lab.picture", "inputs": {"picture": "a" * 64}}
        },
    }
    with core.client() as client:
        run, entries = _run(client, _save(client, document))

    assert run["state"] == "failed"
    failed = entries[-2]["event"]
    assert failed["error"]["code"] == "picture_not_found"


def test_pictures_are_given_to_the_model(core: testing.FakeCore) -> None:
    core.on("POST", _GENERATE, _painter)
    with core.client() as client:
        photo = client.post(
            "/pictures",
            json={"data": base64.b64encode(_png()).decode()},
        ).json()
        document = {
            "name": "Variation",
            "nodes": {
                "photo": {
                    "type": "lab.picture",
                    "inputs": {"picture": photo["id"]},
                },
                "draw": {
                    "type": "model.generate_image",
                    "inputs": {
                        "prompt": "x",
                        "init_image": _link("photo", "image"),
                        "strength": _STRENGTH,
                        "reference_2": _link("photo", "image"),
                        "width": 768,
                    },
                },
            },
        }
        run, _ = _run(client, _save(client, document))

    [drawn] = _calls(core, _GENERATE)
    assert run["state"] == "done"
    assert (drawn["size"], drawn["strength"]) == ("768x768", _STRENGTH)
    assert drawn["init_image"]
    assert len(drawn["ref_images"]) == 1


def test_old_results_and_unused_pictures_are_forgotten(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GENERATE, _painter)
    document = {
        "name": "Old",
        "nodes": {
            "draw": {
                "type": "model.generate_image",
                "inputs": {"prompt": "x", "seed": 3},
            },
        },
    }
    with core.client() as client:
        stray = client.post(
            "/pictures",
            json={"data": base64.b64encode(_png(10, 10)).decode()},
        ).json()
        workflow_id = _save(client, document)
        _, entries = _run(client, workflow_id)
        drawn = entries[-2]["event"]["outputs"]["image"]["id"]
    long_ago = (
        datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=2)
    ).isoformat()
    with sqlite3.connect(core.app.data_dir / "module.sqlite3") as db:
        db.execute("UPDATE results SET created_at = ?", (long_ago,))
        db.execute("UPDATE pictures SET created_at = ?", (long_ago,))
    pictures = core.app.data_dir / "pictures"
    for path in pictures.iterdir():
        old = time.time() - 3 * 86_400
        os.utime(path, (old, old))
    with core.client() as client:
        gone = client.get(f"/pictures/{stray['id']}")
        kept = client.get(f"/pictures/{drawn}")
        _, again = _run(client, workflow_id)

    assert gone.status_code == http.HTTPStatus.NOT_FOUND
    assert not (pictures / f"{stray['id']}.png").exists()
    # The last run of a workflow keeps what it made; the cache is gone.
    assert kept.status_code == http.HTTPStatus.OK
    assert ("draw", "done") in _nodes(again)
