"""Tests of the module, with a fake core answering its calls."""

import pathlib

from bloom_sdk import testing

import main


def test_greets_and_writes_a_poem(tmp_path: pathlib.Path) -> None:
    core = testing.FakeCore(main.app, tmp_path)
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: testing.chat_reply("The sea hums low."),
    )
    with core.client() as client:
        greeting = client.get("/hello").json()
        poem = client.post("/poem", json={"topic": "the sea"}).json()

    assert greeting == {"message": f"Hello, {testing.USER.name}!"}
    assert poem == {"text": "The sea hums low."}
