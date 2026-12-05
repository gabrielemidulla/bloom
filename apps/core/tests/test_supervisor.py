"""Tests of when the supervisor starts modules on its own."""

import asyncio
import pathlib

import pytest

from app import manager_schemas
from app import manifest
from app import registry
from app import sandbox
from app import schemas
from app import security
from app import supervisor

_MANIFEST = """
[project]
name = "{id}"
version = "0.1.0"

[tool.bloom]
manifest = 1
name = "Module"
entrypoint = "main:app"
idle_timeout = {idle_timeout}
"""


def _module(module_id: str, idle_timeout: int) -> registry.Installed:
    text = _MANIFEST.format(id=module_id, idle_timeout=idle_timeout)
    return registry.Installed(
        id=module_id,
        path=pathlib.Path(module_id),
        builtin=False,
        manifest=manifest.parse(text),
        manifest_errors=[],
    )


def _completed(variant: str) -> manager_schemas.Download:
    return manager_schemas.Download.model_validate(
        {
            "id": f"download-{variant}",
            "model": "tiny",
            "variant": variant,
            "status": "completed",
            "bytes_total": 1,
            "bytes_done": 1,
            "started_at": "2026-12-05T12:00:00Z",
        }
    )


def _supervisor(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    started: list[str],
) -> supervisor.Supervisor:
    """Returns a supervisor that records starts instead of making them."""
    info = schemas.SandboxInfo(
        tier=schemas.SandboxTier.UNSANDBOXED,
        landlock_abi=0,
        unconfined_network=False,
        third_party_allowed=True,
        warnings=[],
    )
    modules = supervisor.Supervisor(
        tmp_path, "http://core", lambda *_: None, sandbox.Sandbox(info)
    )

    async def acquire(module: registry.Installed) -> None:
        started.append(module.id)

    monkeypatch.setattr(modules, "acquire", acquire)
    monkeypatch.setattr(modules, "release", lambda module_id: None)
    return modules


def test_always_on_module_starts_when_its_downloads_finish(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []
    modules = _supervisor(tmp_path, monkeypatch, started)
    always_on, on_demand = _module("always", 0), _module("lazy", 600)

    async def finish_downloads() -> list[str]:
        for module in (always_on, on_demand):
            modules.set_enabled(module.id, True)
            modules.wait_for_downloads(module, {"a", "b"})
        modules.download_finished(_completed("a"))
        await asyncio.sleep(0)
        after_one = list(started)
        modules.download_finished(_completed("b"))
        await asyncio.sleep(0)
        return after_one

    after_one = asyncio.run(finish_downloads())

    assert after_one == []
    assert started == ["always"]


def test_start_if_always_on_skips_disabled_and_waiting_modules(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []
    modules = _supervisor(tmp_path, monkeypatch, started)
    disabled, waiting, ready = (_module(n, 0) for n in ("off", "wait", "on"))
    modules.set_enabled("wait", True)
    modules.wait_for_downloads(waiting, {"a"})
    modules.set_enabled("on", True)

    for module in (disabled, waiting, ready):
        asyncio.run(modules.start_if_always_on(module))

    assert started == ["on"]


@pytest.mark.parametrize(
    ("confined", "peer_uid", "found"),
    [
        (True, 1_900_000_001, "victim"),
        (True, 1_900_000_002, None),
        (True, None, None),
        (False, None, "victim"),
    ],
)
def test_sandboxed_module_token_works_only_from_its_own_user(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    confined: bool,
    peer_uid: int | None,
    found: str | None,
) -> None:
    modules = _supervisor(tmp_path, monkeypatch, [])
    monkeypatch.setattr(
        type(modules.sandbox), "confined", property(lambda _: confined)
    )
    modules.set_account("victim", 1_900_000_001, None)
    modules._tokens[security.hash_token("token")] = "victim"  # noqa: SLF001

    assert modules.module_for_token("token", peer_uid) == found
    assert modules.module_for_token("other", 1_900_000_001) is None
