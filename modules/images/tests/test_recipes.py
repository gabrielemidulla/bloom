"""Tests of recipes, inputs and what the painter can do."""

import base64
import http
import io
import json
import pathlib
import sqlite3

from bloom_sdk import db as db_lib
from bloom_sdk import testing
from fastapi import testclient
import httpx
from PIL import Image
import pytest

import main
from tests import test_main

_STEPS = 8
_PAINTER = {
    "family": "flux2-klein-4b",
    "size": 512,
    "steps": 4,
    "max_steps": 12,
    "cfg_scale": 1.0,
    "max_cfg_scale": 4.0,
    "negative_prompt": True,
    "samplers": ["euler", "heun"],
    "sampler": "euler",
    "schedulers": [],
    "init_image": True,
    "mask": True,
    "ref_images": 4,
    "lora": True,
    "max_count": 4,
    "model": "flux.2-klein-4b",
    "model_name": "FLUX.2 klein 4B",
    "variant": "flux.2-klein-4b-q4_0",
}


def _picture(width: int, height: int, fmt: str = "PNG") -> str:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "orange").save(out, format=fmt)
    return base64.b64encode(out.getvalue()).decode()


def _made(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    return testing.image_reply(
        test_main._png(512, 384),
        seed=body.get("seed", 9),
        size="512x384",
        steps=body.get("steps", 4),
        model="flux.2-klein-4b",
        variant="flux.2-klein-4b-q4_0",
        cfg_scale=body.get("cfg_scale", 1.0),
        sampler=body.get("sampler", "euler"),
    )


def _input(client: testclient.TestClient, data: str, **headers: str) -> dict:
    response = client.post("/inputs", json={"data": data}, headers=headers)
    assert response.status_code == http.HTTPStatus.CREATED, response.text
    return response.json()


def _sent(core: testing.FakeCore) -> dict:
    return json.loads(
        next(
            r for r in core.requests if r.url.path.endswith("/generations")
        ).content
    )


def test_the_painter_says_what_its_model_can_do(
    core: testing.FakeCore,
) -> None:
    with core.client() as client:
        nothing = client.get("/painter").json()
        core.images["painter"] = _PAINTER
        painter = client.get("/painter").json()

    assert nothing is None
    assert painter["max_steps"] == _PAINTER["max_steps"]
    assert painter["samplers"] == ["euler", "heun"]
    assert painter["model_name"] == "FLUX.2 klein 4B"
    assert "mask" not in painter


def test_a_recipe_records_what_was_asked_then_what_made_it(
    core: testing.FakeCore,
) -> None:
    core.on("POST", test_main._GENERATE, _made)
    with core.client() as client:
        created = test_main._create(
            client,
            aspect="landscape",
            seed=7,
            steps=_STEPS,
            cfg_scale=2.5,
            negative_prompt="blur",
        )
        made = test_main._settled(client, created["id"])

    assert created["recipe"]["steps"] == _STEPS
    assert created["recipe"]["model"] is None
    assert made["recipe"] == {
        "version": 1,
        "model": "flux.2-klein-4b",
        "variant": "flux.2-klein-4b-q4_0",
        "prompt": "A fox in snow",
        "aspect": "landscape",
        "seed": 7,
        "width": 512,
        "height": 384,
        "negative_prompt": "blur",
        "steps": _STEPS,
        "cfg_scale": 2.5,
        "guidance": None,
        "sampler": "euler",
        "scheduler": None,
        "init_image": None,
        "strength": None,
        "ref_images": [],
    }
    assert _sent(core) == {
        "model": "painter",
        "prompt": "A fox in snow",
        "size": "2048x1536",
        "seed": 7,
        "steps": _STEPS,
        "cfg_scale": 2.5,
        "negative_prompt": "blur",
        "stream": True,
    }


def test_a_recipe_makes_the_same_request_again(core: testing.FakeCore) -> None:
    core.on("POST", test_main._GENERATE, _made)
    with core.client() as client:
        first = test_main._settled(
            client, test_main._create(client, steps=6, sampler="heun")["id"]
        )
        settings = {
            name: value
            for name, value in first["recipe"].items()
            if name not in {"version", "model", "variant", "width", "height"}
        }
        again = test_main._settled(
            client, test_main._create(client, **settings)["id"]
        )

    asked = [
        json.loads(r.content)
        for r in core.requests
        if r.url.path.endswith(test_main._GENERATE)
    ]
    # The seed and guidance the model chose are asked for this time.
    assert asked[1] == {**asked[0], "seed": 9, "cfg_scale": 1.0}
    assert again["recipe"] == first["recipe"]


def test_an_input_is_kept_once_as_png(core: testing.FakeCore) -> None:
    with core.client() as client:
        first = _input(client, "data:image/jpeg;base64," + _picture(300, 200))
        again = _input(client, _picture(300, 200, "JPEG"))
        webp = _input(client, _picture(64, 64, "WEBP"))
        large = _input(client, _picture(4000, 1000))
        png = client.get(f"/inputs/{first['id']}")

    assert (first["width"], first["height"]) == (300, 200)
    assert again["id"] == first["id"]
    assert webp["id"] != first["id"]
    assert (large["width"], large["height"]) == (2048, 512)
    assert png.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(png.content)) as picture:
        assert picture.format == "PNG"


@pytest.mark.parametrize(
    "data",
    [
        "not base64!",
        base64.b64encode(b"GIF89a" + b"\0" * 40).decode(),
        "",
    ],
)
def test_a_picture_that_is_not_one_is_refused(
    core: testing.FakeCore, data: str
) -> None:
    with core.client() as client:
        response = client.post("/inputs", json={"data": data})

    assert response.status_code == http.HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "invalid_image"
    assert "PNG, JPEG or WebP" in response.json()["detail"]


def test_inputs_are_private_to_their_user(core: testing.FakeCore) -> None:
    with core.client() as client:
        mine = _input(client, _picture(32, 32))
        seen = client.get(f"/inputs/{mine['id']}", headers=test_main._OTHER)
        used = client.post(
            "/generations",
            json={"prompt": "A fox", "init_image": mine["id"]},
            headers=test_main._OTHER,
        )

    assert seen.status_code == http.HTTPStatus.NOT_FOUND
    assert seen.json()["code"] == "input_not_found"
    assert used.status_code == http.HTTPStatus.NOT_FOUND
    assert used.json()["code"] == "input_not_found"


def test_a_picture_to_start_from_is_cropped_to_the_size_drawn(
    core: testing.FakeCore,
) -> None:
    core.images["painter"] = _PAINTER
    core.on("POST", test_main._GENERATE, _made)
    with core.client() as client:
        start = _input(client, _picture(1000, 1000))
        like = _input(client, _picture(1600, 800))
        made = test_main._settled(
            client,
            test_main._create(
                client,
                aspect="landscape",
                init_image=start["id"],
                strength=0.6,
                ref_images=[like["id"]],
            )["id"],
        )

    sent = _sent(core)
    # 512² in 4:3, in sixteens.
    assert sent["size"] == "576x432"
    assert sent["strength"] == pytest.approx(0.6)
    with Image.open(io.BytesIO(base64.b64decode(sent["init_image"]))) as p:
        assert p.size == (576, 432)
    [ref] = sent["ref_images"]
    with Image.open(io.BytesIO(base64.b64decode(ref))) as p:
        assert p.size == (512, 256)
    assert made["recipe"]["init_image"] == start["id"]
    assert made["recipe"]["ref_images"] == [like["id"]]


def test_a_setting_the_model_refuses_fails_the_picture_with_why(
    core: testing.FakeCore,
) -> None:
    core.on(
        "POST",
        test_main._GENERATE,
        lambda _: testing.problem(
            400,
            "feature_unsupported",
            "SDXS 512 cannot take a sampler. Leave it out.",
        ),
    )
    with core.client() as client:
        made = test_main._settled(
            client, test_main._create(client, sampler="heun")["id"]
        )

    assert made["status"] == "failed"
    assert made["error"]["code"] == "feature_unsupported"


@pytest.mark.parametrize(
    "fields",
    [
        {"steps": 0},
        {"cfg_scale": 31},
        {"strength": 0},
        {"init_image": "not-an-id"},
        {"ref_images": ["a" * 64] * 9},
        {"version": 1},
    ],
)
def test_settings_out_of_any_range_are_refused(
    core: testing.FakeCore, fields: dict[str, object]
) -> None:
    with core.client() as client:
        response = client.post(
            "/generations", json={"prompt": "A fox", **fields}
        )

    assert response.status_code == http.HTTPStatus.UNPROCESSABLE_CONTENT


def test_pictures_made_before_recipes_get_one(tmp_path: pathlib.Path) -> None:
    db = db_lib.Database(tmp_path / "module.sqlite3")
    migrations = pathlib.Path(main.__file__).parent / "migrations"
    old = tmp_path / "old"
    old.mkdir()
    (old / "0001_create_generations.sql").write_text(
        (migrations / "0001_create_generations.sql").read_text()
    )
    db.migrate(old)
    with sqlite3.connect(tmp_path / "module.sqlite3") as raw:
        raw.execute(
            "INSERT INTO generations (id, user_id, status, prompt, aspect, "
            "seed, width, height, steps, model, created_at) VALUES ('g', 'u', "
            "'ready', 'A fox', 'wide', 3, 1024, 576, 4, 'sdxs-512', 'now')"
        )

    db.migrate(migrations)
    row = sqlite3.connect(tmp_path / "module.sqlite3").execute(
        "SELECT recipe FROM generations"
    )

    recipe = main.Recipe.model_validate_json(row.fetchone()[0])
    assert (recipe.prompt, recipe.aspect, recipe.seed) == ("A fox", "wide", 3)
    assert (recipe.width, recipe.steps, recipe.model) == (1024, 4, "sdxs-512")
    assert recipe.variant is None
