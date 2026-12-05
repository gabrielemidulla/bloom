"""The module manifest: `[project]` and `[tool.bloom]` of `pyproject.toml`.

Core validates manifests with a copy of this file (`apps/core/app/manifest.py`)
so that it does not depend on the SDK. Change both together.
"""

import difflib
import pathlib
import tomllib
from typing import Annotated, Literal

import pydantic
import pydantic_core

ID_PATTERN = r"^[a-z][a-z0-9-]*$"
_SLOT_PATTERN = r"^[a-z][a-z0-9_-]*$"
_ENTRYPOINT_PATTERN = r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$"
# A host name with at least one dot, optionally `*.` for its subdomains; or
# `*` alone for any host.
_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_HOST_PATTERN = rf"^(\*|(\*\.)?{_LABEL}(\.{_LABEL})+)$"

Capability = Literal["chat", "embed", "stt", "tts", "image"]
Permission = Literal["models", "events", "tools"]


class _Strict(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="forbid", frozen=True)


class Tier(_Strict):
    """A model to use for a slot if this machine has enough memory.

    Attributes:
        model: Catalog id of the model.
        device: Run on this kind of device only.
        min_vram_gb: Fits only with this much GPU memory.
        min_ram_gb: Fits only with this much RAM.
    """

    model: str
    device: Literal["cuda", "metal", "cpu"] | None = None
    min_vram_gb: float | None = None
    min_ram_gb: float | None = None


class ModelSlot(_Strict):
    """A model the module needs, named by what it is for.

    Attributes:
        slot: Name the code uses, e.g. `models.chat("summarizer", ...)`.
        capability: What the model must do.
        features: What else it must support, e.g. `json_schema`.
        required: Whether the module is blocked without it.
        local_only: Whether what it is sent must stay on this machine: the
            slot is then never bound to a cloud provider's model. Set it
            when the module holds data people share or did not choose to
            send anywhere.
        tiers: Preferred models, best first; none means the system default.
    """

    slot: Annotated[str, pydantic.StringConstraints(pattern=_SLOT_PATTERN)]
    capability: Capability
    features: list[str] = []
    required: bool = True
    local_only: bool = False
    tiers: list[Tier] = []


class Items(_Strict):
    """Things of the module's that the dashboard lists outside its UI.

    The dashboard shows them in its sidebar, its search and an "All …"
    dialog, also when the module's UI is not open. The module serves them
    at `GET /_bloom/items` (see `bloom_sdk.items`).

    Attributes:
        label: What they are, plural, e.g. `Chats`.
        icon: A lucide icon name for one of them.
    """

    label: Annotated[
        str, pydantic.StringConstraints(min_length=1, max_length=32)
    ]
    icon: str = "list"


class Ui(_Strict):
    """The module's web UI.

    Attributes:
        entry: Path of its built HTML page, relative to the module directory.
        sdk: Major version of the bridge and tokens it was built against;
            this Bloom serves version 1 only.
        items: Its items, if the dashboard should list them.
        advanced: Whether it is for people in Advanced mode only: the
            dashboard lists it in its sidebar, search and Home in Advanced,
            and only there. People who may open it still can, in either.
    """

    entry: str = "ui/dist/index.html"
    sdk: Literal[1] = 1
    items: Items | None = None
    advanced: bool = False


class Sandbox(_Strict):
    """What the module's process may reach and use: `[tool.bloom.sandbox]`.

    A module reads and writes its own data directory, serves on its socket
    and calls core; nothing else unless declared here. Limits have
    conservative defaults; declare more only if the module needs it.

    Attributes:
        network: Hosts it may reach over HTTPS, e.g. `api.example.com` or
            `*.huggingface.co` (any subdomain); `*` for any host on the
            internet. Never this machine or its local network.
        memory_mb: Memory each of its processes may allocate.
        pids: Processes and threads it may run at once.
        disk_mb: Space its data directory may take.
    """

    network: list[
        Annotated[str, pydantic.StringConstraints(pattern=_HOST_PATTERN)]
    ] = []
    memory_mb: Annotated[int, pydantic.Field(ge=64)] = 1024
    pids: Annotated[int, pydantic.Field(ge=16)] = 256
    disk_mb: Annotated[int, pydantic.Field(ge=16)] = 2048


class Bloom(_Strict):
    """The `[tool.bloom]` table."""

    manifest: Literal[1]
    name: Annotated[str, pydantic.StringConstraints(min_length=1)]
    icon: str = "box"
    entrypoint: Annotated[
        str, pydantic.StringConstraints(pattern=_ENTRYPOINT_PATTERN)
    ]
    permissions: list[Permission] = []
    idle_timeout: Annotated[int, pydantic.Field(ge=0)] = 600
    ui: Ui | None = None
    models: list[ModelSlot] = []
    sandbox: Sandbox = Sandbox()


class Author(pydantic.BaseModel):
    """Someone who made the module, from `[project] authors`.

    Attributes:
        name: Their name, or their team's.
        email: How to reach them.
        url: Their web page.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    name: Annotated[str, pydantic.StringConstraints(min_length=1)]
    email: str | None = None
    url: str | None = None


class _Project(pydantic.BaseModel):
    name: Annotated[str, pydantic.StringConstraints(pattern=ID_PATTERN)]
    version: str
    description: str = ""
    authors: list[Author] = []


class _Tool(pydantic.BaseModel):
    bloom: Bloom


class _Document(pydantic.BaseModel):
    project: _Project
    tool: _Tool


class Manifest(pydantic.BaseModel):
    """Everything core needs to know about a module.

    Attributes:
        id: The module id, from `[project].name`.
        version: From `[project].version`.
        description: From `[project].description`.
        authors: From `[project].authors`.
        bloom: The `[tool.bloom]` table.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    id: str
    version: str
    description: str
    authors: list[Author] = []
    bloom: Bloom


class ManifestError(Exception):
    """A manifest is missing or invalid.

    Attributes:
        problems: What is wrong, one sentence each, with how to fix it.
    """

    def __init__(self, problems: list[str]) -> None:
        """Creates the error from its problems."""
        super().__init__(" ".join(problems))
        self.problems = problems


# The fields allowed in each table, to suggest a fix for a misspelled one.
_FIELDS_BY_TABLE = {
    "bloom": Bloom.model_fields,
    "ui": Ui.model_fields,
    "items": Items.model_fields,
    "models": ModelSlot.model_fields,
    "tiers": Tier.model_fields,
    "sandbox": Sandbox.model_fields,
}


_HINTS = {
    ("project", "name"): (
        " The name is the module id: lowercase letters, digits and dashes,"
        " starting with a letter, e.g. 'voice-notes'."
    ),
    ("tool", "bloom", "entrypoint"): (
        " Use 'module:attribute', e.g. 'main:app'."
    ),
    ("tool", "bloom", "sandbox", "network"): (
        " Write host names only, lowercase, without a scheme, port or path:"
        " e.g. 'api.example.com', '*.example.com' for its subdomains, or"
        " '*' for any host."
    ),
    ("tool", "bloom", "ui", "sdk"): (
        " This Bloom serves module UIs built against @bloom/ui 1: rebuild the"
        " UI with it, or update Bloom."
    ),
}


def _location(loc: tuple[str | int, ...]) -> str:
    path = ""
    for part in loc:
        path += f"[{part}]" if isinstance(part, int) else f".{part}"
    return path.removeprefix(".")


def _describe(error: pydantic_core.ErrorDetails) -> str:
    loc = error["loc"]
    if error["type"] != "extra_forbidden":
        got = error.get("input")
        suffix = "" if isinstance(got, dict) else f" (got {got!r})"
        hint = _HINTS.get(
            tuple(part for part in loc if isinstance(part, str)), ""
        )
        # A regular expression says nothing to people; the hint says more.
        what = (
            "Invalid value"
            if error["type"] == "string_pattern_mismatch" and hint
            else error["msg"]
        )
        return f"{_location(loc)}: {what}{suffix}.{hint}"
    field = str(loc[-1])
    table = next(part for part in reversed(loc[:-1]) if isinstance(part, str))
    message = f"{_location(loc[:-1])} has an unknown field {field!r}."
    known = list(_FIELDS_BY_TABLE.get(table, ()))
    matches = difflib.get_close_matches(field, known, n=1)
    if matches:
        return f"{message} Did you mean {matches[0]!r}?"
    return f"{message} Allowed fields: {', '.join(known)}."


def parse(text: str) -> Manifest:
    """Parses and validates the text of a `pyproject.toml`.

    Args:
        text: The TOML document.

    Returns:
        The manifest.

    Raises:
        ManifestError: The document is not a valid Bloom module manifest.
    """
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ManifestError([f"pyproject.toml is not valid TOML: {e}."]) from e
    if "bloom" not in document.get("tool", {}):
        raise ManifestError(
            [
                "pyproject.toml has no [tool.bloom] table, so this is not a "
                "Bloom module. Add one with at least manifest = 1, name and "
                "entrypoint."
            ]
        )
    try:
        parsed = _Document.model_validate(document)
    except pydantic.ValidationError as e:
        raise ManifestError([_describe(error) for error in e.errors()]) from e
    return Manifest(
        id=parsed.project.name,
        version=parsed.project.version,
        description=parsed.project.description,
        authors=parsed.project.authors,
        bloom=parsed.tool.bloom,
    )


def load(directory: pathlib.Path) -> Manifest:
    """Reads the manifest of the module in a directory.

    Args:
        directory: The module directory.

    Returns:
        The manifest.

    Raises:
        ManifestError: There is no valid manifest in the directory.
    """
    path = directory / "pyproject.toml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ManifestError([f"Cannot read {path}: {e.strerror}."]) from e
    return parse(text)
