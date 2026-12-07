"""Tests of what image models declare they can do, and of holding them to it.

The catalog declares each image model's features (`image`); the images
endpoint refuses what the bound model cannot do, before anything loads,
and sends `sd-server` what it can.
"""

import array
import base64
import io
import json
import pathlib
import types
from typing import Any
import zlib

from fastapi import testclient
from PIL import Image
import pytest

from app import catalog
from app import config
from app import problems
from app import runtime
from app import scheduler
from app import schemas
from app.api import inference
from app.engines import sdcpp
from tests import conftest


def _picture(size: tuple[int, int], kind: str = "PNG") -> str:
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, format=kind)
    return base64.b64encode(out.getvalue()).decode()


def _size(sent: str) -> tuple[int, int]:
    with Image.open(io.BytesIO(base64.b64decode(sent))) as picture:
        assert picture.format == "PNG"
        return picture.size


_PNG = _picture((64, 64))
_JPEG = "data:image/jpeg;base64," + _picture((96, 64), "JPEG")
_WEBP = _picture((64, 96), "WEBP")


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
    guidance=3.5,
    max_guidance=10,
    negative_prompt=True,
    samplers=["euler", "euler_a"],
    schedulers=["discrete", "karras"],
    init_image=True,
    strength=0.75,
    mask=True,
    ref_images=2,
    clip_skip=12,
    model_sampling="sd3",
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
        ({"max_guidance": 5}, "`max_guidance` needs"),
        ({"guidance": 3.5, "max_guidance": 2}, "`max_guidance` is below"),
        ({"negative_prompt": True}, "`negative_prompt` does nothing"),
        (
            {"negative_prompt": True, "max_cfg_scale": 1},
            "`negative_prompt` does nothing",
        ),
        ({"mask": True}, "`mask` repaints a starting picture"),
        ({"init_image": True}, "`init_image` and `strength` go together"),
        ({"strength": 0.5}, "`init_image` and `strength` go together"),
        ({"samplers": ["euler", "warp"]}, "knows no sampler 'warp'"),
        ({"schedulers": ["sideways"]}, "knows no scheduler 'sideways'"),
        ({"samplers": ["euler"], "sampler": "lcm"}, "`sampler` is not one"),
        ({"scheduler": "karras"}, "`scheduler` is not one"),
        ({"ref_images": 5}, "less than or equal to 4"),
        ({"lora": True}, "Extra inputs are not permitted"),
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
        ({"guidance": 4}, "feature_unsupported", "cannot take guidance"),
        ({"negative_prompt": "blur"}, "feature_unsupported", "negative"),
        ({"sampler": "euler"}, "feature_unsupported", "sampler to the model"),
        ({"scheduler": "karras"}, "feature_unsupported", "scheduler"),
        ({"init_image": _PNG}, "feature_unsupported", "a starting picture"),
        ({"ref_images": [_PNG]}, "feature_unsupported", "reference"),
        ({"clip_skip": 2}, "feature_unsupported", "a CLIP layer"),
        ({"flow_shift": 3}, "feature_unsupported", "a flow shift"),
        (
            {"hires": {"size": "768x768", "steps": 8}},
            "parameter_out_of_range",
            "a second pass of 8 is too many",
        ),
    ],
)
def test_a_setting_the_model_does_not_declare_is_refused(
    fields: dict[str, Any], code: str, says: str
) -> None:
    found, detail = _refusal(_BARE, **fields)

    assert found == code
    assert detail.startswith("Painter")
    assert says in detail


@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({"steps": 9}, "takes steps up to 8"),
        ({"cfg_scale": 6}, "takes CFG scale up to 5"),
        ({"guidance": 11}, "takes guidance up to 10"),
        ({"ref_images": [_PNG] * 3}, "at most 2 reference"),
        ({"clip_skip": 13}, "text encoder has 12 layers; choose a clip_skip"),
        ({"hires": {"size": "768x768", "steps": 9}}, "of 9 is too many"),
        (
            {"steps": 8, "hires": {"size": "768x768", "denoise": 0.0008}},
            "a schedule of 10000 steps",
        ),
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
    assert "Raise the CFG scale above 1" in detail


def _header(width: int, height: int) -> str:
    """A PNG that says it is `width`×`height`, with no pixels."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data).to_bytes(4, "big")
        return len(data).to_bytes(4, "big") + kind + data + crc

    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x02"
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr + b"\0\0\0")
    return base64.b64encode(png + chunk(b"IEND", b"")).decode()


def _fit(**inputs: object) -> sdcpp.Inputs:
    return inference.fit_pictures(sdcpp.Inputs(**inputs), 512, 384)


@pytest.mark.parametrize(
    "picture",
    [
        "not base64!",
        _PNG[:64] + "!!!not base64!!!",
        base64.b64encode(b"GIF89a" + b"\0" * 30).decode(),
        "data:image/png," + _PNG,
        # Truncated: the header promises pixels that never come.
        _PNG[: len(_PNG) // 2 // 4 * 4],
    ],
)
def test_a_picture_that_is_not_one_is_refused(picture: str) -> None:
    with pytest.raises(problems.ProblemError) as caught:
        _fit(init_image=picture)

    assert caught.value.problem.code == "invalid_image"


@pytest.mark.parametrize("side", [5000, 30000])
def test_a_picture_too_large_is_refused_before_it_is_decoded(
    side: int,
) -> None:
    with pytest.raises(problems.ProblemError) as caught:
        _fit(init_image=_PNG, ref_images=(_header(side, side),))

    assert caught.value.problem.code == "invalid_image"
    # Pillow itself refuses the largest before it says their size.
    assert "more than 16 MP" in caught.value.problem.detail
    assert side > 10_000 or f"{side}×{side}," in caught.value.problem.detail


def test_pictures_are_made_into_pngs_of_the_size_drawn() -> None:
    fitted = _fit(
        init_image=_JPEG,
        strength=0.5,
        mask_image=_WEBP,
        ref_images=(_picture((2048, 1024)), _picture((300, 200))),
    )

    # Cropped to fill what is drawn, whatever their shape and format.
    assert _size(fitted.init_image) == (512, 384)
    assert _size(fitted.mask_image) == (512, 384)
    # References share 1 MP: a large one shrinks, a small one is kept.
    big, small = (_size(sent) for sent in fitted.ref_images)
    assert big[0] * big[1] <= inference.REFERENCE_PIXELS // 2
    assert big[0] == 2 * big[1]
    assert small == (300, 200)
    assert fitted.strength == 0.5


def test_a_request_without_pictures_is_left_as_it_is() -> None:
    assert _fit(cfg_scale=2) == sdcpp.Inputs(cfg_scale=2)


def test_strength_is_the_models_unless_asked_and_only_with_a_picture() -> None:
    started = inference.image_inputs(_request(init_image=_PNG), "P", _FULL)
    asked = inference.image_inputs(
        _request(init_image=_PNG, strength=0.3), "P", _FULL
    )
    drawn = inference.image_inputs(_request(), "P", _FULL)

    assert (started.strength, asked.strength, drawn.strength) == (
        0.75,
        0.3,
        None,
    )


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
            clip_skip=2,
            flow_shift=3,
            hires={"size": "1024x1024", "steps": 6, "denoise": 0.5},
        ),
        "Painter",
        _FULL,
    )

    assert inputs == sdcpp.Inputs(
        negative_prompt="blur",
        cfg_scale=3,
        # Unasked, the model's declared default: the answer says it.
        guidance=3.5,
        sampler="euler_a",
        scheduler="karras",
        init_image=_JPEG,
        strength=0.4,
        mask_image=_PNG,
        ref_images=(_WEBP, _PNG),
        clip_skip=2,
        flow_shift=3,
        # Scaled down to the native area, as `size` would be.
        hires=sdcpp.Hires(512, 512, 6, 6 / 12.5, "latent"),
    )


def test_a_second_pass_runs_the_steps_comfyui_runs_of_its_schedule() -> None:
    # Every schedule a second pass can ask: sd-server reads the strength
    # as a float32 and makes a schedule of `int(steps / strength)`, one
    # longer if that is `steps` below a strength of 1, then runs its last
    # `steps` steps, as ComfyUI's KSampler runs the last `steps` of
    # `int(steps / denoise)`.
    for steps in range(1, 101):
        schedules = range(1, sdcpp.HIRES_SCHEDULE + 1)
        sent = array.array(
            "f", [sdcpp.hires_strength(steps, s) for s in schedules]
        )
        for schedule, strength in zip(schedules, sent, strict=True):
            made = max(1, int(steps / strength))
            if strength < 1 and made == steps:
                made += 1
            assert 0.0001 <= strength <= 1
            assert made == max(schedule, steps), (steps, schedule)


@pytest.mark.parametrize("denoise", [0.01, 0.07, 0.3, 0.5, 0.75, 0.99, 1.0])
@pytest.mark.parametrize("steps", [1, 2, 4, 7, 8])
def test_a_second_pass_asks_the_schedule_of_its_denoise(
    steps: int, denoise: float
) -> None:
    hires = inference.image_inputs(
        _request(hires={"size": "512x512", "steps": steps, "denoise": denoise}),
        "Painter",
        _FULL,
    ).hires

    assert hires is not None
    made = int(steps / array.array("f", [hires.strength])[0])
    assert max(made, steps) == max(int(steps / denoise), steps)


@pytest.mark.parametrize(
    ("size", "hires", "first", "second"),
    [
        ("512x512", "512x512", (512, 512), (512, 512)),
        ("256x256", "512x512", (256, 256), (512, 512)),
        ("512x512", "1024x1024", (256, 256), (512, 512)),
        ("auto", "1024x512", (352, 352), (720, 352)),
        ("512x256", "2048x1024", (176, 80), (720, 352)),
    ],
)
def test_a_second_pass_scales_both_passes_alike(
    size: str,
    hires: str,
    first: tuple[int, int],
    second: tuple[int, int],
) -> None:
    assert sdcpp.fit_hires(size, hires, 512) == (first, second)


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
            guidance=3.5,
            sampler="euler",
            scheduler="karras",
            init_image="i",
            strength=0.4,
            mask_image="m",
            ref_images=("r",),
            clip_skip=2,
            flow_shift=3.1,
            hires=sdcpp.Hires(768, 512, 6, 0.25, "latent_bicubic"),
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
            "flow_shift": 3.1,
            "sample_method": "euler",
            "scheduler": "karras",
            "guidance": {"txt_cfg": 3, "distilled_guidance": 3.5},
        },
        "vae_tiling_params": {"enabled": False},
        "init_image": "i",
        "strength": 0.4,
        "mask_image": "m",
        "clip_skip": 2,
        "ref_images": ["r"],
        "hires": {
            "enabled": True,
            "upscaler": "latent_bicubic",
            "target_width": 768,
            "target_height": 512,
            "steps": 6,
            "denoising_strength": 0.25,
        },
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


def test_endpoint_asks_more_memory_for_each_reference(
    client: testclient.TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind(client)
    asked = []
    acquire = scheduler.Scheduler.acquire

    async def spy(self: scheduler.Scheduler, spec: Any) -> Any:  # noqa: ANN401
        asked.append(spec)
        return await acquire(self, spec)

    monkeypatch.setattr(scheduler.Scheduler, "acquire", spy)

    for references in (1, 2):
        response = client.post(
            "/v1/images/generations",
            json={
                "model": "image.default",
                "prompt": "a fox",
                "ref_images": [_PNG] * references,
            },
        )
        assert response.status_code == 200, response.text

    assert [spec.placements[0].need.min_mb for spec in asked] == [2500, 4000]


@pytest.mark.parametrize(
    ("machine", "references", "asked", "instead"),
    [
        (
            conftest.make_hardware(
                gpu_total_mb=3584, gpu_budget_mb=3000, cpu_budget_mb=4000
            ),
            2,
            "2 reference pictures",
            "Send at most 1 reference picture.",
        ),
        (
            conftest.make_hardware(
                gpu_total_mb=3584, gpu_budget_mb=2200, cpu_budget_mb=8000
            ),
            1,
            "1 reference picture",
            "Send it without reference pictures.",
        ),
    ],
    ids=["one-fits", "none-fits"],
)
def test_too_many_references_are_refused_saying_how_many_fit(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    references: int,
    asked: str,
    instead: str,
) -> None:
    _bind(client)

    response = client.post(
        "/v1/images/generations",
        json={
            "model": "image.default",
            "prompt": "a fox",
            "ref_images": [_PNG] * references,
        },
    )

    assert response.status_code == 503
    problem = response.json()
    assert problem["code"] == "insufficient_memory"
    assert problem["detail"].startswith(f"Painter cannot take {asked}: ")
    assert problem["detail"].endswith(f" {instead}")
    assert engine.spawned == []


@pytest.mark.parametrize(
    "machine", [conftest.make_hardware(gpu_budget_mb=4000, cpu_budget_mb=5000)]
)
def test_a_refusal_names_no_other_model_to_those_who_may_not_see_it(
    client: testclient.TestClient,
) -> None:
    assert conftest.download(client, "tiny-q8")["status"] == "completed"
    client.put("/roles/chat.default", json={"variant": "tiny-q8"})
    hi = [{"role": "user", "content": "Hi"}]
    client.post(
        "/v1/chat/completions", json={"model": "chat.default", "messages": hi}
    )
    client.post("/loaded/tiny-q8/pin", json={"pinned": True})
    _bind(client)

    response = client.post(
        "/v1/images/generations",
        json={
            "model": "image.default",
            "prompt": "a fox",
            "ref_images": [_PNG, _PNG],
        },
        headers={"X-Bloom-Unnamed": "true"},
    )

    assert response.status_code == 503
    assert "pinned models hold" in response.json()["detail"]
    assert "Tiny" not in response.json()["detail"]


@pytest.mark.parametrize(
    "machine", [conftest.make_hardware(gpu_budget_mb=6000, cpu_budget_mb=20000)]
)
@pytest.mark.parametrize("loaded", [True, False])
def test_more_references_never_move_a_picture_model_to_the_cpu(
    client: testclient.TestClient, loaded: bool
) -> None:
    assert conftest.download(client, "tiny-q8")["status"] == "completed"
    client.put("/roles/chat.default", json={"variant": "tiny-q8"})
    hi = [{"role": "user", "content": "Hi"}]
    client.post(
        "/v1/chat/completions", json={"model": "chat.default", "messages": hi}
    )
    client.post("/loaded/tiny-q8/pin", json={"pinned": True})
    _bind(client)
    picture = {"model": "image.default", "prompt": "a fox"}
    if loaded:
        assert client.post("/v1/images/generations", json=picture).is_success

    response = client.post(
        "/v1/images/generations",
        json={**picture, "ref_images": [_PNG, _PNG]},
    )

    # The CPU could hold it, at minutes a picture: one fewer is the answer,
    # whether or not the model is loaded.
    assert response.status_code == 503
    assert response.json()["detail"].endswith(
        " Send at most 1 reference picture, or unpin a model."
    )
    painters = [
        m for m in client.get("/loaded").json() if m["variant"] == "painter-q4"
    ]
    assert [m["device"] for m in painters] == (["cuda:0"] if loaded else [])


@pytest.mark.parametrize(
    ("references", "advice"),
    [
        (
            2,
            "needs more memory than it was given for 2 reference pictures. "
            "Send at most 1 reference picture, or try again when other "
            "models are idle.",
        ),
        (
            1,
            "needs more memory than it was given for a reference picture. "
            "Send it without one, or try again when other models are idle.",
        ),
    ],
)
def test_a_segment_over_its_budget_is_memory_not_the_prompt(
    client: testclient.TestClient,
    engine: conftest.FakeEngine,
    references: int,
    advice: str,
) -> None:
    _bind(client)
    # As sd-server said it for FLUX.2 klein 4B q8 at a 2.0 GiB budget.
    engine.failure = (
        "line 63, column 14: flux segment 3/27 (flux.double_blocks.1) "
        "failed during weight preparation: device memory precheck on "
        "CUDA0: need 2017.35 MB device / 1709.36 MB budget, available "
        "10996.19 MB device / 1583.37 MB budget"
    )
    body = {
        "model": "image.default",
        "prompt": "a fox",
        "ref_images": [_PNG] * references,
    }

    response = client.post("/v1/images/generations", json=body)
    with client.stream(
        "POST", "/v1/images/generations", json={**body, "stream": True}
    ) as streamed:
        last = [line for line in streamed.iter_lines() if line][-1]

    assert response.status_code == 503
    assert response.json()["code"] == "insufficient_memory"
    assert response.json()["detail"] == f"Painter {advice}"
    assert json.loads(last.removeprefix("data: ")) == {
        "type": "error",
        "code": "insufficient_memory",
        "detail": response.json()["detail"],
    }


@pytest.mark.parametrize(
    "machine", [conftest.make_hardware(gpu_budget_mb=4800, cpu_budget_mb=20000)]
)
def test_on_the_cpu_a_picture_says_what_it_needs_itself(
    client: testclient.TestClient,
) -> None:
    assert conftest.download(client, "tiny-q8")["status"] == "completed"
    client.put("/roles/chat.default", json={"variant": "tiny-q8"})
    hi = [{"role": "user", "content": "Hi"}]
    client.post(
        "/v1/chat/completions", json={"model": "chat.default", "messages": hi}
    )
    client.post("/loaded/tiny-q8/pin", json={"pinned": True})
    _bind(client)
    picture = {"model": "image.default", "prompt": "a fox"}

    notes = []
    for references in (2, 0):
        body = {**picture, "ref_images": [_PNG] * references}
        response = client.post("/v1/images/generations", json=body)
        assert response.status_code == 200, response.text
        notes.append(response.json()["notes"])

    # Loaded on the CPU for two references, then kept there for none.
    assert [n["code"] for n in notes[0]] == ["cpu"]
    assert "at least 3.9 GB" in notes[0][0]["message"]
    assert [n["code"] for n in notes[1]] == ["cpu"]
    assert "at least 2.0 GB" in notes[1][0]["message"]


@pytest.mark.parametrize(
    "machine", [conftest.make_hardware(gpu_budget_mb=6000, cpu_budget_mb=20000)]
)
@pytest.mark.parametrize("stream", [False, True])
def test_a_picture_that_restarted_its_model_says_so(
    client: testclient.TestClient, stream: bool
) -> None:
    assert conftest.download(client, "tiny-q8")["status"] == "completed"
    client.put("/roles/chat.default", json={"variant": "tiny-q8"})
    hi = [{"role": "user", "content": "Hi"}]
    client.post(
        "/v1/chat/completions", json={"model": "chat.default", "messages": hi}
    )
    _bind(client)
    picture = {"model": "image.default", "prompt": "a fox"}
    plain = client.post("/v1/images/generations", json=picture).json()
    assert "restarted" not in [n["code"] for n in plain["notes"]]
    body = {**picture, "ref_images": [_PNG, _PNG], "stream": stream}

    with client.stream("POST", "/v1/images/generations", json=body) as sent:
        lines = [line for line in sent.iter_lines() if line]
    done = json.loads(lines[-1].removeprefix("data: ") if stream else lines[0])

    assert done["notes"][0] == {
        "code": "restarted",
        "message": "Restarting with more memory, which this request needs.",
    }
    again = client.post("/v1/images/generations", json=body | {"stream": False})
    assert "restarted" not in [n["code"] for n in again.json()["notes"]]


def test_endpoint_refuses_a_picture_too_large_before_anything_loads(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client)

    response = client.post(
        "/v1/images/generations",
        json={
            "model": "image.default",
            "prompt": "a fox",
            "ref_images": [_header(20000, 20000)],
        },
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_image"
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

    sent = engine.generations[0]["inputs"]
    assert sent == sdcpp.Inputs(
        negative_prompt="blur",
        cfg_scale=2.5,
        sampler="euler",
        scheduler="discrete",
        init_image=sent.init_image,
        strength=0.5,
    )
    # A PNG made here, of the size drawn; decoded in one piece.
    assert _size(sent.init_image) == (512, 512)
    assert engine.generations[0]["tiled"] is False
    assert {
        name: body[name]
        for name in (
            "cfg_scale",
            "guidance",
            "strength",
            "sampler",
            "scheduler",
            "model",
            "variant",
        )
    } == {
        "cfg_scale": 2.5,
        "guidance": None,
        "strength": 0.5,
        "sampler": "euler",
        "scheduler": "discrete",
        "model": "painter",
        "variant": "painter-q4",
    }


def test_endpoint_draws_a_second_pass_and_answers_its_size(
    client: testclient.TestClient, engine: conftest.FakeEngine
) -> None:
    _bind(client)

    body = client.post(
        "/v1/images/generations",
        json={
            "model": "image.default",
            "prompt": "a fox",
            "size": "256x384",
            "steps": 6,
            "hires": {"size": "512x768", "denoise": 0.5},
        },
    ).json()

    sent = engine.generations[0]
    assert (sent["width"], sent["height"], sent["steps"]) == (208, 304, 6)
    assert sent["inputs"].hires == sdcpp.Hires(416, 624, 6, 6 / 12.5, "latent")
    assert (body["size"], body["steps"]) == ("416x624", 6)
    # Over the native area: both passes drawn smaller, which a note says.
    assert body["notes"] == [
        {
            "code": "scaled",
            "message": "Drawn at 208 × 304, then 416 × 624: the second pass "
            "is kept within what Painter draws well.",
        }
    ]


def test_a_second_pass_within_the_native_area_has_no_note(
    client: testclient.TestClient,
) -> None:
    _bind(client)

    body = client.post(
        "/v1/images/generations",
        json={
            "model": "image.default",
            "prompt": "a fox",
            "size": "256x256",
            "hires": {"size": "512x512", "denoise": 0.5},
        },
    ).json()

    assert body["notes"] == []


@pytest.mark.parametrize(
    "fields",
    [
        {"size": "00x512"},
        {"size": "512x00"},
        {"size": "00x00"},
        {"hires": {"size": "00x512"}},
        {"hires": {"size": "512x0000"}},
    ],
)
def test_a_side_of_0_pixels_is_refused(
    client: testclient.TestClient, fields: dict[str, Any]
) -> None:
    _bind(client)

    response = client.post(
        "/v1/images/generations",
        json={"model": "image.default", "prompt": "a fox", **fields},
    )

    # Refused as invalid, never drawn: it was a division by 0.
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation_failed"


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


class _Refusing:
    """A scheduler that refuses the specs it is given, by name."""

    def __init__(self, *refused: str) -> None:
        self.refused = refused

    def refuses(self, spec: str) -> bool:
        return spec in self.refused


# Two reference pictures and two LoRAs: the spec with one and none, and
# without the LoRAs with two, one and none.
_FEWER = ("one", "none")
_WITHOUT = ("bare-two", "bare-one", "bare-none")


@pytest.mark.parametrize(
    ("refused", "said", "instead"),
    [
        # Only fewer pictures fit.
        (
            ("bare-two",),
            "take 2 reference pictures",
            "Send at most 1 reference picture",
        ),
        # Only fewer LoRAs fit.
        (
            ("one", "none"),
            "draw with Detail and Soft Focus",
            "Draw with fewer LoRAs",
        ),
        # Either fits: the plan cannot tell which, so both are offered.
        (
            (),
            "take 2 reference pictures and draw with Detail and Soft Focus",
            "Send at most 1 reference picture, or draw with fewer LoRAs",
        ),
        # Only fewer of both fits.
        (
            ("one", "none", "bare-two", "bare-one"),
            "take 2 reference pictures and draw with Detail and Soft Focus",
            "Send fewer reference pictures and draw with fewer LoRAs",
        ),
    ],
)
def test_a_refusal_says_which_to_reduce_where_the_plan_can_tell(
    refused: tuple[str, ...], said: str, instead: str
) -> None:
    rt = types.SimpleNamespace(scheduler=_Refusing(*refused))

    found = runtime.Runtime._fewer(
        rt, _FEWER, ["Detail", "Soft Focus"], _WITHOUT
    )

    assert found == (said, instead)


def test_a_refusal_nothing_smaller_helps_says_nothing_of_either() -> None:
    rt = types.SimpleNamespace(scheduler=_Refusing(*_FEWER, *_WITHOUT))

    assert runtime.Runtime._fewer(rt, _FEWER, ["Detail"], _WITHOUT) is None
