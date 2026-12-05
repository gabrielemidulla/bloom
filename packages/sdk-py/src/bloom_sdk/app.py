"""`Module`: the FastAPI app of a Bloom module."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
import contextlib
import http
import os
import pathlib
import sys
from typing import Any

import fastapi
from fastapi import routing
import pydantic

from bloom_sdk import core as core_lib
from bloom_sdk import db as db_lib
from bloom_sdk import events as events_lib
from bloom_sdk import inference
from bloom_sdk import items as items_lib
from bloom_sdk import tools as tools_lib

Lifespan = Callable[
    [fastapi.FastAPI], contextlib.AbstractAsyncContextManager[Any]
]

# Where a module keeps its data when it runs outside core.
DEV_DATA_DIR = pathlib.Path(".bloom") / "data"


# How soon `busy` holds its call to core again once core dropped it.
_BUSY_RETRY_SECONDS = 5.0


def _operation_id(route: routing.APIRoute) -> str:
    return route.name


def _check_advanced(settings: type[pydantic.BaseModel]) -> None:
    """Checks the settings fields marked for Advanced mode only.

    Simple mode does not show them, so nobody there could fill one in.
    """
    schema = settings.model_json_schema()
    for name, field in schema.get("properties", {}).items():
        mark = field.get("x-bloom-advanced", False)
        if not isinstance(mark, bool):
            raise TypeError(
                f"Settings field {name!r}: x-bloom-advanced must be True or "
                f"False, not {mark!r}."
            )
        if mark and name in schema.get("required", []):
            raise TypeError(
                f"Settings field {name!r} is shown in Advanced mode only, so "
                "it needs a default: people in Simple mode cannot fill it in."
            )


class Module[SettingsT: pydantic.BaseModel](fastapi.FastAPI):
    """A Bloom module's app: FastAPI, plus what Bloom gives a module.

        import bloom_sdk
        import pydantic

        class Settings(pydantic.BaseModel):
            greeting: str = "Hello"

        app = bloom_sdk.Module(settings=Settings)

        @app.get("/hello")
        async def hello(user: bloom_sdk.User) -> dict[str, str]:
            settings = await app.settings()
            return {"message": f"{settings.greeting}, {user.name}!"}

    Operation ids are the endpoint function names. On startup, the SQL
    migrations in `migrations/` are applied to `db`.

    Attributes:
        module_id: The module id, from `BLOOM_MODULE_ID`.
        data_dir: The module's private, persistent directory.
        db: The module's SQLite database, in `data_dir`.
        models: The module's models, by slot.
        events: Events to push to the dashboards.
        tools: Calls tools for the user being served; needs the `tools`
            permission.
        items: Lists the module's items in the dashboard; needs `items`
            under `[tool.bloom.ui]`.
        core: The client for calls back to core.
    """

    def __init__(
        self,
        *,
        settings: type[SettingsT] | None = None,
        lifespan: Lifespan | None = None,
        **kwargs: Any,
    ) -> None:
        """Creates the app.

        Args:
            settings: The Pydantic model of the module's settings. Give
                every field a default: the admin may not have set it yet.
                A field for people in Advanced mode only says so with
                `pydantic.Field(json_schema_extra={"x-bloom-advanced":
                True})`; its value applies in both modes.
            lifespan: Your own startup and shutdown, as in FastAPI.
            **kwargs: Passed to `fastapi.FastAPI`.

        Raises:
            TypeError: A settings field marked advanced has no default, or
                its mark is not `True` or `False`.
        """
        if settings is not None:
            _check_advanced(settings)
        kwargs.setdefault("generate_unique_id_function", _operation_id)
        super().__init__(lifespan=self._lifespan, **kwargs)
        self._settings_model = settings
        self._user_lifespan = lifespan
        self.module_id = os.environ.get("BLOOM_MODULE_ID", "")
        self.data_dir = pathlib.Path(
            os.environ.get("BLOOM_DATA_DIR") or DEV_DATA_DIR
        )
        self.db = db_lib.Database(self.data_dir / "module.sqlite3")
        self.core = core_lib.Core()
        self.models = inference.Models(self.core)
        self.events = events_lib.Events(self.core)
        self.tools = tools_lib.Tools(self.core)
        self.items = items_lib.Items(self.core)
        # One call to core holds the module up for every `busy` block.
        self._busy = 0
        self._holding: asyncio.Task[None] | None = None
        self.items.routes(self)
        self._offered: dict[str, tools_lib._Offered] = {}
        tools_lib.routes(self, self._offered)
        self.add_exception_handler(core_lib.BloomError, _bloom_error)
        self.add_exception_handler(PermissionError, self._permission_error)
        self.add_exception_handler(ProblemError, _problem_error)
        self.add_api_route("/_bloom/health", _health, include_in_schema=False)
        self.add_api_route(
            "/_bloom/settings-schema",
            self._settings_schema,
            include_in_schema=False,
        )

    @contextlib.asynccontextmanager
    async def _lifespan(self, app: fastapi.FastAPI) -> AsyncIterator[None]:
        try:
            self.db.migrate(pathlib.Path("migrations"))
            if self._user_lifespan is None:
                yield
            else:
                async with self._user_lifespan(app):
                    yield
        except PermissionError as e:
            _explain_denial(e, self.data_dir)
            raise
        finally:
            await self.core.aclose()
            self.db.close()

    @contextlib.asynccontextmanager
    async def busy(self) -> AsyncIterator[None]:
        """Keeps the module running while it works in the background.

        Core stops a module nobody has used for its `idle_timeout`. Work
        inside this block, such as a long job or a reply nobody watches,
        counts as use: core holds a call open for it. Core still stops the
        module an hour past its idle timeout after a person last used it,
        so work stuck forever does not keep it up. Outside Bloom it does
        nothing.

        Example:
            async with app.busy():
                await render(job)
        """
        if not self.core.connected:
            yield
            return
        self._busy += 1
        if self._holding is None:
            self._holding = asyncio.create_task(self._hold_busy())
        try:
            yield
        finally:
            self._busy -= 1
            if not self._busy and self._holding is not None:
                holding, self._holding = self._holding, None
                holding.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await holding

    async def _hold_busy(self) -> None:
        while True:
            # Ends only if core restarts or drops it: held again soon.
            with contextlib.suppress(core_lib.BloomError):
                await self.core.request("POST", "/module/busy")
            await asyncio.sleep(_BUSY_RETRY_SECONDS)

    def _settings_schema(self) -> dict[str, Any]:
        if self._settings_model is None:
            return {"type": "object", "properties": {}}
        return self._settings_model.model_json_schema()

    def tool[F: Callable[..., Awaitable[Any]]](
        self, *, risk: tools_lib.Risk, name: str | None = None
    ) -> Callable[[F], F]:
        """Offers an async function as a tool, `<module id>.<name>`.

            @app.tool(risk="read")
            async def count_notes(user: bloom_sdk.User, tag: str = "") -> int:
                \"\"\"Counts the user's notes, optionally with a tag.\"\"\"

        Its arguments are its typed parameters, or one Pydantic model;
        a `bloom_sdk.User` parameter gets the user it runs for. The
        docstring is its description: the model reads it to decide when
        to call it. It returns anything JSON can encode.

        Args:
            risk: `read` if it only reads, `write` if it changes something,
                `destructive` if that cannot be undone. The assistant runs
                read tools freely, asks before writes unless the user lets
                it, and always asks before destructive ones.
            name: Its name; the function's name if omitted.

        Returns:
            The decorator, which returns the function unchanged.
        """

        def register(function: F) -> F:
            offered = tools_lib.describe(function, risk, name)
            self._offered[offered.name] = offered
            return function

        return register

    async def settings(self) -> SettingsT:
        """Returns the module's settings, as stored by the admin.

        Outside core, e.g. under `bloom-module dev`, these are the defaults.

        Returns:
            The settings, validated by the model given to `Module`.

        Raises:
            TypeError: No settings model was given to `Module`.
            bloom_sdk.BloomError: Core refused or is unreachable.
        """
        if self._settings_model is None:
            raise TypeError("Pass settings=YourModel to bloom_sdk.Module.")
        if not self.core.connected:
            return self._settings_model()
        response = await self.core.request("GET", "/module/settings")
        return self._settings_model.model_validate(response.json())

    async def save_settings(self, settings: SettingsT) -> None:
        """Stores new settings for the module, as the admin would.

        Args:
            settings: The settings.

        Raises:
            bloom_sdk.BloomError: Core refused or is unreachable.
        """
        await self.core.request(
            "PUT", "/module/settings", json=settings.model_dump(mode="json")
        )

    async def _permission_error(
        self, request: fastapi.Request, exc: Exception
    ) -> fastapi.Response:
        """Answers a refused file or network access, and says why in the log."""
        del request  # Unused.
        assert isinstance(exc, PermissionError)
        _explain_denial(exc, self.data_dir)
        return _problem(
            http.HTTPStatus.INTERNAL_SERVER_ERROR,
            "sandbox_refused",
            "The module was not allowed to do something it tried. Its log "
            "says what.",
        )


def _explain_denial(error: PermissionError, data_dir: pathlib.Path) -> None:
    """Logs why a sandboxed module was refused, and what to do instead.

    Bloom's sandbox (`BLOOM_SANDBOX` is set) refuses files outside the
    module's own code, virtualenv and data directory, and network
    connections to hosts its manifest does not declare.
    """
    if not os.environ.get("BLOOM_SANDBOX"):
        return
    path = error.filename
    if path is None:
        message = (
            f"{error}: network access is limited to the hosts the module "
            "declares in [tool.bloom.sandbox] network, over HTTPS; core is "
            "reached with app.core, app.models and the rest of the SDK."
        )
    elif pathlib.Path(os.path.abspath(path)).is_relative_to(data_dir):
        return
    else:
        message = (
            f"{error}: {path} is outside this module's sandbox. A module "
            f"may write only in its data directory, {data_dir} "
            "(app.data_dir, or BLOOM_DATA_DIR), and read its own code and "
            "virtualenv. Files of the people who use it reach it only "
            "through Bloom's API."
        )
    print(f"[bloom] {message}", file=sys.stderr, flush=True)  # noqa: T201


def _health() -> dict[str, str]:
    return {"status": "ok"}


class ProblemError(Exception):
    """Answers a request with an error, as an RFC 9457 problem document.

        raise bloom_sdk.ProblemError(
            404, "note_not_found", "There is no such note. It may have been "
            "deleted.")

    Attributes:
        status: The HTTP status.
        code: A stable code clients can tell errors apart by.
        detail: What happened and what to do next, for people.
    """

    def __init__(self, status: int, code: str, detail: str) -> None:
        """Creates the error."""
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def _problem(status: int, code: str, detail: str) -> fastapi.Response:
    return fastapi.responses.JSONResponse(
        {
            "type": "about:blank",
            "title": http.HTTPStatus(status).phrase,
            "status": status,
            "detail": detail,
            "code": code,
        },
        status_code=status,
        media_type="application/problem+json",
    )


async def _problem_error(
    request: fastapi.Request, exc: Exception
) -> fastapi.Response:
    del request  # Unused.
    assert isinstance(exc, ProblemError)
    return _problem(exc.status, exc.code, exc.detail)


async def _bloom_error(
    request: fastapi.Request, exc: Exception
) -> fastapi.Response:
    """Answers a failed call to core as a problem document, not a crash.

    The code is core's (or the model manager's), e.g.
    `model_not_downloaded`, so that the UI can say what to do.
    """
    del request  # Unused.
    assert isinstance(exc, core_lib.BloomError)
    return _problem(
        http.HTTPStatus.BAD_GATEWAY,
        exc.code or "bloom_unavailable",
        str(exc),
    )
