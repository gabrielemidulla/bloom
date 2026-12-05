"""`bloom-module`: create, check, build and run a module without core.

bloom-module new notes     # a new module in ./notes
bloom-module gen           # write ui/openapi.json, type the client, build
bloom-module check         # is it a valid module, with an up-to-date build?
bloom-module dev           # serve it on http://127.0.0.1:4199
"""

import argparse
import hashlib
import importlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import textwrap
import tomllib

from bloom_sdk import app as app_lib
from bloom_sdk import db
from bloom_sdk import dev
from bloom_sdk import manifest

_SDK_REQUIREMENT = "bloom-sdk>=0.1,<0.2"
# Neither SDK is on a registry yet: outside a Bloom checkout, uv and pnpm get
# them from the repository.
_SDK_GIT_SOURCE = (
    '{ git = "https://github.com/gabrielemidulla/bloom", '
    'subdirectory = "packages/sdk-py" }'
)
_UI_GIT_SOURCE = "github:gabrielemidulla/bloom#path:/packages/ui"
_TEMPLATE = pathlib.Path(__file__).parent / "template"
# Dotfiles may not survive packaging, and tools would read the template's
# pyproject.toml as a real one: these are stored under other names.
_RENAMED = {
    "_gitignore": ".gitignore",
    "_prettierrc.json": ".prettierrc.json",
    "_pyproject.toml": "pyproject.toml",
}
_BUILD_RECORD = ".bloom-build.json"


def _checkout(target: pathlib.Path) -> pathlib.Path | None:
    """Returns the Bloom checkout a module directory is inside, if any."""
    for parent in target.resolve().parents:
        if (parent / "packages" / "sdk-py" / "pyproject.toml").is_file():
            return parent
    return None


def _author() -> str:
    """Returns git's user name, who is most likely writing the module."""
    try:
        name = subprocess.run(
            ["git", "config", "user.name"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        name = ""
    return name or "Your name"


def render(
    module_id: str, sdk_source: str, ui_source: str, author: str
) -> dict[str, str]:
    """Renders the module template: `hello`, under another name.

    Args:
        module_id: The module id.
        sdk_source: Where uv gets `bloom-sdk`, a `[tool.uv.sources]` value.
        ui_source: Where pnpm gets `@bloom/ui`, a dependency specifier.
        author: Who writes it, for the manifest's `authors`.

    Returns:
        Each file's text, by its path relative to the module directory.
    """
    title = module_id.replace("-", " ").capitalize()
    files = {}
    for path in sorted(_TEMPLATE.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(_TEMPLATE)
        name = _RENAMED.get(relative.name, relative.name)
        text = (
            path.read_text()
            .replace("__ID__", module_id)
            .replace("__TITLE__", title)
            .replace("__SDK_SOURCE__", sdk_source)
            .replace("__UI_SOURCE__", ui_source)
            .replace("__AUTHOR__", json.dumps(author)[1:-1])
        )
        files[(relative.parent / name).as_posix()] = text
    return files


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
    checkout = _checkout(target)
    sdk_source, ui_source = _SDK_GIT_SOURCE, _UI_GIT_SOURCE
    if checkout is not None:
        # Inside a checkout the module uses the SDKs beside it, editable.
        relative = os.path.relpath(
            checkout / "packages" / "sdk-py", target.resolve()
        )
        sdk_source = f'{{ path = "{relative}", editable = true }}'
        if target.resolve().parent == checkout / "modules":
            ui_source = "workspace:*"
    for path, text in render(name, sdk_source, ui_source, _author()).items():
        (target / path).parent.mkdir(parents=True, exist_ok=True)
        (target / path).write_text(text)
    (target / "migrations").mkdir()
    print(
        textwrap.dedent(f"""\
            Created {target}/. Next:

              cd {name}
              (cd ui && pnpm install)
              uv run bloom-module gen     # type the UI's client, build it
              uv run bloom-module dev     # serve it, rebuild the UI on save
              uv run pytest               # run its tests
            """)
        + (
            "\nBloom's image builds its UI: ui/dist is not committed."
            if ui_source == "workspace:*"
            else "\nCommit ui/dist with the source: Bloom serves it as it is."
        )
    )
    return 0


def _source_hash(ui: pathlib.Path) -> str:
    """Hashes a UI's source as `@bloom/ui/vite` records it in its build.

    Every file counts except dependencies, the build and dotfiles, in path
    order. Keep in step with `sourceHash` in packages/ui/src/vite.js.
    """
    files = []
    pending = [ui]
    while pending:
        for entry in os.scandir(pending.pop()):
            if entry.name.startswith(".") or entry.name in (
                "node_modules",
                "dist",
            ):
                continue
            if entry.is_dir(follow_symlinks=False):
                pending.append(pathlib.Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                files.append(
                    pathlib.Path(entry.path).relative_to(ui).as_posix()
                )
    digest = hashlib.sha256()
    for file in sorted(files):
        digest.update(f"{file}\0".encode())
        digest.update((ui / file).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _ui_problems(directory: pathlib.Path, entry: str) -> list[str]:
    """Lists what is wrong with a module's built UI."""
    page = directory / entry
    ui = directory / "ui"
    built = (ui / "package.json").is_file()
    if not page.is_file():
        how = (
            "Build it: run `uv run bloom-module gen`."
            if built
            else "Create it, or remove [tool.bloom.ui] if the module has no UI."
        )
        return [f"[tool.bloom.ui] entry {entry!r} does not exist. {how}"]
    record = page.parent / _BUILD_RECORD
    if not built or not record.is_file():
        return []
    if json.loads(record.read_text()).get("source") != _source_hash(ui):
        return [
            f"{page.parent.relative_to(directory)} is older than the source "
            "in ui/. Rebuild it (`uv run bloom-module gen`) and commit it."
        ]
    return []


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
    if module.bloom.ui is not None:
        problems += _ui_problems(directory, module.bloom.ui.entry)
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


def _pnpm(ui: pathlib.Path, *arguments: str) -> subprocess.Popen[bytes]:
    """Starts pnpm in a module's `ui/`, or exits saying how to install it."""
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        sys.exit(
            "Building the UI needs pnpm (https://pnpm.io/installation). "
            "Install it, run `pnpm install` in ui/, then try again."
        )
    if not (ui / "node_modules").is_dir():
        subprocess.run([pnpm, "install"], cwd=ui, check=True)
    return subprocess.Popen([pnpm, *arguments], cwd=ui)


def gen(directory: pathlib.Path) -> int:
    """Writes the module's OpenAPI schema for its UI, then builds the UI.

    The schema is read from the app itself, so no server runs. The UI's
    build regenerates its typed client (`ui/src/api/`) from the schema.

    Args:
        directory: The module directory.

    Returns:
        The exit status.
    """
    directory = directory.resolve()
    try:
        module = manifest.load(directory)
    except manifest.ManifestError as e:
        print("\n".join(e.problems), file=sys.stderr)
        return 1
    ui = directory / "ui"
    if not (ui / "package.json").is_file():
        print(f"{ui}/package.json does not exist: nothing to build.")
        return 1
    name, _, attribute = module.bloom.entrypoint.partition(":")
    sys.path.insert(0, str(directory))
    app = getattr(importlib.import_module(name), attribute)
    spec = json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"
    if not (ui / "openapi.json").is_file() or (
        (ui / "openapi.json").read_text() != spec
    ):
        (ui / "openapi.json").write_text(spec)
    return _pnpm(ui, "run", "build").wait()


def run_dev(arguments: argparse.Namespace) -> int:
    """Serves a module on a TCP port, reloading on changes.

    A UI with a `package.json` is rebuilt into `ui/dist` as its source
    changes; a Bloom that has the module installed from this directory
    serves each new build on the next load.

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
    ui = directory / "ui"
    watcher = (
        _pnpm(ui, "run", "watch")
        if (ui / "package.json").is_file() and not arguments.no_reload
        else None
    )
    try:
        uvicorn.run(
            "bloom_sdk.dev:create_app",
            factory=True,
            host="127.0.0.1",
            port=arguments.port,
            reload=not arguments.no_reload,
            reload_dirs=[str(directory)],
            reload_excludes=["ui/*"],
            app_dir=str(directory),
        )
    finally:
        if watcher is not None:
            watcher.terminate()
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
    gen_parser = commands.add_parser(
        "gen", help="write ui/openapi.json and build the UI"
    )
    gen_parser.add_argument(
        "directory", nargs="?", type=pathlib.Path, default=pathlib.Path()
    )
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
    if arguments.command == "gen":
        return gen(arguments.directory)
    return run_dev(arguments)


if __name__ == "__main__":
    sys.exit(main())
