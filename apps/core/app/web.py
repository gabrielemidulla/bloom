"""Serves the built dashboard and the module UI SDK, when they exist."""

import pathlib

import fastapi

from app import deps
from app import problems

# Loaded by sandboxed module UIs; `cors` lets their opaque origin read it.
_SDK_HEADERS = {"Cache-Control": "no-cache"}


def _file_in(root: pathlib.Path, path: str) -> pathlib.Path | None:
    """Returns a file under a directory, refusing paths that leave it."""
    root = root.resolve()
    target = (root / path).resolve()
    if target.is_relative_to(root) and target.is_file():
        return target
    return None


def _not_found() -> problems.ApiError:
    return problems.ApiError(
        404, "not_found", "There is nothing at this address."
    )


def install(app: fastapi.FastAPI) -> None:
    """Adds the routes serving `/sdk/v1/*` and the dashboard at `/`.

    Unknown paths outside `/api/` get the dashboard's `index.html`, so that
    its client-side routes load directly.

    Args:
        app: The application; call this after adding every other route.
    """

    @app.get("/sdk/v1/{path:path}", include_in_schema=False)
    def sdk_file(
        path: str, settings: deps.Settings
    ) -> fastapi.responses.FileResponse:
        target = _file_in(settings.sdk_js_dir, path)
        if target is None:
            raise _not_found()
        return fastapi.responses.FileResponse(target, headers=_SDK_HEADERS)

    @app.get("/{path:path}", include_in_schema=False)
    def dashboard_file(
        path: str, settings: deps.Settings
    ) -> fastapi.responses.FileResponse:
        index = settings.web_dir / "index.html"
        if path == "api" or path.startswith("api/") or not index.is_file():
            raise _not_found()
        target = _file_in(settings.web_dir, path) or index
        return fastapi.responses.FileResponse(target)
