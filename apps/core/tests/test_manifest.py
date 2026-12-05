"""Tests of module manifest parsing."""

import pytest

from app import manifest

_VALID = """
[project]
name = "voice-notes"
version = "0.1.0"
description = "Record a thought."
dependencies = ["bloom-sdk"]

[tool.bloom]
manifest = 1
name = "Voice notes"
icon = "mic"
entrypoint = "main:app"
permissions = ["models", "events"]
idle_timeout = 0

[tool.bloom.ui]
entry = "ui/index.html"

[[tool.bloom.models]]
slot = "summarizer"
capability = "chat"
features = ["json_schema"]
tiers = [{ min_vram_gb = 8, model = "big" }, { device = "cpu", model = "s" }]
"""


def _problems(text: str) -> list[str]:
    with pytest.raises(manifest.ManifestError) as error:
        manifest.parse(text)
    return error.value.problems


def test_valid_manifest() -> None:
    parsed = manifest.parse(_VALID)

    assert parsed.id == "voice-notes"
    assert parsed.bloom.idle_timeout == 0
    assert parsed.bloom.models[0].tiers[1].device == "cpu"
    assert parsed.bloom.models[0].required is True


def test_unknown_field_suggests_the_right_one() -> None:
    problems = _problems(_VALID.replace("idle_timeout", "idle_timout"))

    assert problems == [
        "tool.bloom has an unknown field 'idle_timout'. Did you mean "
        "'idle_timeout'?"
    ]


def test_unknown_field_in_nested_table() -> None:
    problems = _problems(_VALID.replace("min_vram_gb", "vram"))

    assert problems[0].startswith(
        "tool.bloom.models[0].tiers[0] has an unknown field 'vram'."
    )


def test_ui_has_no_dev_url() -> None:
    problems = _problems(
        _VALID.replace(
            'entry = "ui/index.html"',
            'entry = "ui/index.html"\ndev_url = "http://localhost:5173"',
        )
    )

    assert problems[0].startswith(
        "tool.bloom.ui has an unknown field 'dev_url'."
    )


def test_ui_is_for_everyone_unless_marked_advanced() -> None:
    advanced = manifest.parse(
        _VALID.replace(
            'entry = "ui/index.html"',
            'entry = "ui/index.html"\nadvanced = true',
        )
    )

    assert manifest.parse(_VALID).bloom.ui.advanced is False
    assert advanced.bloom.ui.advanced is True


def test_ui_built_for_another_sdk_says_to_rebuild() -> None:
    problems = _problems(
        _VALID.replace(
            'entry = "ui/index.html"', 'entry = "ui/index.html"\nsdk = 2'
        )
    )

    assert problems[0].startswith("tool.bloom.ui.sdk:")
    assert "rebuild the UI" in problems[0]


def test_invalid_id_explains_the_rule() -> None:
    problems = _problems(_VALID.replace('"voice-notes"', '"Voice_Notes"'))

    assert problems[0].startswith("project.name:")
    assert "lowercase letters, digits and dashes" in problems[0]


def test_every_problem_is_reported() -> None:
    text = _VALID.replace('"chat"', '"llm"').replace("main:app", "main")

    problems = _problems(text)

    assert [problem.split(":")[0] for problem in problems] == [
        "tool.bloom.entrypoint",
        "tool.bloom.models[0].capability",
    ]
    assert "Use 'module:attribute'" in problems[0]
    assert "'chat', 'embed', 'stt', 'tts' or 'image'" in problems[1]


def test_missing_bloom_table() -> None:
    problems = _problems('[project]\nname = "x"\nversion = "1"\n')

    assert "no [tool.bloom] table" in problems[0]


def test_invalid_toml() -> None:
    assert "not valid TOML" in _problems("[project")[0]


def test_sandbox_has_conservative_defaults() -> None:
    box = manifest.parse(_VALID).bloom.sandbox

    assert box.network == []
    assert (box.memory_mb, box.pids, box.disk_mb) == (1024, 256, 2048)


def test_sandbox_declares_hosts_and_limits() -> None:
    text = (
        f"{_VALID}\n[tool.bloom.sandbox]\n"
        'network = ["api.example.com", "*.huggingface.co", "*"]\n'
        "memory_mb = 4096\n"
    )

    box = manifest.parse(text).bloom.sandbox

    assert box.network == ["api.example.com", "*.huggingface.co", "*"]
    assert box.memory_mb == 4096  # noqa: PLR2004


@pytest.mark.parametrize(
    "host",
    [
        "https://api.example.com",
        "api.example.com:443",
        "api.example.com/v1",
        "API.example.com",
        "localhost",
        "*.com.",
        "**.example.com",
    ],
)
def test_sandbox_hosts_are_names_only(host: str) -> None:
    text = f'{_VALID}\n[tool.bloom.sandbox]\nnetwork = ["{host}"]\n'

    problems = _problems(text)

    assert problems[0].startswith("tool.bloom.sandbox.network[0]: Invalid")
    assert "Write host names only" in problems[0]


def test_sandbox_limits_have_floors_and_known_fields() -> None:
    text = f"{_VALID}\n[tool.bloom.sandbox]\npids = 4\nmemory = 64\n"

    problems = _problems(text)

    assert problems[0].startswith("tool.bloom.sandbox.pids:")
    assert "Did you mean 'memory_mb'?" in problems[1]
