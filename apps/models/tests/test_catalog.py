"""Tests of catalog loading: the shipped catalog and error messages."""

import json
import pathlib

import pytest

from app import catalog
from app import config
from tests import conftest


def test_shipped_catalog_loads_with_defaults_for_every_capability() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )

    assert set(shipped.roles) == {
        "chat.default",
        "embed.default",
        "stt.default",
        "tts.default",
        "image.default",
    }
    for model in shipped.models.values():
        for variant in model.variants:
            assert variant.source.revision
            assert all(len(f.sha256) == 64 for f in variant.source.files)
            assert variant.bytes > 0
    assert all(
        m.dimensions for m in shipped.models.values() if m.capability == "embed"
    )


def test_shipped_catalog_names_makers_and_describes_in_one_clause() -> None:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )

    for model in shipped.models.values():
        assert model.maker is not None, model.id
        assert len(model.description) <= 70, model.id
        assert model.details, model.id


def _write(directory: pathlib.Path, name: str, data: object) -> None:
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(json.dumps(data))


def test_invalid_field_names_file_and_model(tmp_path: pathlib.Path) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    broken["models"][0]["variants"][0]["source"]["files"][0]["sha256"] = "x"
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError) as error:
        catalog.load([tmp_path])

    message = str(error.value)
    assert "bad.yaml" in message
    assert "tiny-chat" in message
    assert "sha256" in message


def test_unknown_fields_are_rejected(tmp_path: pathlib.Path) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    broken["models"][0]["colour"] = "blue"
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match="colour"):
        catalog.load([tmp_path])


def test_embedding_model_needs_dimensions(tmp_path: pathlib.Path) -> None:
    broken = json.loads(json.dumps(conftest.CATALOG))
    del broken["models"][2]["dimensions"]
    _write(tmp_path, "bad.yaml", broken)

    with pytest.raises(catalog.CatalogError, match="dimensions"):
        catalog.load([tmp_path])


def test_local_catalog_adds_models_but_not_duplicates(
    tmp_path: pathlib.Path,
) -> None:
    _write(tmp_path / "shipped", "a.yaml", conftest.CATALOG)
    _write(tmp_path / "local", "a.yaml", {"models": conftest.CATALOG["models"]})

    with pytest.raises(catalog.CatalogError, match="defined twice"):
        catalog.load([tmp_path / "shipped", tmp_path / "local"])
    assert catalog.load([tmp_path / "shipped", tmp_path / "missing"]).models


def test_role_tier_must_name_a_known_model_of_its_capability(
    tmp_path: pathlib.Path,
) -> None:
    unknown = {
        "models": [],
        "roles": {
            "chat.default": {"capability": "chat", "tiers": [{"model": "nope"}]}
        },
    }
    mismatched = json.loads(json.dumps(conftest.CATALOG))
    mismatched["roles"]["chat.default"]["tiers"] = [{"model": "embedder"}]
    _write(tmp_path / "one", "a.yaml", unknown)
    _write(tmp_path / "two", "a.yaml", mismatched)

    with pytest.raises(catalog.CatalogError, match="unknown model"):
        catalog.load([tmp_path / "one"])
    with pytest.raises(catalog.CatalogError, match="needs chat"):
        catalog.load([tmp_path / "two"])


def test_invalid_yaml(tmp_path: pathlib.Path) -> None:
    tmp_path.joinpath("bad.yaml").write_text("models: [")

    with pytest.raises(catalog.CatalogError, match="not valid YAML"):
        catalog.load([tmp_path])
