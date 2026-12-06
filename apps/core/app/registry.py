"""Finds modules on disk and installs new ones.

The file system is the registry: a module is installed if its directory is
in the first-party modules directory or in `<data dir>/modules/`. A module
installed from a local path is a symlink there.

Code is fetched with git in a sandbox of its own, which reaches the git
host only; core reads the manifest it fetched, never runs it.
"""

import dataclasses
import logging
import pathlib
import re
import tempfile
import urllib.parse

from app import egress
from app import launcher
from app import manifest
from app import sandbox

_logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class Installed:
    """A module directory.

    Attributes:
        id: The module id: its directory name.
        path: The module directory, with symlinks resolved.
        builtin: Whether it is a first-party module shipped with Bloom.
        manifest: The manifest, or None if it is invalid.
        manifest_errors: What is wrong with the manifest, if anything.
        source: Where it was installed from: `<git URL>@<ref>` or a local
            path; None for first-party modules.
    """

    id: str
    path: pathlib.Path
    builtin: bool
    manifest: manifest.Manifest | None
    manifest_errors: list[str]
    source: str | None = None


# Written into a cloned module: where it came from, as the git history is not
# kept.
_SOURCE_FILE = ".bloom-source"


class InstallError(Exception):
    """A module cannot be installed; the message says why, for people.

    Attributes:
        code: Why, for programs: `source_not_found`, `source_forbidden`,
            `source_unreachable`, `not_a_module`, `module_exists`,
            `https_only`, `ref_not_allowed`, or `install_failed` when git
            failed in a way Bloom does not know.
    """

    def __init__(self, code: str, message: str) -> None:
        """Creates the error.

        Args:
            code: Why, for programs.
            message: What happened and what to do next, for people.
        """
        super().__init__(message)
        self.code = code


# What git says, lower-cased, for each reason a fetch fails. A host that
# refuses a reader is checked first: it also says "unable to access".
_GIT_FAILURES = (
    (
        "source_forbidden",
        (
            "could not read username",
            "authentication failed",
            "permission denied",
            "error: 401",
            "error: 403",
        ),
    ),
    (
        "source_not_found",
        (
            # Not a bare "not found": the shell says that of a missing git.
            "repository not found",
            "' not found",
            "does not appear to be a git repository",
            "couldn't find remote ref",
            "error: 404",
        ),
    ),
    (
        "source_unreachable",
        (
            "could not resolve",
            "failed to connect",
            "timed out",
            "connection refused",
            "network is unreachable",
            "unable to access",
        ),
    ),
)


def public_url(url: str) -> str:
    """Returns a URL without the user and password it may carry.

    Only git's own command line sees them: never a message, the log, the
    audit or the module's recorded source.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.username is None and parts.password is None:
        return url
    host = parts.hostname or ""
    netloc = f"[{host}]" if ":" in host else host
    if parts.port:
        netloc += f":{parts.port}"
    return urllib.parse.urlunsplit(parts._replace(netloc=netloc))


def git_failure(url: str, ref: str, output: str) -> InstallError:
    """Says why git could not fetch a module, for people.

    Args:
        url: The repository, without a user or password.
        ref: The branch, tag or commit asked for; empty for the default.
        output: What git wrote, which the error never quotes.

    Returns:
        The error, with its code and a sentence of Bloom's own.
    """
    said = output.lower()
    code = next(
        (
            code
            for code, signs in _GIT_FAILURES
            if any(s in said for s in signs)
        ),
        "install_failed",
    )
    where = f"{url} at {ref}" if ref else url
    host = egress.host_of(url) or url
    messages = {
        "source_forbidden": (
            f"{host} has no repository Bloom may read at {url}. Check the "
            "address, and that the repository is public."
        ),
        "source_not_found": (
            f"Bloom found nothing to install at {where}. Check the address"
            + (", and the branch, tag or commit." if ref else ".")
        ),
        "source_unreachable": (
            f"Bloom could not reach {host}. Check this machine's internet "
            "connection, then try again."
        ),
        "install_failed": (
            f"Bloom could not fetch {where}. Check the address and try "
            "again; the server's log says what git reported."
        ),
    }
    return InstallError(code, messages[code])


def _read(path: pathlib.Path, builtin: bool) -> Installed:
    # A module installed from a local path is a symlink: use its target, so
    # that relative paths in its pyproject.toml resolve as their author meant.
    directory = path.resolve()
    source = None
    if path.is_symlink():
        source = str(directory)
    elif (path / _SOURCE_FILE).is_file():
        source = (path / _SOURCE_FILE).read_text().strip()
    try:
        module_manifest = manifest.load(directory)
    except manifest.ManifestError as e:
        return Installed(
            path.name, directory, builtin, None, e.problems, source
        )
    errors = []
    if module_manifest.id != path.name:
        errors.append(
            f"The directory is named {path.name!r} but [project].name is "
            f"{module_manifest.id!r}. They must match."
        )
    return Installed(
        path.name,
        directory,
        builtin,
        None if errors else module_manifest,
        errors,
        source,
    )


class Registry:
    """The installed modules."""

    def __init__(
        self,
        builtin_dir: pathlib.Path,
        installed_dir: pathlib.Path,
        module_sandbox: sandbox.Sandbox,
    ) -> None:
        """Creates the registry.

        Args:
            builtin_dir: Directory of the first-party modules.
            installed_dir: Directory of the modules installed by admins.
            module_sandbox: Where git runs, and what deletes code.
        """
        self._builtin_dir = builtin_dir
        self._installed_dir = installed_dir
        self._sandbox = module_sandbox

    def scan(self) -> dict[str, Installed]:
        """Reads every module's manifest.

        Returns:
            The modules by id. An installed module shadows a first-party one
            with the same id.
        """
        found = {}
        for directory, builtin in (
            (self._builtin_dir, True),
            (self._installed_dir, False),
        ):
            if not directory.is_dir():
                continue
            for path in sorted(directory.iterdir()):
                # Dot directories are installs in progress.
                if path.name.startswith("."):
                    continue
                if (path / "pyproject.toml").is_file():
                    found[path.name] = _read(path, builtin)
        return found

    def get(self, module_id: str) -> Installed | None:
        """Returns a module, or None if it is not installed."""
        if not re.fullmatch(manifest.ID_PATTERN, module_id):
            return None
        for directory, builtin in (
            (self._installed_dir, False),
            (self._builtin_dir, True),
        ):
            path = directory / module_id
            if (path / "pyproject.toml").is_file():
                return _read(path, builtin)
        return None

    async def install(self, source: str, ref: str) -> Installed:
        """Installs a module's code. Its virtualenv is made separately.

        Args:
            source: A git URL, or an absolute path on this server.
            ref: For git, the branch, tag or commit to check out.

        Returns:
            The installed module.

        Raises:
            InstallError: The source is not a valid module, or a module with
                the same id is already installed.
        """
        self._installed_dir.mkdir(parents=True, exist_ok=True)
        if source.startswith("/"):
            path = pathlib.Path(source)
            if ref:
                raise InstallError(
                    "ref_not_allowed",
                    "A branch, tag or commit only applies to a git address. "
                    "Leave it empty to install from a folder.",
                )
            if not path.is_dir():
                raise InstallError(
                    "source_not_found",
                    f"There is no folder at {source} on this server. Check "
                    "the path.",
                )
            return self._adopt(path, link=True)
        staging = pathlib.Path(
            tempfile.mkdtemp(prefix=".clone-", dir=self._installed_dir)
        )
        try:
            await self._clone(source, public_url(source), ref, staging)
            return self._adopt(staging, link=False)
        finally:
            await self._sandbox.remove(staging)

    def _adopt(self, path: pathlib.Path, link: bool) -> Installed:
        """Moves or links a checked-out module into the installed modules."""
        try:
            if not (path / "pyproject.toml").is_file():
                # Said here: the manifest's own error names a server path.
                raise manifest.ManifestError(["It has no pyproject.toml."])
            module_manifest = manifest.load(path)
        except manifest.ManifestError as e:
            raise InstallError(
                "not_a_module",
                f"That isn't a Bloom module. {' '.join(e.problems)} Check "
                "the address, or ask the module's author.",
            ) from e
        if self.get(module_manifest.id) is not None:
            raise InstallError(
                "module_exists",
                f"A module named {module_manifest.id!r} is already "
                "installed. Uninstall it first.",
            )
        target = self._installed_dir / module_manifest.id
        if link:
            target.symlink_to(path.resolve(), target_is_directory=True)
        else:
            path.rename(target)
        return _read(target, builtin=False)

    async def remove(self, module: Installed) -> None:
        """Deletes an installed module's code, or its link to a local path.

        Args:
            module: The module, which must not be first-party.
        """
        assert not module.builtin
        path = self._installed_dir / module.id
        if path.is_symlink():
            path.unlink()
        else:
            await self._sandbox.remove(path)

    async def _clone(
        self, url: str, shown: str, ref: str, target: pathlib.Path
    ) -> None:
        """Checks out one ref of a git repository, without its history.

        Fetching the ref, rather than cloning a branch, works for branches,
        tags and commits alike. Sandboxed, git runs as a user of its own and
        reaches the repository's host only, over HTTPS; the checkout then
        becomes root's.

        Args:
            url: The repository, as git is to fetch it.
            shown: `url` without a user or password, for everything else.
            ref: The branch, tag or commit; empty for the default.
            target: The directory to check it out into.

        Raises:
            InstallError: git failed; what it wrote goes to the log only.
        """
        if self._sandbox.confined and not url.startswith("https://"):
            raise InstallError(
                "https_only",
                f"Bloom fetches modules over HTTPS only, and {shown} is not "
                "an https:// address. Use the repository's https:// one.",
            )
        host = egress.host_of(url)
        script = (
            'git init --quiet && git fetch --quiet --depth=1 -- "$0" "$1" '
            "&& git checkout --quiet FETCH_HEAD && rm -rf .git "
            f'&& printf %s "$2" > {_SOURCE_FILE}'
        )
        policy = sandbox.Policy(
            uid=launcher.FETCH_UID,
            read=(),
            write=(target,),
            hosts=(host,) if host else (),
            limits={"pids": 256},
            dirs=(sandbox.Directory(target, 0o755),),
        )
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/nonexistent",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            # `git_failure` reads git's English.
            "LC_ALL": "C",
        }
        output: list[str] = []
        process = await self._sandbox.launch(
            [
                "/bin/sh",
                "-c",
                script,
                url,
                ref or "HEAD",
                f"{shown}@{ref}" if ref else shown,
            ],
            env,
            target,
            policy,
            output.append,
        )
        output.append((await process.stdout.read()).decode(errors="replace"))
        if await process.wait():
            said = " ".join(output).strip().replace(url, shown)
            _logger.warning("git could not fetch %s@%s: %s", shown, ref, said)
            raise git_failure(shown, ref, said)
        await self._sandbox.seal(target)
