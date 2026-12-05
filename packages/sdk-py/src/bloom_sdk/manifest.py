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

Capability = Literal["chat", "embed", "stt", "tts", "image"]
Permission = Literal["models", "events"]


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
        tiers: Preferred models, best first; none means the system default.
    """

    slot: Annotated[str, pydantic.StringConstraints(pattern=_SLOT_PATTERN)]
    capability: Capability
    features: list[str] = []
    required: bool = True
    tiers: list[Tier] = []


class Ui(_Strict):
    """The module's web UI.

    Attributes:
        entry: Path of its HTML page, relative to the module directory.
        dev_url: URL of a development server for the UI, if any.
    """

    entry: str = "ui/index.html"
    dev_url: str | None = None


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


class _Project(pydantic.BaseModel):
    name: Annotated[str, pydantic.StringConstraints(pattern=ID_PATTERN)]
    version: str
    description: str = ""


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
        bloom: The `[tool.bloom]` table.
    """

    model_config = pydantic.ConfigDict(frozen=True)

    id: str
    version: str
    description: str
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
    "models": ModelSlot.model_fields,
    "tiers": Tier.model_fields,
}


_HINTS = {
    ("project", "name"): (
        " The name is the module id: lowercase letters, digits and dashes,"
        " starting with a letter, e.g. 'voice-notes'."
    ),
    ("tool", "bloom", "entrypoint"): (
        " Use 'module:attribute', e.g. 'main:app'."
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
        hint = _HINTS.get(loc, "")
        return f"{_location(loc)}: {error['msg']}{suffix}.{hint}"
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
