"""`bloom-module`: create, check and run a module without Bloom core.

bloom-module new notes     # a new module in ./notes
bloom-module check         # is ./pyproject.toml a valid module?
bloom-module dev           # serve it on http://127.0.0.1:4199
"""

import argparse
import os
import pathlib
import re
import sys
import textwrap
import tomllib

from bloom_sdk import app as app_lib
from bloom_sdk import db
from bloom_sdk import dev
from bloom_sdk import manifest

_SDK_REQUIREMENT = "bloom-sdk>=0.1,<0.2"
# bloom-sdk is not on PyPI: outside a Bloom checkout, uv gets it from here.
_SDK_GIT_SOURCE = (
    '{ git = "https://github.com/gabrielemidulla/bloom", '
    'subdirectory = "packages/sdk-py" }'
)

_PYPROJECT = """\
[project]
name = "{id}"
version = "0.1.0"
description = "{title}: describe it in one sentence."
requires-python = ">=3.12"
dependencies = ["{requirement}"]

[dependency-groups]
dev = ["pytest>=9.0"]

[tool.uv.sources]
bloom-sdk = {source}

[tool.pytest.ini_options]
pythonpath = ["."]
testpaths = ["tests"]

[tool.bloom]
manifest = 1
name = "{title}"
icon = "box"
entrypoint = "main:app"
permissions = ["models"]

[tool.bloom.ui]
entry = "ui/index.html"

[[tool.bloom.models]]
slot = "assistant"
capability = "chat"
"""

_MAIN = '''\
"""{title}: a Bloom module."""

import bloom_sdk
import pydantic


class Settings(pydantic.BaseModel):
    """What an admin can change, as a form in the dashboard."""

    greeting: str = pydantic.Field("Hello", description="How to greet.")


app = bloom_sdk.Module(settings=Settings)


class Message(pydantic.BaseModel):
    """A line of text."""

    text: str


@app.get("/hello")
async def hello(user: bloom_sdk.User) -> Message:
    """Greets the user."""
    settings = await app.settings()
    return Message(text=f"{{settings.greeting}}, {{user.name}}!")


@app.post("/ask")
async def ask(question: Message) -> Message:
    """Answers a question with the module's chat model."""
    return Message(text=await app.models.chat("assistant", question.text))
'''

_UI = """\
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{title}</title>
    <link rel="stylesheet" href="/sdk/v1/bloom.css" />
  </head>
  <body>
    <main>
      <h1 id="greeting">{title}</h1>
    </main>
    <script type="module">
      import {{ connect }} from "/sdk/v1/bloom.js";

      const bloom = await connect();
      bloom.setTitle("{title}");
      const {{ text }} = await bloom.api.get("/hello");
      document.querySelector("#greeting").textContent = text;
    </script>
  </body>
</html>
"""

_TEST = '''\
"""Tests of the module, with a fake core answering its calls."""

import pathlib

from bloom_sdk import testing

import main


def test_greets_and_answers(tmp_path: pathlib.Path) -> None:
    core = testing.FakeCore(main.app, tmp_path)
    core.on(
        "POST",
        "/inference/v1/chat/completions",
        lambda request: testing.chat_reply("Hi there."),
    )
    with core.client() as client:
        greeting = client.get("/hello").json()
        answer = client.post("/ask", json={"text": "Hi?"}).json()

    assert greeting == {"text": f"Hello, {testing.USER.name}!"}
    assert answer == {"text": "Hi there."}
'''

_GITIGNORE = ".venv/\n__pycache__/\n.pytest_cache/\n.bloom/\n"


def _sdk_source(target: pathlib.Path) -> str:
    """Returns where uv gets `bloom-sdk`, as a `[tool.uv.sources]` value.

    Inside a Bloom checkout, that is the checkout's own copy, editable, so
    the module runs against the SDK beside it.
    """
    for parent in target.resolve().parents:
        sdk = parent / "packages" / "sdk-py"
        if (sdk / "pyproject.toml").is_file():
            relative = os.path.relpath(sdk, target.resolve())
            return f'{{ path = "{relative}", editable = true }}'
    return _SDK_GIT_SOURCE


def new(name: str) -> int:
    """Creates a module in `./<name>`.

    Args:
        name: The module id.

    Returns:
        The exit status.
    """
    if not re.fullmatch(manifest.ID_PATTERN, name):
        print(
            f"{name!r} is not a valid module id: use lowercase letters, "
            "digits and dashes, starting with a letter.",
            file=sys.stderr,
        )
        return 1
    target = pathlib.Path(name)
    if target.exists():
        print(f"{target} already exists.", file=sys.stderr)
        return 1
    title = name.replace("-", " ").capitalize()
    (target / "ui").mkdir(parents=True)
    (target / "migrations").mkdir()
    (target / "tests").mkdir()
    (target / "pyproject.toml").write_text(
        _PYPROJECT.format(
            id=name,
            title=title,
            requirement=_SDK_REQUIREMENT,
            source=_sdk_source(target),
        )
    )
    (target / "main.py").write_text(_MAIN.format(title=title))
    (target / "tests" / "test_main.py").write_text(_TEST)
    (target / "ui" / "index.html").write_text(_UI.format(title=title))
    (target / ".gitignore").write_text(_GITIGNORE)
    print(
        textwrap.dedent(f"""\
            Created {target}/. Next:

              cd {name}
              uv run bloom-module dev     # then open http://127.0.0.1:4199/docs
              uv run pytest               # run its tests

            Add SQL migrations as migrations/0001_<name>.sql.""")
    )
    return 0


def _problems(directory: pathlib.Path) -> list[str]:
    """Lists what is wrong with a module, with how to fix it."""
    try:
        module = manifest.load(directory)
    except manifest.ManifestError as e:
        return e.problems
    problems = []
    file = module.bloom.entrypoint.partition(":")[0].replace(".", "/")
    if not (
        (directory / f"{file}.py").is_file()
        or (directory / file / "__init__.py").is_file()
    ):
        problems.append(
            f"entrypoint {module.bloom.entrypoint!r} needs {file}.py next "
            "to pyproject.toml."
        )
    ui = module.bloom.ui
    if ui is not None and not (directory / ui.entry).is_file():
        problems.append(
            f"[tool.bloom.ui] entry {ui.entry!r} does not exist. Create it, "
            "or remove [tool.bloom.ui] if the module has no UI."
        )
    with (directory / "pyproject.toml").open("rb") as file_:
        dependencies = tomllib.load(file_)["project"].get("dependencies", [])
    if not any(re.match(r"bloom-sdk\b", d) for d in dependencies):
        problems.append(
            f'[project].dependencies must include "{_SDK_REQUIREMENT}".'
        )
    try:
        if (directory / "migrations").is_dir():
            db.list_migrations(directory / "migrations")
    except db.MigrationError as e:
        problems.append(f"migrations/{e}")
    return problems


def check(directory: pathlib.Path) -> int:
    """Validates a module and prints how to fix it.

    Args:
        directory: The module directory.

    Returns:
        The exit status: 0 if the module is valid.
    """
    problems = _problems(directory)
    if not problems:
        module = manifest.load(directory)
        print(f"{module.id} {module.version}: the module is valid.")
        return 0
    print(f"{directory.resolve()}: {len(problems)} problem(s).")
    for problem in problems:
        print(f"  - {problem}")
    return 1


def run_dev(arguments: argparse.Namespace) -> int:
    """Serves a module on a TCP port, reloading on changes.

    Args:
        arguments: The parsed command line.

    Returns:
        The exit status.
    """
    directory: pathlib.Path = arguments.directory.resolve()
    if check(directory):
        return 1
    import uvicorn  # noqa: PLC0415  Only `dev` needs the server.

    module = manifest.load(directory)
    os.chdir(directory)
    os.environ.setdefault("BLOOM_MODULE_ID", module.id)
    os.environ.setdefault(
        "BLOOM_DATA_DIR", str(directory / app_lib.DEV_DATA_DIR)
    )
    os.environ[dev.ENTRYPOINT_VARIABLE] = module.bloom.entrypoint
    for variable, value in (
        ("BLOOM_DEV_USER_ID", "00000000-0000-0000-0000-000000000001"),
        ("BLOOM_DEV_USER_NAME", arguments.user),
        ("BLOOM_DEV_USER_EMAIL", "dev@localhost"),
        ("BLOOM_DEV_USER_ROLE", arguments.role),
    ):
        os.environ[variable] = value
    print(f"Serving {module.id} as {arguments.user} ({arguments.role}).")
    uvicorn.run(
        "bloom_sdk.dev:create_app",
        factory=True,
        host="127.0.0.1",
        port=arguments.port,
        reload=not arguments.no_reload,
        reload_dirs=[str(directory)],
        app_dir=str(directory),
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Runs the command line.

    Args:
        argv: The arguments; `sys.argv` if omitted.

    Returns:
        The exit status.
    """
    parser = argparse.ArgumentParser(
        prog="bloom-module", description="Create, check and run modules."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    new_parser = commands.add_parser("new", help="create a module")
    new_parser.add_argument("name", help="the module id, e.g. voice-notes")
    check_parser = commands.add_parser("check", help="validate a module")
    check_parser.add_argument(
        "directory", nargs="?", type=pathlib.Path, default=pathlib.Path()
    )
    dev_parser = commands.add_parser(
        "dev", help="serve a module without core, as a fake user"
    )
    dev_parser.add_argument(
        "directory", nargs="?", type=pathlib.Path, default=pathlib.Path()
    )
    dev_parser.add_argument("--port", type=int, default=4199)
    dev_parser.add_argument("--user", default="Dev", help="the user's name")
    dev_parser.add_argument(
        "--role", choices=["admin", "member"], default="admin"
    )
    dev_parser.add_argument(
        "--no-reload", action="store_true", help="do not reload on changes"
    )
    arguments = parser.parse_args(argv)
    if arguments.command == "new":
        return new(arguments.name)
    if arguments.command == "check":
        return check(arguments.directory)
    return run_dev(arguments)


if __name__ == "__main__":
    sys.exit(main())
