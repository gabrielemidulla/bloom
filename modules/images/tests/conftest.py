"""Fixtures: the Images module, with a fake core answering its painter."""

import pathlib

from bloom_sdk import testing
import pytest

import main


@pytest.fixture
def core(tmp_path: pathlib.Path) -> testing.FakeCore:
    """Runs the module against a fake core, with an empty database."""
    return testing.FakeCore(main.app, tmp_path)
