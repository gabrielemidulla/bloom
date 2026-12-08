"""Tests of modules: install, enable, proxy, UI, settings and supervision.

They run the `probe` fixture module as a real process, installed from its
local path; it calls core back for settings, models and events.
"""

import asyncio
from collections.abc import Callable, Collection, Iterator
import dataclasses
import json
import os
import pathlib
import subprocess
import time

import httpx
import pytest
from sqlalchemy import orm
from websockets.sync import client as ws_client

from app import db
from app import main
from app import manager_schemas
from app import manifest
from app import model_manager
from app import models
from app import registry
from app import schemas
from tests import conftest
from tests import fake_models

_PROBE = "/api/v1/modules/probe"


def _status(client: httpx.Client, module_id: str = "probe") -> str:
    return client.get(f"/api/v1/modules/{module_id}").json()["status"]


_wait_for = conftest.wait_for


@pytest.fixture(scope="module", autouse=True)
def probe() -> Iterator[None]:
    """Installs and enables the probe module for the tests of this file."""
    conftest.install_probe()
    yield


def test_modules_lists_builtin_and_installed(member: httpx.Client) -> None:
    modules = {m["id"]: m for m in member.get("/api/v1/modules").json()}

    assert modules["images"]["builtin"] is True
    assert modules["images"]["has_ui"] is True
    assert modules["images"]["advanced"] is False
    assert modules["probe"]["builtin"] is False
    assert modules["probe"]["permissions"] == ["models", "events", "tools"]
    assert [s["slot"] for s in modules["probe"]["models"]] == [
        "writer",
        "ears",
    ]


def test_install_refuses_duplicate_and_missing_sources(
    admin: httpx.Client,
) -> None:
    duplicate = admin.post(
        "/api/v1/modules", json={"source": str(conftest.FIXTURES / "probe")}
    )
    missing = admin.post("/api/v1/modules", json={"source": "/nowhere"})

    assert duplicate.status_code == httpx.codes.CONFLICT
    assert duplicate.json()["code"] == "module_exists"
    assert "already installed" in duplicate.json()["detail"]
    assert missing.json()["code"] == "source_not_found"


def _repository(path: pathlib.Path, files: dict[str, str]) -> str:
    """Makes a repository of one commit; returns its file:// URL."""
    for name, text in files.items():
        (path / name).write_text(text)
    for command in (
        ["init", "--quiet"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"],
    ):
        subprocess.run(["git", *command], cwd=path, check=True)
    return path.as_uri()


@pytest.mark.parametrize(
    ("source", "ref", "expected"),
    [
        ("file:///nowhere", "", (422, "source_not_found")),
        ("REPO", "no-such-branch", (422, "source_not_found")),
        ("REPO", "", (422, "not_a_module")),
        ("https://bloom-test.invalid/a.git", "", (502, "source_unreachable")),
        (str(conftest.FIXTURES / "probe"), "main", (422, "ref_not_allowed")),
    ],
)
def test_install_says_why_it_failed_and_never_quotes_git(
    admin: httpx.Client,
    tmp_path: pathlib.Path,
    source: str,
    ref: str,
    expected: tuple[int, str],
) -> None:
    if source == "REPO":
        source = _repository(tmp_path, {"README.md": "Not a module."})

    response = admin.post(
        "/api/v1/modules", json={"source": source, "ref": ref}
    )

    assert (response.status_code, response.json()["code"]) == expected
    assert "fatal" not in response.json()["detail"]
    assert response.json()["detail"].endswith(".")


@pytest.mark.parametrize(
    ("output", "code"),
    [
        (
            "fatal: could not read Username for 'https://github.com': "
            "terminal prompts disabled",
            "source_forbidden",
        ),
        (
            "fatal: unable to access 'https://h/a.git/': The requested URL "
            "returned error: 403",
            "source_forbidden",
        ),
        ("remote: Repository not found.", "source_not_found"),
        (
            "fatal: repository 'https://h/a.git/' not found",
            "source_not_found",
        ),
        ("sh: 1: git: not found", "install_failed"),
        (
            "fatal: unable to access 'https://h/a.git/': Failed to connect "
            "to h port 443",
            "source_unreachable",
        ),
        ("fatal: something new", "install_failed"),
    ],
)
def test_a_git_failure_is_said_in_bloom_words(output: str, code: str) -> None:
    error = registry.git_failure("https://h/a.git", "", output)

    assert error.code == code
    assert "fatal" not in str(error)
    assert "'https" not in str(error)
    assert "git:" not in str(error)
    assert str(error).endswith(".")


def test_a_password_in_a_git_address_is_never_repeated(
    admin: httpx.Client, caplog: pytest.LogCaptureFixture
) -> None:
    source = "https://u:SECRET@bloom-test.invalid/a.git"

    response = admin.post("/api/v1/modules", json={"source": source})
    call = admin.post(
        "/api/v1/tools/core.install_module/calls",
        json={"args": {"source": source}},
    ).json()

    assert response.json()["code"] == "source_unreachable"
    assert "bloom-test.invalid" in response.json()["detail"]
    for said in (response.text, str(call), caplog.text):
        assert "SECRET" not in said
    assert call["status"] == "error"
    assert call["target"] == "bloom-test.invalid/a"


def test_public_url_keeps_all_but_the_user_and_password() -> None:
    assert (
        registry.public_url("https://u:p@Host.example:8443/o/r.git?x=1")
        == "https://host.example:8443/o/r.git?x=1"
    )
    assert registry.public_url("https://h/o/r.git") == "https://h/o/r.git"
    assert registry.public_url("/srv/module") == "/srv/module"


def test_members_cannot_manage_modules(member: httpx.Client) -> None:
    for response in (
        member.post(f"{_PROBE}/enable"),
        member.post(f"{_PROBE}/disable"),
        member.get(f"{_PROBE}/logs"),
        member.get(f"{_PROBE}/settings"),
    ):
        assert response.status_code == httpx.codes.FORBIDDEN


def test_enable_binds_planned_roles_and_downloads(admin: httpx.Client) -> None:
    response = admin.post(f"{_PROBE}/enable")

    assert response.json()["status"] == "running"
    assert _changes() == [
        ("POST", "/plan"),
        ("PUT", "/roles/probe.writer"),
        ("PUT", "/roles/probe.ears"),
    ]
    # A read from an earlier test's background task may land first.
    plan_body = next(
        body for _, path, body in fake_models.calls if path == "/plan"
    )
    assert plan_body["slots"][1] == {
        "role": "probe.ears",
        "capability": "stt",
        "features": [],
        "required": False,
        "local_only": True,
        "tiers": [],
    }
    assert (
        "PUT",
        "/roles/probe.writer",
        {"variant": "tiny-q4", "origin": "auto"},
    ) in fake_models.calls


def _changes() -> list[tuple[str, str]]:
    """Returns the requests to the model manager other than reads."""
    return [
        (method, path)
        for method, path, _ in fake_models.calls
        if method != "GET"
    ]


def test_plan_is_a_dry_run(admin: httpx.Client) -> None:
    fake_models.unsatisfiable.add("probe.ears")

    plan = admin.get(f"{_PROBE}/plan").json()

    assert plan["can_enable"] is True
    assert plan["disk_free_bytes"] == fake_models.storage()["disk_free_bytes"]
    writer, ears = plan["slots"]
    assert writer["status"] == "ready"
    assert writer["model_name"] == "Tiny"
    assert writer["shared_with"] == ["chat.default"]
    assert ears["status"] == "unsatisfied"
    assert ears["reason"] == "Nothing fits."
    assert _changes() == [("POST", "/plan")]


def test_an_image_slot_says_what_its_model_can_do() -> None:
    image = manager_schemas.ImageDefaults(
        size=512, steps=4, max_steps=8, samplers=["euler"], ref_images=2
    )
    painter = manager_schemas.Model.model_validate(
        {
            **fake_models.catalog()["models"][0],
            "id": "painter",
            "capability": "image",
            "image": image.model_dump(),
        }
    )
    found = manager_schemas.SlotPlan(
        role="probe.painter",
        status="ok",
        model="painter",
        variant="painter-q4",
        downloaded=True,
        reason="Fits.",
    )

    planned = model_manager._slot_plan(
        manifest.ModelSlot(slot="painter", capability="image"),
        found,
        {"painter": painter},
        {},
    )

    assert planned.image == image
    assert planned.model_name == "Tiny"


def test_enable_waits_for_required_downloads(admin: httpx.Client) -> None:
    fake_models.downloaded.clear()

    enabled = admin.post(f"{_PROBE}/enable").json()
    waiting = admin.get("/api/modules/probe/whoami")
    fake_models.finish_download("tiny-q4")
    _wait_for(admin, "idle")
    started = admin.get("/api/modules/probe/whoami")

    assert enabled["status"] == "downloading"
    assert "tiny-q4" in enabled["status_reason"]
    assert ("POST", "/downloads", {"variant": "tiny-q4"}) in fake_models.calls
    assert waiting.status_code == httpx.codes.SERVICE_UNAVAILABLE
    assert started.status_code == httpx.codes.OK


def test_members_see_download_progress(
    admin: httpx.Client, member: httpx.Client
) -> None:
    fake_models.downloaded.clear()

    admin.post(f"{_PROBE}/enable")
    started = member.get(_PROBE).json()["download"]
    fake_models.progress_download("tiny-q4", 4)
    deadline = time.monotonic() + 10
    while (progress := member.get(_PROBE).json()["download"]) == started:
        assert time.monotonic() < deadline, progress
        time.sleep(0.1)
    fake_models.finish_download("tiny-q4")
    _wait_for(member, "idle")

    assert started == {"bytes_done": 0, "bytes_total": 10}
    assert progress == {"bytes_done": 4, "bytes_total": 10}
    assert member.get(_PROBE).json()["download"] is None


def test_failed_download_blocks_module(admin: httpx.Client) -> None:
    fake_models.downloaded.clear()

    admin.post(f"{_PROBE}/enable")
    fake_models.finish_download("tiny-q4", "failed", "disk full")
    _wait_for(admin, "blocked")
    blocked = admin.get(_PROBE).json()
    fake_models.downloaded.add("tiny-q4")
    enabled = admin.post(f"{_PROBE}/enable").json()

    assert "disk full" in blocked["status_reason"]
    assert enabled["status"] == "running"


def test_enable_blocks_on_unsatisfied_required_slot(
    admin: httpx.Client,
) -> None:
    fake_models.unsatisfiable.add("probe.writer")

    blocked = admin.post(f"{_PROBE}/enable").json()
    proxied = admin.get("/api/modules/probe/whoami")
    fake_models.unsatisfiable.clear()
    enabled = admin.post(f"{_PROBE}/enable").json()

    assert blocked["status"] == "blocked"
    assert "writer: Nothing fits." in blocked["status_reason"]
    assert proxied.status_code == httpx.codes.SERVICE_UNAVAILABLE
    assert enabled["status"] == "running"


def test_proxy_tells_module_who_calls(member: httpx.Client) -> None:
    response = member.get(
        "/api/modules/probe/whoami?x=1",
        headers={"X-Bloom-User-Role": "admin"},
    )

    seen = response.json()
    assert seen["user"]["name"] == "Bob Müller"
    assert seen["user"]["email"] == "bob@example.com"
    assert seen["user"]["role"] == "member"
    assert "cookie" not in seen["headers"]
    assert seen["headers"]["x-bloom-user-name"] == "Bob%20M%C3%BCller"
    assert response.headers["access-control-allow-origin"] == "*"


def test_proxy_requires_a_user(client: httpx.Client) -> None:
    response = client.get("/api/modules/probe/whoami")

    assert response.status_code == httpx.codes.UNAUTHORIZED
    # A module UI must be able to read the error, from its opaque origin.
    assert response.headers["access-control-allow-origin"] == "*"


def test_ui_token_works_only_for_its_module(
    member: httpx.Client, client: httpx.Client
) -> None:
    minted = member.post(f"{_PROBE}/ui-token").json()
    bearer = {"Authorization": f"Bearer {minted['token']}"}

    own = client.get("/api/modules/probe/whoami", headers=bearer)
    other = client.get("/api/modules/images/generations", headers=bearer)
    api = client.get("/api/v1/auth/me", headers=bearer)
    forged = client.get(
        "/api/modules/probe/whoami",
        headers={"Authorization": f"Bearer {minted['token']}x"},
    )

    assert own.json()["user"]["email"] == "bob@example.com"
    assert "authorization" not in own.json()["headers"]
    assert other.status_code == httpx.codes.UNAUTHORIZED
    assert api.status_code == httpx.codes.UNAUTHORIZED
    assert forged.status_code == httpx.codes.UNAUTHORIZED


def test_ui_token_needs_an_enabled_module(admin: httpx.Client) -> None:
    response = admin.post("/api/v1/modules/images/ui-token")

    assert response.json()["code"] == "module_not_enabled"


def test_preflight_allows_module_ui_calls(client: httpx.Client) -> None:
    response = client.options(
        "/api/modules/probe/whoami",
        headers={
            "Origin": "null",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization",
        },
    )

    assert response.status_code == httpx.codes.NO_CONTENT
    assert response.headers["access-control-allow-origin"] == "*"
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "Authorization" in response.headers["access-control-allow-headers"]


def test_ui_files_are_sandboxed(client: httpx.Client) -> None:
    index = client.get("/modules/probe/ui/")
    root = client.get("/modules/probe/ui")
    escape = client.get("/modules/probe/ui/..%2Fsecret.txt")
    missing = client.get("/modules/probe/ui/nothing.js")

    assert index.text.startswith("<!doctype html>")
    # Must match the iframe's `sandbox` in apps/web/app/bridge/module-frame.tsx.
    assert index.headers["content-security-policy"] == (
        "sandbox allow-scripts allow-forms allow-downloads allow-popups"
        " allow-popups-to-escape-sandbox"
    )
    assert index.headers["access-control-allow-origin"] == "*"
    assert root.status_code == httpx.codes.TEMPORARY_REDIRECT
    assert escape.status_code == httpx.codes.NOT_FOUND
    assert missing.status_code == httpx.codes.NOT_FOUND


def test_settings_of_an_idle_module_do_not_start_it(
    admin: httpx.Client,
) -> None:
    # Enabling installs the code and starts the module once.
    admin.post(f"{_PROBE}/enable")
    _wait_for(admin, "idle")

    settings = admin.get(f"{_PROBE}/settings").json()

    assert settings["schema"]["properties"]["count"]["minimum"] == 0
    assert _status(admin) == "idle"


def test_settings_are_validated_and_reach_the_module(
    admin: httpx.Client,
) -> None:
    initial = admin.get(f"{_PROBE}/settings").json()
    invalid = admin.put(f"{_PROBE}/settings", json={"count": -1})
    valid = admin.put(f"{_PROBE}/settings", json={"count": 3})
    seen = admin.get("/api/modules/probe/whoami").json()["settings"]

    assert initial["schema"]["properties"]["count"]["minimum"] == 0
    assert invalid.json()["code"] == "validation_failed"
    assert invalid.json()["errors"][0]["loc"] == ["body", "count"]
    assert valid.json()["values"] == {"count": 3}
    assert seen == {"count": 3}


def test_module_calls_models_by_slot(admin: httpx.Client) -> None:
    chat = admin.post("/api/modules/probe/chat").json()
    transcript = admin.post("/api/modules/probe/transcribe").json()
    unknown = admin.post("/api/modules/probe/chat-unknown")

    assert chat == {"text": "model=probe.writer"}
    assert transcript == {"text": "model=probe.ears bytes=4"}
    assert unknown.status_code == httpx.codes.BAD_GATEWAY
    assert unknown.json()["code"] == "unknown_slot"


def test_module_learns_its_slots_context_window(admin: httpx.Client) -> None:
    seen = admin.get("/api/modules/probe/context").json()
    plan = admin.get(f"{_PROBE}/plan").json()

    assert seen == {"tokens": 4096}
    assert plan["slots"][0]["context"] == seen["tokens"]


@pytest.mark.parametrize(
    ("family", "supported", "loras"),
    [
        ("sdxl", True, ["paper-cut"]),
        # Takes LoRAs, but the library has only SDXL ones: none fit.
        ("flux2-klein-4b", True, []),
        ("sd3", False, []),
        (None, False, []),
    ],
)
def test_module_learns_the_loras_its_slot_model_takes(
    admin: httpx.Client,
    monkeypatch: pytest.MonkeyPatch,
    family: str | None,
    supported: bool,
    loras: list[str],
) -> None:
    monkeypatch.setattr(fake_models, "tiny_family", family)
    klein = {"id": "flux2-klein-4b", "name": "FLUX.2 klein 4B", "loras": True}
    families = [*fake_models._settings["families"], klein]  # noqa: SLF001
    monkeypatch.setitem(fake_models._settings, "families", families)  # noqa: SLF001

    seen = admin.get("/api/modules/probe/loras").json()

    assert seen["family"] == family
    assert seen["supported"] is supported
    assert (seen["why_not"] is None) is supported
    assert [lora["id"] for lora in seen["loras"]] == loras


def test_a_slot_a_worker_serves_takes_the_workers_model_and_library(
    admin: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fake_models, "worker_family", "sdxl")

    plan = admin.get(f"{_PROBE}/plan").json()
    seen = admin.get("/api/modules/probe/loras").json()

    slot = plan["slots"][0]
    assert slot["model_name"] == "SDXL"
    assert slot["image"] == {
        **slot["image"],
        "size": 1024,
        "steps": 20,
        "max_steps": 50,
    }
    assert slot["remote"]["kind"] == "bloom"
    assert seen["family"] == "sdxl"
    assert [lora["id"] for lora in seen["loras"]] == ["worker-watercolour"]


def test_a_worker_family_this_bloom_does_not_know_takes_no_loras(
    admin: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A newer worker may name a family this Bloom's table lacks.
    monkeypatch.setattr(fake_models, "worker_family", "sd9-turbo")

    response = admin.get("/api/modules/probe/loras")

    assert response.is_success, response.text
    assert response.json()["supported"] is False
    assert response.json()["loras"] == []


def test_module_without_models_permission_is_not_told_its_models(
    admin: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    module_registry = main.app.state.registry
    found = module_registry.get
    probe = found("probe")
    bloom = probe.manifest.bloom.model_copy(update={"permissions": ["events"]})
    without = dataclasses.replace(
        probe, manifest=probe.manifest.model_copy(update={"bloom": bloom})
    )
    monkeypatch.setattr(
        module_registry,
        "get",
        lambda module_id: without if module_id == "probe" else found(module_id),
    )

    seen = admin.get("/api/modules/probe/context").json()
    loras = admin.get("/api/modules/probe/loras").json()

    assert seen == {"code": "permission_missing", "status": 403}
    assert loras == seen


def test_module_token_reaches_nothing_else(admin: httpx.Client) -> None:
    whoami = admin.get("/api/modules/probe/whoami").json()
    assert "x-bloom-module-token" not in whoami["headers"]

    response = admin.get(
        "/api/v1/module/settings", headers={"Authorization": "Bearer nope"}
    )

    assert response.json()["code"] == "module_token_required"


def test_module_events_reach_their_user_only(
    admin: httpx.Client, member: httpx.Client
) -> None:
    def first_module_event(client: httpx.Client) -> list[str]:
        with client.stream("GET", "/api/v1/events", timeout=5) as stream:
            lines: list[str] = []
            client.post("/api/modules/probe/publish")
            for line in stream.iter_lines():
                lines.append(line)
                if line.startswith("data:") and "module.event" in line:
                    return lines
        return lines

    lines = first_module_event(member)

    event = json.loads(lines[-1].removeprefix("data:"))
    assert "event: module.event" in lines
    assert event["data"] == {
        "module": "probe",
        "name": "probe.ping",
        "data": {"n": 1},
    }


def test_websocket_reaches_module(member: httpx.Client) -> None:
    token = member.post(f"{_PROBE}/ui-token").json()["token"]
    url = conftest.CORE_URL.replace("http", "ws")
    bob = member.get("/api/v1/auth/me").json()

    with ws_client.connect(
        f"{url}/api/modules/probe/ws?access_token={token}"
    ) as socket:
        socket.send("hi")
        answer = socket.recv(timeout=10)

    assert answer == f"{bob['id']}:hi"


def test_idle_module_stops_and_restarts_on_demand(
    admin: httpx.Client,
) -> None:
    admin.get("/api/modules/probe/whoami")
    _wait_for(admin, "idle")

    response = admin.get("/api/modules/probe/whoami")

    assert response.status_code == httpx.codes.OK
    assert _status(admin) == "running"


def test_crashing_module_is_restarted_then_given_up(
    admin: httpx.Client,
) -> None:
    for _ in range(3):
        admin.post("/api/modules/probe/crash")
        _wait_for(admin, "running")
    admin.post("/api/modules/probe/crash")
    _wait_for(admin, "failed")
    failed = admin.get(_PROBE).json()
    logs = admin.get(f"{_PROBE}/logs", params={"limit": 50}).json()["lines"]
    enabled = admin.post(f"{_PROBE}/enable").json()

    assert "4 times in a row" in failed["status_reason"]
    assert any("crashed (exit code 3)" in line for line in logs)
    assert enabled["status"] == "running"


def test_disabled_module_is_stopped_and_unreachable(
    admin: httpx.Client,
) -> None:
    disabled = admin.post(f"{_PROBE}/disable").json()
    proxied = admin.get("/api/modules/probe/whoami")
    enabled = admin.post(f"{_PROBE}/enable").json()

    assert disabled["status"] == "disabled"
    assert proxied.json()["code"] == "module_unavailable"
    assert enabled["status"] == "running"


def test_modules_show_their_sandbox(member: httpx.Client) -> None:
    probe = member.get(_PROBE).json()

    # Tests run core outside a container, so without a sandbox.
    assert probe["sandbox"]["tier"] == "unsandboxed"
    assert probe["sandbox"]["network"] == []
    assert probe["sandbox"]["memory_mb"] == 1024  # noqa: PLR2004  Default.
    assert "without a sandbox" in probe["sandbox"]["warnings"][0]
    assert probe["access_changes"] == []


def test_module_asking_for_more_access_waits_for_approval(
    admin: httpx.Client,
) -> None:
    pyproject = conftest.FIXTURES / "probe" / "pyproject.toml"
    original = pyproject.read_text()
    pyproject.write_text(
        f'{original}\n[tool.bloom.sandbox]\nnetwork = ["api.example.com"]\n'
    )
    try:
        proxied = admin.get("/api/modules/probe/whoami")
        blocked = admin.get(_PROBE).json()
        enabled = admin.post(f"{_PROBE}/enable").json()
    finally:
        pyproject.write_text(original)
    narrowed = admin.get(_PROBE).json()

    assert proxied.json()["code"] == "module_unavailable"
    assert blocked["status"] == "blocked"
    assert "more access than an admin approved" in blocked["status_reason"]
    assert blocked["access_changes"] == [
        "It now asks to reach api.example.com over the internet."
    ]
    assert enabled["status"] == "running"
    assert enabled["access_changes"] == []
    # Asking for less again needs no approval.
    assert narrowed["access_changes"] == []


def test_builtin_modules_cannot_be_uninstalled(admin: httpx.Client) -> None:
    response = admin.delete("/api/v1/modules/images")

    assert response.json()["code"] == "builtin_module"


def test_core_starts_with_a_retired_module_as_if_uninstalled(
    admin: httpx.Client, tmp_path: pathlib.Path
) -> None:
    # conftest starts core remembering Hello enabled and approved, with its
    # model role bound, as on an instance that had it.
    with orm.Session(db.get_engine()) as session:
        retired = session.get(models.ModuleState, "hello")
    unbound = [
        path for method, path, _ in conftest.STARTUP_CALLS if method == "DELETE"
    ]
    status, _reason = main.app.state.supervisor.status("hello")
    listed = [m["id"] for m in admin.get("/api/v1/modules").json()]
    # A module of someone else's, installed later under the same id.
    (tmp_path / "hello").mkdir()
    (tmp_path / "hello" / "pyproject.toml").write_text(
        '[project]\nname = "hello"\nversion = "0.1.0"\n'
        'requires-python = ">=3.12"\ndependencies = []\n\n'
        '[tool.bloom]\nmanifest = 1\nname = "Hello"\n'
        'entrypoint = "main:app"\n'
    )
    installed = admin.post(
        "/api/v1/modules", json={"source": str(tmp_path / "hello")}
    )
    try:
        _wait_for(admin, "disabled", timeout=120, module_id="hello")
        with orm.Session(db.get_engine()) as session:
            again = session.get(models.ModuleState, "hello")
    finally:
        admin.delete("/api/v1/modules/hello", params={"purge": True})

    assert retired is not None
    assert (retired.enabled, retired.approved_access) == (False, None)
    assert unbound == ["/roles/hello.writer"]
    assert status == schemas.ModuleStatus.DISABLED
    assert "hello" not in listed
    assert installed.status_code == httpx.codes.ACCEPTED, installed.text
    assert again is not None
    assert (again.enabled, again.approved_access) == (False, None)


def _unbind(models_url: str, installed: Collection[str]) -> list[str]:
    """Runs the retirement of roles against `models_url`; returns deletes."""

    async def unbind() -> None:
        async with httpx.AsyncClient(
            base_url=models_url,
            headers={"Authorization": "Bearer models-secret"},
        ) as client:
            await main.unbind_retired(client, installed)

    fake_models.calls.clear()
    asyncio.run(unbind())
    return [path for method, path, _ in fake_models.calls if method == "DELETE"]


def test_retired_roles_wait_for_the_manager_and_spare_a_reinstall(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_models.bound.update(
        {"hello.writer": "tiny-q4", "probe.writer": "tiny-q4"}
    )
    models_url = os.environ["BLOOM_MODELS_URL"]
    try:
        unreachable = _unbind("http://127.0.0.1:9", {"probe"})
        next_start = _unbind(models_url, {"probe"})
        reinstalled = _unbind(models_url, {"probe", "hello"})
    finally:
        fake_models.bound.clear()

    assert unreachable == []
    assert "Roles of retired modules kept" in caplog.text
    assert next_start == ["/roles/hello.writer"]
    assert reinstalled == []


def test_items_are_listed_for_the_caller(member: httpx.Client) -> None:
    probe = member.get(_PROBE).json()
    listed = member.get(
        f"{_PROBE}/items", params={"q": "milk", "limit": 3, "cursor": "c2"}
    )

    assert probe["items"] == {"label": "Probes", "icon": "radar"}
    assert listed.status_code == httpx.codes.OK, listed.text
    page = listed.json()
    assert page["actions"] == ["rename"]
    assert page["next_cursor"] is None
    assert page["needs_you"] == 2  # noqa: PLR2004 (as the probe counts)
    [item] = page["items"]
    assert item["title"] == "milk 3 c2"
    assert (item["path"], item["state"]) == ("/p/1", "working")


def test_items_are_renamed_through_the_module(member: httpx.Client) -> None:
    def changed_after(action: Callable[[], httpx.Response]) -> list[str]:
        with member.stream("GET", "/api/v1/events", timeout=5) as stream:
            answer = action()
            assert answer.status_code == httpx.codes.NO_CONTENT, answer.text
            for line in stream.iter_lines():
                if line.startswith("data:") and "items_changed" in line:
                    return [line]
        return []

    renamed = changed_after(
        lambda: member.patch(f"{_PROBE}/items/1", json={"title": "Mine"})
    )
    touched = changed_after(
        lambda: member.post("/api/modules/probe/items/touch")
    )
    missing = member.patch(f"{_PROBE}/items/2", json={"title": "Mine"})
    deleted = member.delete(f"{_PROBE}/items/1")

    assert json.loads(renamed[0].removeprefix("data:"))["data"] == {
        "module": "probe"
    }
    assert touched
    assert member.get(f"{_PROBE}/items").json()["items"][0]["title"] == "Mine"
    assert missing.json()["code"] == "probe_not_found"
    assert deleted.json()["code"] == "not_allowed"


def test_item_ids_reach_the_module_whole(member: httpx.Client) -> None:
    response = member.patch(f"{_PROBE}/items/a%3Fb%23c", json={"title": "Mine"})

    assert response.status_code == httpx.codes.NOT_FOUND
    assert response.json()["detail"] == "No probe a?b#c."


def test_a_module_failing_on_its_items_is_a_bad_gateway(
    member: httpx.Client,
) -> None:
    response = member.patch(f"{_PROBE}/items/refuse", json={"title": "Mine"})

    assert response.status_code == httpx.codes.BAD_GATEWAY
    assert response.json()["code"] == "module_error"


def test_items_need_a_module_that_lists_them(admin: httpx.Client) -> None:
    images = admin.get("/api/v1/modules/images/items")

    assert images.json()["code"] in ("no_items", "module_not_found")


def test_uninstall_removes_module(admin: httpx.Client) -> None:
    response = admin.delete(_PROBE, params={"purge": True})

    assert response.status_code == httpx.codes.NO_CONTENT
    assert admin.get(_PROBE).status_code == httpx.codes.NOT_FOUND
    assert (conftest.FIXTURES / "probe" / "main.py").exists()
    assert not (conftest.DATA_DIR / "venvs" / "probe").exists()
    assert ("DELETE", "/roles/probe.writer", b"") in fake_models.calls
