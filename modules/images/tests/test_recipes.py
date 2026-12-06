"""Tests of recipes, inputs and what the painter can do."""

import base64
import datetime
import http
import io
import json
import pathlib
import sqlite3
import zlib

from bloom_sdk import db as db_lib
from bloom_sdk import testing
from fastapi import testclient
import httpx
from PIL import Image
import pytest

import main
from tests import test_main

_STEPS = 8
_ME = testing.USER.id
_PAINTER = {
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
    "strength": 0.75,
    "mask": True,
    "ref_images": 4,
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
        strength=body.get("strength", 0.75 if "init_image" in body else None),
    )


def _png_of(width: int, height: int, rows: int | None = None) -> str:
    """An all-black PNG of any size, made without holding it.

    With `rows`, only that many rows of pixels follow its header.
    """

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data).to_bytes(4, "big")
        return len(data).to_bytes(4, "big") + kind + data + crc

    pixels = zlib.compressobj()
    row = b"\0" * (width + 1)
    data = b"".join(
        pixels.compress(row) for _ in range(height if rows is None else rows)
    )
    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big")
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr + b"\x08\x00\0\0\0")
        + chunk(b"IDAT", data + pixels.flush())
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode()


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


def test_a_recipe_keeps_what_was_chosen_and_the_seed_drawn(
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
    assert created["made"] is None
    # What was chosen; the sampler, left to the model, stays unset.
    assert made["recipe"] == {
        "version": 1,
        "model": "flux.2-klein-4b",
        "variant": "flux.2-klein-4b-q4_0",
        "prompt": "A fox in snow",
        "aspect": "landscape",
        "seed": 7,
        "negative_prompt": "blur",
        "steps": _STEPS,
        "cfg_scale": 2.5,
        "guidance": None,
        "sampler": None,
        "scheduler": None,
        "init_image": None,
        "strength": None,
        "ref_images": [],
    }
    # And what the model drew it with, its defaults filled in.
    assert made["made"] == {
        "cfg_scale": 2.5,
        "guidance": None,
        "strength": None,
        "sampler": "euler",
        "scheduler": None,
    }
    assert (made["steps"], made["width"], made["height"]) == (_STEPS, 512, 384)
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
            if name not in {"version", "model", "variant"}
        }
        again = test_main._settled(
            client, test_main._create(client, **settings)["id"]
        )

    asked = [
        json.loads(r.content)
        for r in core.requests
        if r.url.path.endswith(test_main._GENERATE)
    ]
    # The seed drawn is asked for this time; the model's defaults are not.
    assert asked[1] == {**asked[0], "seed": 9}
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


@pytest.mark.parametrize(
    "data",
    [
        # 13000², 169 MP: a 700 KB file that decodes to 2 GB.
        _png_of(13000, 13000),
        # A header that says 20000², with nothing after it.
        _png_of(20000, 20000, rows=0),
    ],
)
def test_a_picture_too_large_is_refused_before_it_is_decoded(
    core: testing.FakeCore, data: str
) -> None:
    with core.client() as client:
        response = client.post("/inputs", json={"data": data})

    assert response.status_code == http.HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "invalid_image"
    assert "larger than 40 megapixels" in response.json()["detail"]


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


def test_given_pictures_are_sent_for_the_manager_to_fit(
    core: testing.FakeCore,
) -> None:
    core.images["painter"] = _PAINTER
    core.on("POST", test_main._GENERATE, _made)
    with core.client() as client:
        start = _input(client, _picture(1000, 1000))
        like = _input(client, _picture(2000, 1000))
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
    # The shape asked; the manager crops the picture to what it draws.
    assert sent["size"] == "2048x1536"
    assert sent["strength"] == pytest.approx(0.6)
    with Image.open(io.BytesIO(base64.b64decode(sent["init_image"]))) as p:
        assert p.size == (1000, 1000)
    [ref] = sent["ref_images"]
    with Image.open(io.BytesIO(base64.b64decode(ref))) as p:
        assert p.size == (1536, 768)
    assert made["recipe"]["init_image"] == start["id"]
    assert made["recipe"]["ref_images"] == [like["id"]]
    assert made["made"]["strength"] == pytest.approx(0.6)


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
        {"ref_images": ["a" * 64] * 5},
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
    assert (recipe.model, recipe.variant) == ("sdxs-512", None)
    # Made with the model's defaults: none was chosen.
    assert recipe.steps is None


def _kept(core: testing.FakeCore, input_id: str) -> tuple[list[str], bool]:
    """Whose rows keep an input, and whether its file is still there."""
    with sqlite3.connect(core.app.data_dir / "module.sqlite3") as raw:
        rows = raw.execute(
            "SELECT user_id FROM inputs WHERE id = ? ORDER BY user_id",
            (input_id,),
        ).fetchall()
    path = core.app.data_dir / "inputs" / f"{input_id}.png"
    return [row[0] for row in rows], path.exists()


def test_a_given_picture_goes_with_the_last_picture_that_used_it(
    core: testing.FakeCore,
) -> None:
    core.images["painter"] = _PAINTER
    core.on("POST", test_main._GENERATE, _made)
    with core.client() as client:
        face = _input(client, _picture(64, 64))["id"]
        shared = _input(client, _picture(80, 80))["id"]
        _input(client, _picture(80, 80), **test_main._OTHER)
        first, second = (
            test_main._settled(
                client,
                test_main._create(client, ref_images=[face, shared])["id"],
            )["id"]
            for _ in range(2)
        )
        client.delete(f"/generations/{first}")
        after_one = _kept(core, face), _kept(core, shared)
        client.delete(f"/generations/{second}")

        assert after_one == (([_ME], True), ([_ME, "u-2"], True))
        # Gone from the user, and from the disk once no one keeps it.
        assert _kept(core, face) == ([], False)
        assert _kept(core, shared) == (["u-2"], True)
        gone = client.get(f"/inputs/{face}")
        assert gone.status_code == http.HTTPStatus.NOT_FOUND


def test_a_given_picture_nothing_uses_goes_after_a_day(
    core: testing.FakeCore,
) -> None:
    core.images["painter"] = _PAINTER
    core.on("POST", test_main._GENERATE, _made)
    with core.client() as client:
        unused = _input(client, _picture(64, 64))["id"]
        used = _input(client, _picture(96, 96))["id"]
        test_main._settled(
            client, test_main._create(client, init_image=used)["id"]
        )
        fresh = _input(client, _picture(48, 48))["id"]
    old = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=2)
    with sqlite3.connect(core.app.data_dir / "module.sqlite3") as raw:
        raw.execute(
            "UPDATE inputs SET created_at = ? WHERE id != ?",
            (old.isoformat(), fresh),
        )

    # Started again, as after idling.
    with core.client():
        pass

    assert _kept(core, unused) == ([], False)
    assert _kept(core, used) == ([_ME], True)
    assert _kept(core, fresh) == ([_ME], True)
