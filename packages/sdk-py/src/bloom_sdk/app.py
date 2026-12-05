"""`Module`: the FastAPI app of a Bloom module."""

from collections.abc import AsyncIterator, Awaitable, Callable
import contextlib
import http
import os
import pathlib
from typing import Any

import fastapi
from fastapi import routing
import pydantic

from bloom_sdk import core as core_lib
from bloom_sdk import db as db_lib
from bloom_sdk import events as events_lib
from bloom_sdk import inference
from bloom_sdk import tools as tools_lib

Lifespan = Callable[
    [fastapi.FastAPI], contextlib.AbstractAsyncContextManager[Any]
]

# Where a module keeps its data when it runs outside core.
DEV_DATA_DIR = pathlib.Path(".bloom") / "data"


def _operation_id(route: routing.APIRoute) -> str:
    return route.name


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
            lifespan: Your own startup and shutdown, as in FastAPI.
            **kwargs: Passed to `fastapi.FastAPI`.
        """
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
        self._offered: dict[str, tools_lib._Offered] = {}
        tools_lib.routes(self, self._offered)
        self.add_exception_handler(core_lib.BloomError, _bloom_error)
        self.add_exception_handler(ProblemError, _problem_error)
        self.add_api_route("/_bloom/health", _health, include_in_schema=False)
        self.add_api_route(
            "/_bloom/settings-schema",
            self._settings_schema,
            include_in_schema=False,
        )

    @contextlib.asynccontextmanager
    async def _lifespan(self, app: fastapi.FastAPI) -> AsyncIterator[None]:
        self.db.migrate(pathlib.Path("migrations"))
        try:
            if self._user_lifespan is None:
                yield
            else:
                async with self._user_lifespan(app):
                    yield
        finally:
            await self.core.aclose()
            self.db.close()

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
