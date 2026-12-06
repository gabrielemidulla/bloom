"""Tests of what image models declare they can do, and of holding them to it.

The catalog declares each image model's features (`image`); the images
endpoint refuses what the bound model cannot do, before anything loads,
and sends `sd-server` what it can.
"""

import base64
import json
import pathlib
from typing import Any

from fastapi import testclient
import pytest

from app import catalog
from app import config
from app import problems
from app import schemas
from app.api import inference
from app.engines import sdcpp
from tests import conftest

_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 32).decode()
_JPEG = (
    "data:image/jpeg;base64,"
    + base64.b64encode(b"\xff\xd8\xff\xe0" * 8).decode()
)
_WEBP = base64.b64encode(b"RIFF\0\0\0\0WEBPVP8 " + b"\0" * 20).decode()


def _image(**declared: object) -> catalog.ImageDefaults:
    return catalog.ImageDefaults.model_validate(
        {"size": 512, "steps": 4, **declared}
    )


# Declares nothing but its defaults: every setting is fixed.
_BARE = _image()
# Declares every feature.
_FULL = _image(
    max_steps=8,
    max_cfg_scale=5,
    distilled_guidance=3.5,
    max_distilled_guidance=10,
    negative_prompt=True,
    samplers=["euler", "euler_a"],
    schedulers=["discrete", "karras"],
    init_image=True,
    mask=True,
    ref_images=2,
    max_count=2,
)


def _request(**fields: object) -> schemas.ImagesIn:
    return schemas.ImagesIn(model="image.default", prompt="a fox", **fields)


def _refusal(image: catalog.ImageDefaults, **fields: object) -> tuple[str, str]:
    with pytest.raises(problems.ProblemError) as caught:
        inference.image_inputs(_request(**fields), "Painter", image)
    return caught.value.problem.code, caught.value.problem.detail


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ({"max_steps": 2}, "`max_steps` is below `steps`"),
        ({"cfg_scale": 3, "max_cfg_scale": 2}, "`max_cfg_scale` is below"),
        ({"max_distilled_guidance": 5}, "`max_distilled_guidance` needs"),
        (
            {"distilled_guidance": 3.5, "max_distilled_guidance": 2},
            "`max_distilled_guidance` is below",
        ),
        ({"negative_prompt": True}, "`negative_prompt` does nothing"),
        (
            {"negative_prompt": True, "max_cfg_scale": 1},
            "`negative_prompt` does nothing",
        ),
        ({"mask": True}, "`mask` repaints a starting picture"),
        ({"samplers": ["euler", "warp"]}, "knows no sampler 'warp'"),
        ({"schedulers": ["sideways"]}, "knows no scheduler 'sideways'"),
        ({"samplers": ["euler"], "sampler": "lcm"}, "`sampler` is not one"),
        ({"scheduler": "karras"}, "`scheduler` is not one"),
        ({"ref_images": 9}, "less than or equal to 8"),
        ({"max_count": 5}, "less than or equal to 4"),
        ({"max_count": 0}, "greater than or equal to 1"),
        ({"family": "Not An Id"}, "should match pattern"),
        ({"loras": True}, "Extra inputs are not permitted"),
    ],
)
def test_catalog_checks_declared_features(
    tmp_path: pathlib.Path, declared: dict[str, Any], message: str
) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    painter = next(m for m in broken["models"] if m["id"] == "painter")
    painter["image"] = {"size": 512, "steps": 4, **declared}
    (tmp_path / "bad.yaml").write_text(json.dumps(broken))

    with pytest.raises(catalog.CatalogError, match=message):
        catalog.load([tmp_path])


def test_shipped_image_models_declare_their_features() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    images = [m for m in shipped.models.values() if m.image is not None]

    assert len(images) >= 8
    for model in images:
        assert model.image.family, model.id
        assert model.maker is not None, model.id


def test_a_model_that_declares_nothing_takes_its_defaults() -> None:
    inputs = inference.image_inputs(
        _request(steps=4, cfg_scale=1), "Painter", _BARE
    )

    assert inputs == sdcpp.Inputs(cfg_scale=1)


@pytest.mark.parametrize(
    ("fields", "code", "says"),
    [
        ({"steps": 2}, "feature_unsupported", "always uses 4"),
        ({"cfg_scale": 2}, "feature_unsupported", "always uses 1"),
        ({"guidance": 4}, "feature_unsupported", "distilled guidance"),
        ({"negative_prompt": "blur"}, "feature_unsupported", "negative"),
        ({"sampler": "euler"}, "feature_unsupported", "sampler to the model"),
        ({"scheduler": "karras"}, "feature_unsupported", "scheduler"),
        ({"init_image": _PNG}, "feature_unsupported", "picture to start"),
        ({"ref_images": [_PNG]}, "feature_unsupported", "reference"),
        ({"n": 2}, "feature_unsupported", "at most 1"),
    ],
)
def test_a_setting_the_model_does_not_declare_is_refused(
    fields: dict[str, Any], code: str, says: str
) -> None:
    bare = _BARE.model_copy(update={"max_count": 1})
    found, detail = _refusal(bare, **fields)

    # A count beyond the model's is out of range, the rest unsupported.
    assert found == ("parameter_out_of_range" if "n" in fields else code)
    assert detail.startswith("Painter")
    assert says in detail


@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({"steps": 9}, "at most 8 steps"),
        ({"cfg_scale": 6}, "at most 5 guidance"),
        ({"guidance": 11}, "up to 10"),
        ({"ref_images": [_PNG] * 3}, "at most 2 reference"),
        ({"n": 3}, "at most 2 pictures"),
    ],
)
def test_a_setting_beyond_its_declared_range_is_refused(
    fields: dict[str, Any], says: str
) -> None:
    assert _refusal(_FULL, **fields)[0] == "parameter_out_of_range"
    assert says in _refusal(_FULL, **fields)[1]


def test_a_sampler_it_does_not_offer_is_refused_naming_those_it_does() -> None:
    code, detail = _refusal(_FULL, sampler="lcm")

    assert code == "feature_unsupported"
    assert "Choose one of: euler, euler_a." in detail


def test_a_models_own_default_is_taken_even_when_fixed() -> None:
    fixed = _BARE.model_copy(update={"sampler": "euler", "scheduler": "sgm"})

    inputs = inference.image_inputs(
        _request(sampler="euler", scheduler="sgm"), "Painter", fixed
    )

    assert (inputs.sampler, inputs.scheduler) == ("euler", "sgm")


def test_a_mask_needs_a_model_that_inpaints() -> None:
    no_mask = _FULL.model_copy(update={"mask": False})

    assert _refusal(no_mask, init_image=_PNG, mask_image=_PNG)[0] == (
        "feature_unsupported"
    )


@pytest.mark.parametrize("fields", [{"mask_image": _PNG}, {"strength": 0.5}])
def test_a_mask_or_strength_needs_a_picture_to_start_from(
    fields: dict[str, Any],
) -> None:
    code, detail = _refusal(_FULL, **fields)

    assert code == "init_image_required"
    assert "Add one" in detail


@pytest.mark.parametrize("cfg_scale", [None, 1])
def test_a_negative_prompt_at_guidance_one_is_refused(
    cfg_scale: float | None,
) -> None:
    code, detail = _refusal(_FULL, negative_prompt="blur", cfg_scale=cfg_scale)

    assert code == "negative_prompt_unused"
    assert "Raise the guidance above 1" in detail


@pytest.mark.parametrize(
    "picture",
    [
        "not base64!",
        base64.b64encode(b"GIF89a" + b"\0" * 30).decode(),
        "data:image/png," + _PNG,
    ],
)
def test_a_picture_that_is_not_one_is_refused(picture: str) -> None:
    assert _refusal(_FULL, init_image=picture)[0] == "invalid_image"


def test_what_a_model_declares_is_taken_and_completed() -> None:
    inputs = inference.image_inputs(
        _request(
            steps=8,
            cfg_scale=3,
            negative_prompt="blur",
            sampler="euler_a",
            scheduler="karras",
            init_image=_JPEG,
            strength=0.4,
            mask_image=_PNG,
            ref_images=[_WEBP, _PNG],
            n=2,
        ),
        "Painter",
        _FULL,
    )

    assert inputs == sdcpp.Inputs(
        negative_prompt="blur",
        cfg_scale=3,
        # Unasked, the model's declared default: the answer says it.
        distilled_guidance=3.5,
        sampler="euler_a",
        scheduler="karras",
        init_image=_JPEG,
        strength=0.4,
        mask_image=_PNG,
        ref_images=(_WEBP, _PNG),
    )


def test_job_body_names_sd_server_fields() -> None:
    body = sdcpp.job_body(
        "a fox",
        512,
        512,
        7,
        4,
        1,
        False,
        sdcpp.Inputs(
            negative_prompt="blur",
            cfg_scale=3,
            distilled_guidance=3.5,
            sampler="euler",
            scheduler="karras",
            init_image="i",
            strength=0.4,
            mask_image="m",
            ref_images=("r",),
        ),
    )

    assert body == {
        "prompt": "a fox",
        "negative_prompt": "blur",
        "width": 512,
        "height": 512,
        "seed": 7,
        "batch_count": 1,
        "output_format": "png",
        "sample_params": {
            "sample_steps": 4,
            "sample_method": "euler",
            "scheduler": "karras",
            "guidance": {"txt_cfg": 3, "distilled_guidance": 3.5},
        },
        "vae_tiling_params": {"enabled": False},
        "init_image": "i",
        "strength": 0.4,
        "mask_image": "m",
        "ref_images": ["r"],
    }


def _bind(client: testclient.TestClient) -> None:
    assert conftest.download(client, "painter-q4")["status"] == "completed"
    client.put("/roles/image.default", json={"variant": "painter-q4"})


def test_endpoint_refuses_before_anything_loads(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client)

    response = client.post(
        "/v1/images/generations",
        json={"model": "image.default", "prompt": "a fox", "guidance": 4},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "feature_unsupported"
    assert engine.spawned == []


def test_endpoint_sends_settings_and_says_what_made_the_pictures(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client)

    body = client.post(
        "/v1/images/generations",
        json={
            "model": "image.default",
            "prompt": "a fox",
            "cfg_scale": 2.5,
            "negative_prompt": "blur",
            "sampler": "euler",
            "init_image": _PNG,
            "strength": 0.5,
        },
    ).json()

    assert engine.generations[0]["inputs"] == sdcpp.Inputs(
        negative_prompt="blur",
        cfg_scale=2.5,
        sampler="euler",
        scheduler="discrete",
        init_image=_PNG,
        strength=0.5,
    )
    assert {
        name: body[name]
        for name in (
            "cfg_scale",
            "guidance",
            "sampler",
            "scheduler",
            "model",
            "variant",
        )
    } == {
        "cfg_scale": 2.5,
        "guidance": None,
        "sampler": "euler",
        "scheduler": "discrete",
        "model": "painter",
        "variant": "painter-q4",
    }


def test_catalog_api_tells_what_an_image_model_can_do(
    client: testclient.TestClient,
) -> None:
    painter = next(
        m
        for m in client.get("/catalog").json()["models"]
        if m["id"] == "painter"
    )

    assert painter["image"]["samplers"] == ["euler", "euler_a"]
    assert painter["image"]["max_cfg_scale"] == 5
    assert painter["image"]["negative_prompt"] is True
