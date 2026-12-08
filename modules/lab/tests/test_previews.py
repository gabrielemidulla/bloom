"""Tests of what a run shows while it draws, and the pictures it shows."""

import asyncio
import base64
from collections.abc import AsyncIterator
import http
import json
import sqlite3
import threading

from bloom_sdk import inference
from bloom_sdk import testing
import httpx
import pytest

import executor
import runlog
import starters
from tests import test_classic
from tests import test_runs
import workflow

_GRAPH = "/inference/v1/images/graph"
_GENERATE = "/inference/v1/images/generations"


def _preview(sampling_pass: int, step: int) -> inference.ImagePreview:
    return inference.ImagePreview(testing.PREVIEW, sampling_pass, step, 4)


def _heard(
    reader: asyncio.Queue[runlog.Entry | None],
) -> list[runlog.NodeEvent]:
    """What a reader was handed, all live."""
    entries = [reader.get_nowait() for _ in range(reader.qsize())]
    assert all(entry is not None and entry.live for entry in entries)
    return [entry.event for entry in entries]


def _starter(name: str) -> workflow.WorkflowIn:
    return next(s.workflow for s in starters.STARTERS if s.id == name)


def test_a_preview_shows_on_the_sampler_with_its_step() -> None:
    log = runlog.Log(None, "r", 0)
    reader = log.reader()
    live = executor._Live(log, "decode", ["sampler"])

    live.tell(0.1, None)
    live.show(_preview(1, 2))
    # Once previews come, they say how far it is.
    live.tell(0.9, None)

    heard = _heard(reader)
    assert [(e.node, e.progress) for e in heard] == [
        ("sampler", 0.1),
        ("sampler", 0.5),
    ]
    assert heard[1].preview == runlog.Preview(
        data="data:image/webp;base64,"
        + base64.b64encode(testing.PREVIEW).decode(),
        step=2,
        total_steps=4,
    )


def test_a_second_pass_shows_on_the_second_sampler() -> None:
    document = _starter("hires_fix")
    members = workflow.segment(document, "decode")
    samplers = executor._samplers(document, members)
    log = runlog.Log(None, "r", 0)
    reader = log.reader()
    live = executor._Live(log, "decode", samplers)

    live.show(_preview(1, 4))
    live.show(_preview(2, 1))

    heard = _heard(reader)
    assert samplers == ["sampler", "finish"]
    assert [(e.node, e.progress, e.preview is not None) for e in heard] == [
        ("sampler", 1.0, True),
        # The first pass ended.
        ("sampler", 1.0, False),
        ("finish", 0.25, True),
    ]


def test_without_previews_each_sampler_shows_its_half_of_the_progress() -> None:
    log = runlog.Log(None, "r", 0)
    reader = log.reader()
    live = executor._Live(log, "decode", ["sampler", "finish"])

    live.tell(0.25, None)
    live.tell(0.75, None)

    assert [(e.node, e.progress) for e in _heard(reader)] == [
        ("sampler", 0.5),
        ("sampler", 1.0),
        ("finish", 0.5),
    ]


def test_a_pass_it_cannot_place_shows_on_the_first_sampler() -> None:
    log = runlog.Log(None, "r", 0)
    reader = log.reader()
    live = executor._Live(log, "decode", ["sampler"])

    live.show(_preview(3, 1))

    assert [e.node for e in _heard(reader)] == ["sampler"]


def test_a_sampler_done_before_is_not_opened_again() -> None:
    log = runlog.Log(None, "r", 0)
    reader = log.reader()
    # The second of two VAE Decodes of one KSampler, which the first
    # segment settled.
    live = executor._Live(log, "again", ["sampler"], {"sampler"})

    live.tell(0.5, None)
    live.show(_preview(1, 2))

    assert [e.node for e in _heard(reader)] == ["again", "again"]
    assert "sampler" not in log.progress


def test_two_decodes_of_one_sampler_leave_it_done(
    core: testing.FakeCore, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[tuple[str, int]] = []
    tell = runlog.Log.tell

    def recording(self: runlog.Log, event: runlog.NodeEvent) -> None:
        told.append((event.node, self.last))
        tell(self, event)

    monkeypatch.setattr(runlog.Log, "tell", recording)
    core.on("POST", _GRAPH, _drawing([(1, 2, 4), (2, 1, 4)]))
    document = test_classic._chain()
    nodes = document["nodes"]
    # The sampler's latent decoded as it is, and finished in a second pass.
    nodes["upscale"] = {
        "type": "sd.latent_upscale_by",
        "inputs": {"samples": test_runs._link("sampler", "latent")},
    }
    nodes["finish"] = {
        "type": "sd.sampler",
        "inputs": {
            **nodes["sampler"]["inputs"],
            "latent_image": test_runs._link("upscale", "latent"),
            "denoise": 0.5,
        },
    }
    nodes["again"] = {
        "type": "sd.vae_decode",
        "inputs": {
            "samples": test_runs._link("finish", "latent"),
            "vae": test_runs._link("checkpoint", "vae"),
        },
    }
    with core.client() as client:
        workflow_id = test_runs._save(client, document)
        run, entries = test_runs._run(client, workflow_id)

    assert run["state"] == "done"
    # One picture for each VAE Decode.
    [_, _] = test_runs._calls(core, _GRAPH)
    sampler_done = min(
        e["seq"]
        for e in entries
        if e["event"].get("node") == "sampler" and e["event"]["state"] == "done"
    )
    after = {node for node, seq in told if seq >= sampler_done}
    assert after
    assert "sampler" not in after


def test_a_reader_far_behind_holds_a_few_previews_at_most() -> None:
    log = runlog.Log(None, "r", 0)
    reader = log.reader()
    live = executor._Live(log, "draw", [])

    steps = 3 * runlog._PREVIEWS_BEHIND
    for step in range(1, steps + 1):
        live.show(inference.ImagePreview(testing.PREVIEW, 1, step, steps))

    heard = _heard(reader)
    assert len(heard) == steps
    assert sum(e.preview is not None for e in heard) == runlog._PREVIEWS_BEHIND
    # A reader who joins now gets the latest.
    [entry] = log.progress.values()
    assert entry.event.preview.step == steps


def test_a_node_without_a_sampler_shows_its_own() -> None:
    log = runlog.Log(None, "r", 0)
    reader = log.reader()
    live = executor._Live(log, "draw", [])

    live.show(_preview(1, 1))

    assert [e.node for e in _heard(reader)] == ["draw"]


def test_a_reader_who_joins_gets_the_latest_progress_and_preview() -> None:
    log = runlog.Log(None, "r", 0)
    live = executor._Live(log, "draw", [])

    live.show(_preview(1, 1))
    live.show(_preview(1, 3))
    log.tell(runlog.NodeEvent(node="draw", state="running", text="so far"))

    [entry] = log.progress.values()
    assert entry.live
    assert (entry.event.progress, entry.event.text) == (0.75, "so far")
    assert entry.event.preview is not None
    assert (entry.event.preview.step, entry.event.preview.total_steps) == (3, 4)


def _drawing(previews: list[tuple[int, int, int]]):
    def painter(request: httpx.Request) -> httpx.Response:
        reply = test_classic._painter(request)
        body = testing.image_reply(previews=previews).content.decode()
        shown = [part for part in body.split("\n\n") if "preview" in part]
        return httpx.Response(
            200,
            content="\n\n".join([*shown, reply.content.decode()]).encode(),
            headers={"content-type": "text/event-stream"},
        )

    return painter


def test_previews_are_asked_for_and_never_saved(
    core: testing.FakeCore,
) -> None:
    core.on("POST", _GRAPH, _drawing([(1, 1, 4), (1, 4, 4)]))
    with core.client() as client:
        workflow_id = test_runs._save(client, test_classic._chain())
        run, entries = test_runs._run(client, workflow_id)
    with sqlite3.connect(core.app.data_dir / "module.sqlite3") as db:
        saved = [
            row[0]
            for row in db.execute(
                "SELECT data FROM run_events WHERE run_id = ?", (run["id"],)
            )
        ]

    assert saved
    assert all(json.loads(data).get("preview") is None for data in saved)
    assert run["state"] == "done"
    [asked] = test_runs._calls(core, _GRAPH)
    assert asked["previews"] is True
    assert entries
    assert all(e["event"].get("preview") is None for e in entries)
    assert all(not e["live"] for e in entries)


def test_generate_image_asks_for_previews(core: testing.FakeCore) -> None:
    core.on("POST", _GENERATE, test_runs._painter)
    document = {
        "name": "Draw",
        "nodes": {
            "draw": {"type": "model.generate_image", "inputs": {"prompt": "x"}}
        },
    }
    with core.client() as client:
        test_runs._run(client, test_runs._save(client, document))

    [asked] = test_runs._calls(core, _GENERATE)
    assert asked["previews"] is True


def test_a_page_at_work_sees_the_preview_on_the_sampler(
    core: testing.FakeCore,
) -> None:
    release = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        body = testing.image_reply(previews=[(1, 2, 4)]).content.decode()
        [shown] = [part for part in body.split("\n\n") if "preview" in part]

        async def chunks() -> AsyncIterator[bytes]:
            yield f"{shown}\n\n".encode()
            await asyncio.to_thread(release.wait, 5)
            yield test_classic._painter(request).content

        return httpx.Response(
            200, content=chunks(), headers={"content-type": "text/event-stream"}
        )

    core.on("POST", _GRAPH, slow)
    with core.client() as client:
        run_id = test_runs._start(
            client, test_runs._save(client, test_classic._chain())
        )
        with client.stream("GET", f"/runs/{run_id}/events") as stream:
            lines: list[str] = []
            for line in stream.iter_lines():
                lines.append(line)
                if '"live":true' in line.replace(" ", ""):
                    release.set()
        entries = test_runs._entries(lines)

    [told] = [e for e in entries if e["live"]]
    assert told["event"]["node"] == "sampler"
    assert told["event"]["preview"]["step"] == told["event"]["progress"] * 4
    assert told["event"]["preview"]["data"].startswith("data:image/webp;")
    decoded = [
        e
        for e in entries
        if not e["live"] and e["event"].get("node") == "decode"
    ]
    assert all(e["event"]["preview"] is None for e in decoded)


def test_every_picture_a_step_makes_is_shown_to_its_person_only(
    core: testing.FakeCore,
) -> None:
    with core.client() as client:
        uploaded = client.post(
            "/pictures",
            json={"data": base64.b64encode(test_runs._png()).decode()},
        ).json()
        document = {
            "name": "Steps",
            "nodes": {
                "photo": {
                    "type": "comfy.load_image",
                    "inputs": {"image": uploaded["id"]},
                },
                "mask": {
                    "type": "comfy.image_to_mask",
                    "inputs": {"image": test_runs._link("photo", "image")},
                },
                "back": {
                    "type": "comfy.mask_to_image",
                    "inputs": {"mask": test_runs._link("mask", "mask")},
                },
            },
        }
        _, entries = test_runs._run(client, test_runs._save(client, document))
        made = [
            output["id"]
            for outputs in test_runs._done(entries).values()
            for output in outputs.values()
            if output["type"] == "image"
        ]
        mine = [client.get(f"/pictures/{each}/thumbnail") for each in made]
        theirs = [
            client.get(f"/pictures/{each}/thumbnail", headers=test_runs._GRACE)
            for each in made
        ]

    assert len(made) == len(document["nodes"])
    assert {(a.status_code, a.headers["content-type"]) for a in mine} == {
        (http.HTTPStatus.OK, "image/webp")
    }
    assert {a.status_code for a in theirs} == {http.HTTPStatus.NOT_FOUND}
    assert json.loads(theirs[0].text)["code"] == "picture_not_found"
