"""Tests of the state database."""

import datetime
import pathlib

import pydantic

from app import state


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def test_binding_round_trip_keeps_the_key_out_of_the_json(
    tmp_path: pathlib.Path,
) -> None:
    store = state.Store(tmp_path / "state.db")
    binding = state.Binding(
        role="notes.cloud",
        capability="chat",
        external=state.External(
            base_url="https://upstream.test/v1",
            model="gpt",
            api_key=pydantic.SecretStr("secret"),
        ),
        updated_at=_now(),
    )

    store.put_binding(binding)
    reopened = state.Store(tmp_path / "state.db")
    loaded = reopened.binding("notes.cloud")

    assert loaded is not None
    assert loaded.external is not None
    assert loaded.external.api_key is not None
    assert loaded.external.api_key.get_secret_value() == "secret"
    assert "secret" not in binding.model_dump_json()
    assert list(reopened.bindings()) == ["notes.cloud"]


def test_put_replaces_and_delete_reports_existence(
    tmp_path: pathlib.Path,
) -> None:
    store = state.Store(tmp_path / "state.db")
    first = state.Binding(
        role="a.b",
        capability="chat",
        model="m",
        variant="v1",
        updated_at=_now(),
    )

    store.put_binding(first)
    store.put_binding(first.model_copy(update={"variant": "v2"}))

    assert store.binding("a.b").variant == "v2"
    assert store.delete_binding("a.b") is True
    assert store.delete_binding("a.b") is False
    assert store.binding("a.b") is None


def test_measurements_are_per_device_kind_and_context(
    tmp_path: pathlib.Path,
) -> None:
    store = state.Store(tmp_path / "state.db")

    store.record_measurement("v", "cuda", 8192, 900)
    store.record_measurement("v", "cuda", 8192, 850)
    store.record_measurement("v", "cpu", 8192, 1200)

    assert store.measured_mb("v", "cuda", 8192) == 850
    assert store.measured_mb("v", "cpu", 8192) == 1200
    assert store.measured_mb("v", "cuda", 4096) is None
