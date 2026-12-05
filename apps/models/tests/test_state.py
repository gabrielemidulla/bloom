"""Tests of the state database."""

import datetime
import json
import pathlib
import sqlite3

import pytest

from app import state


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def test_provider_round_trip_keeps_the_key_apart(
    tmp_path: pathlib.Path,
) -> None:
    store = state.Store(tmp_path / "state.db")
    provider = state.Provider(
        id="openai",
        kind="openai",
        name="OpenAI",
        base_url="https://api.openai.com/v1",
        models=[state.RemoteModel(model="gpt-x", name="GPT X")],
    )

    store.put_provider(provider, b"sealed")
    store.put_provider(provider.model_copy(update={"name": "Work"}))
    reopened = state.Store(tmp_path / "state.db")

    assert reopened.provider("openai").name == "Work"
    assert reopened.provider_key("openai") == b"sealed"
    assert list(reopened.providers()) == ["openai"]
    reopened.delete_provider("openai")
    assert reopened.provider("openai") is None


def test_a_remote_binding_names_its_provider() -> None:
    binding = state.Binding(
        role="a.b",
        capability="chat",
        variant="openrouter:org/model:free",
        updated_at=_now(),
    )

    assert binding.remote == ("openrouter", "org/model:free")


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


def test_footprints_are_per_device_kind_and_context(
    tmp_path: pathlib.Path,
) -> None:
    store = state.Store(tmp_path / "state.db")

    store.record_footprint("v", "cuda", 8192, 900)
    store.record_footprint("v", "cuda", 8192, 850)
    store.record_footprint("v", "cpu", 8192, 1200)

    assert store.footprint_mb("v", "cuda", 8192) == 850
    assert store.footprint_mb("v", "cpu", 8192) == 1200
    assert store.footprint_mb("v", "cuda", 4096) is None


def test_old_measurements_are_dropped(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "state.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE measurements (variant TEXT, device_kind TEXT, "
            "context INTEGER, memory_mb INTEGER)"
        )
        connection.execute(
            "INSERT INTO measurements VALUES ('v', 'cuda', 0, 4433)"
        )

    store = state.Store(path)

    with sqlite3.connect(path) as connection:
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    assert ("measurements",) not in tables
    assert store.footprint_mb("v", "cuda", 0) is None


def test_old_external_bindings_go_with_their_plaintext_keys(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "state.db"
    kept = state.Binding(
        role="a.local",
        capability="chat",
        model="m",
        variant="v",
        updated_at=_now(),
    )
    old = {
        "role": "a.ext",
        "capability": "chat",
        "variant": None,
        "external": {"base_url": "https://x.test/v1", "model": "m"},
        "origin": "admin",
        "updated_at": _now().isoformat(),
    }
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE roles (role TEXT PRIMARY KEY, binding TEXT NOT NULL, "
            "api_key TEXT)"
        )
        connection.execute(
            "INSERT INTO roles VALUES (?, ?, ?)",
            ("a.ext", json.dumps(old), "sk-old-plaintext-key"),
        )
        connection.execute(
            "INSERT INTO roles VALUES (?, ?, NULL)",
            ("a.local", kept.model_dump_json()),
        )

    store = state.Store(path)

    assert list(store.bindings()) == ["a.local"]
    with sqlite3.connect(path) as connection:
        columns = [r[1] for r in connection.execute("PRAGMA table_info(roles)")]
    assert columns == ["role", "binding"]
    assert b"sk-old-plaintext-key" not in path.read_bytes()
    assert "a.ext was bound to an external server" in caplog.text
    assert "None" not in caplog.text


def test_an_empty_key_removes_it(tmp_path: pathlib.Path) -> None:
    store = state.Store(tmp_path / "state.db")
    provider = state.Provider(
        id="p", kind="openai_compatible", name="P", base_url="https://p.test"
    )
    store.put_provider(provider, b"sealed")

    store.put_provider(provider, b"")

    assert store.provider_key("p") is None
