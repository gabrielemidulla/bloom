"""Fixtures: the Lab, with a fake core answering its slots."""

import pathlib

from bloom_sdk import testing
import pytest

import main


@pytest.fixture
def core(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> testing.FakeCore:
    """Runs the module against a fake core, with an empty database."""
    monkeypatch.setattr(main.app, "module_id", "lab")
    return testing.FakeCore(main.app, tmp_path)
