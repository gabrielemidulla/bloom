"""Tests of the `bloom-module` command line and `python -m bloom_sdk.run`."""

import os
import pathlib
import subprocess
import sys
import time

import httpx
import pytest

from bloom_sdk import cli
from bloom_sdk import dev


def test_new_scaffolds_a_valid_module(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)

    created = cli.main(["new", "voice-notes"])
    checked = cli.main(["check", "voice-notes"])

    assert created == 0
    assert checked == 0
    assert "voice-notes 0.1.0: the module is valid." in capsys.readouterr().out
    assert (tmp_path / "voice-notes" / "ui" / "index.html").is_file()
    assert (tmp_path / "voice-notes" / "tests" / "test_main.py").is_file()
    pyproject = (tmp_path / "voice-notes" / "pyproject.toml").read_text()
    assert (
        'bloom-sdk = { git = "https://github.com/gabrielemidulla/bloom", '
        'subdirectory = "packages/sdk-py" }'
    ) in pyproject


def test_new_points_at_the_repository_sdk_inside_bloom(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sdk = tmp_path / "packages" / "sdk-py"
    sdk.mkdir(parents=True)
    (sdk / "pyproject.toml").write_text("")
    (tmp_path / "modules").mkdir()
    monkeypatch.chdir(tmp_path / "modules")

    cli.main(["new", "notes"])

    pyproject = (tmp_path / "modules" / "notes" / "pyproject.toml").read_text()
    assert (
        'bloom-sdk = { path = "../../packages/sdk-py", editable = true }'
    ) in pyproject


def test_new_refuses_invalid_names(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert cli.main(["new", "Voice_Notes"]) == 1
    assert not (tmp_path / "Voice_Notes").exists()


def test_check_lists_problems_with_fixes(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    cli.main(["new", "notes"])
    pyproject = tmp_path / "notes" / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text().replace(
            'entrypoint = "main:app"\n',
            'entrypoint = "main:app"\nidle_timout = 5\n',
        )
    )
    capsys.readouterr()

    status = cli.main(["check", "notes"])

    output = capsys.readouterr().out
    assert status == 1
    assert "Did you mean 'idle_timeout'?" in output


def test_check_reports_missing_files(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    cli.main(["new", "notes"])
    (tmp_path / "notes" / "ui" / "index.html").unlink()
    (tmp_path / "notes" / "main.py").unlink()
    (tmp_path / "notes" / "migrations" / "first.sql").write_text("")
    capsys.readouterr()

    status = cli.main(["check", "notes"])

    output = capsys.readouterr().out
    assert status == 1
    assert "needs main.py" in output
    assert "entry 'ui/index.html' does not exist" in output
    assert "first.sql" in output


async def test_dev_app_adds_a_fake_user(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "devmain.py").write_text(
        "import bloom_sdk\n"
        "app = bloom_sdk.Module()\n"
        "@app.get('/me')\n"
        "def me(user: bloom_sdk.User) -> dict:\n"
        "    return user.__dict__\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv(dev.ENTRYPOINT_VARIABLE, "devmain:app")
    for variable, value in zip(
        dev.USER_VARIABLES.values(),
        ["u-1", "Dev Ö", "dev@localhost", "admin"],
        strict=True,
    ):
        monkeypatch.setenv(variable, value)
    transport = httpx.ASGITransport(dev.create_app())

    async with httpx.AsyncClient(
        transport=transport, base_url="http://dev"
    ) as client:
        response = await client.get(
            "/me", headers={"X-Bloom-User-Role": "member"}
        )

    assert response.json() == {
        "id": "u-1",
        "name": "Dev Ö",
        "email": "dev@localhost",
        "role": "admin",
    }


def test_run_serves_the_entrypoint_on_the_socket(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cli.main(["new", "notes"])
    socket = tmp_path / "notes.sock"
    env = {
        **os.environ,
        "BLOOM_SOCKET": str(socket),
        "BLOOM_DATA_DIR": str(tmp_path / "data"),
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "bloom_sdk.run"],
        cwd=tmp_path / "notes",
        env=env,
    )
    try:
        transport = httpx.HTTPTransport(uds=str(socket))
        with httpx.Client(transport=transport, base_url="http://m") as client:
            for _ in range(100):
                if socket.exists():
                    break
                time.sleep(0.1)
            health = client.get("/_bloom/health")
            openapi = client.get("/openapi.json").json()
    finally:
        process.terminate()
        process.wait(10)

    assert health.json() == {"status": "ok"}
    assert openapi["paths"]["/hello"]["get"]["operationId"] == "hello"
