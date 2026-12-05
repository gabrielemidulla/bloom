"""Tests of the `bloom-module` command line and `python -m bloom_sdk.run`."""

import json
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
    capsys.readouterr()
    checked = cli.main(["check", "voice-notes"])

    module = tmp_path / "voice-notes"
    assert created == 0
    # Only the UI's build is missing until `bloom-module gen` runs.
    assert checked == 1
    assert "1 problem(s)" in capsys.readouterr().out
    assert (module / "ui" / "src" / "App.tsx").is_file()
    assert (module / "tests" / "test_main.py").is_file()
    assert (
        'bloom-sdk = { git = "https://github.com/gabrielemidulla/bloom", '
        'subdirectory = "packages/sdk-py" }'
    ) in (module / "pyproject.toml").read_text()
    assert (
        '"@bloom/ui": "github:gabrielemidulla/bloom#path:/packages/ui"'
    ) in (module / "ui" / "package.json").read_text()


@pytest.mark.parametrize(
    ("config", "author"),
    [("[user]\n\tname = Ada Lovelace\n", "Ada Lovelace"), ("", "Your name")],
)
def test_new_names_git_s_user_as_the_author(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    config: str,
    author: str,
) -> None:
    (tmp_path / "gitconfig").write_text(config)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.chdir(tmp_path)

    cli.main(["new", "notes"])
    capsys.readouterr()

    pyproject = (tmp_path / "notes" / "pyproject.toml").read_text()
    assert f'authors = [{{ name = "{author}" }}]' in pyproject


def test_the_template_is_the_hello_module() -> None:
    hello = pathlib.Path(__file__).parents[3] / "modules" / "hello"

    files = cli.render(
        "hello",
        '{ path = "../../packages/sdk-py", editable = true }',
        "workspace:*",
        "Bloom team",
    )

    for path, text in files.items():
        assert (hello / path).read_text() == text, path


def _built(module: pathlib.Path) -> None:
    """Fakes a build of the module's UI, as `@bloom/ui/vite` records it."""
    dist = module / "ui" / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>")
    source = cli._source_hash(module / "ui")
    (dist / ".bloom-build.json").write_text(f'{{"source": "{source}"}}')


def test_check_accepts_a_current_build_and_refuses_a_stale_one(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    cli.main(["new", "notes"])
    _built(tmp_path / "notes")
    (tmp_path / "notes" / "ui" / "node_modules").mkdir()
    (tmp_path / "notes" / "ui" / "node_modules" / "x.js").write_text("")

    current = cli.main(["check", "notes"])
    (tmp_path / "notes" / "ui" / "src" / "App.tsx").write_text("changed")
    stale = cli.main(["check", "notes"])

    assert current == 0
    assert stale == 1
    assert "ui/dist is older than the source" in capsys.readouterr().out


def test_gen_writes_the_schema_and_builds(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    cli.main(["new", "notes"])
    built = []

    class Build:
        def wait(self) -> int:
            return 0

    monkeypatch.setattr(
        cli, "_pnpm", lambda ui, *arguments: built.append(arguments) or Build()
    )
    monkeypatch.syspath_prepend(str(tmp_path / "notes"))
    monkeypatch.delitem(sys.modules, "main", raising=False)

    status = cli.main(["gen", "notes"])

    spec = json.loads((tmp_path / "notes" / "ui" / "openapi.json").read_text())
    assert status == 0
    assert spec["paths"]["/poem"]["post"]["operationId"] == "write_poem"
    assert built == [("run", "build")]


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


def test_check_knows_advanced_only_uis(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    cli.main(["new", "notes"])
    pyproject = tmp_path / "notes" / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text().replace(
            "[tool.bloom.ui]\n", '[tool.bloom.ui]\nadvanced = "sometimes"\n'
        )
    )
    capsys.readouterr()

    status = cli.main(["check", "notes"])

    output = capsys.readouterr().out
    assert status == 1
    assert "tool.bloom.ui.advanced:" in output


def test_check_knows_local_only_slots(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    cli.main(["new", "notes"])
    pyproject = tmp_path / "notes" / "pyproject.toml"
    slot = '\n[[tool.bloom.models]]\nslot = "writer"\ncapability = "chat"\n'
    original = pyproject.read_text()
    pyproject.write_text(original + slot + "local_only = true\n")
    capsys.readouterr()

    cli.main(["check", "notes"])
    accepted = capsys.readouterr().out
    pyproject.write_text(original + slot + 'local_only = "sometimes"\n')
    refused = cli.main(["check", "notes"])

    assert "local_only:" not in accepted
    assert refused == 1
    assert "].local_only: Input should be a valid boolean" in (
        capsys.readouterr().out
    )


def test_check_reports_missing_files(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    cli.main(["new", "notes"])
    (tmp_path / "notes" / "main.py").unlink()
    (tmp_path / "notes" / "migrations" / "first.sql").write_text("")
    capsys.readouterr()

    status = cli.main(["check", "notes"])

    output = capsys.readouterr().out
    assert status == 1
    assert "needs main.py" in output
    assert "entry 'ui/dist/index.html' does not exist" in output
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
        "delegation": "",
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
    assert openapi["paths"]["/hello"]["get"]["operationId"] == "get_greeting"
