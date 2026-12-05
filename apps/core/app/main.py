"""Entry point of the API: `uvicorn app.main:app`."""

from collections.abc import AsyncIterator
import contextlib
import logging

import fastapi

from app import config
from app import telemetry
from app.api.v1 import todos


@contextlib.asynccontextmanager
async def _lifespan(app: fastapi.FastAPI) -> AsyncIterator[None]:
    """Runs the startup work of the server: configures logging.

    Args:
        app: The application being started.

    Yields:
        Nothing: control returns to the server while it runs.
    """
    del app  # Unused.
    logging.basicConfig(
        level=config.get_settings().log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    yield


def create_app() -> fastapi.FastAPI:
    """Builds the FastAPI application.

    Reads no settings and opens no connections, so it stays cheap: the OpenAPI
    schema is exported by importing the app. Do startup work in `_lifespan`.

    Returns:
        The configured application.
    """
    app = fastapi.FastAPI(
        lifespan=_lifespan,
        title="To-do API",
        version="0.1.0",
        # Operation ids are the endpoint function names, so the generated
        # TypeScript client exposes them as e.g. `listTodos` and `createTodo`.
        generate_unique_id_function=lambda route: route.name,
    )
    app.include_router(todos.router, prefix="/api/v1")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    telemetry.setup(app, service_name="backend")
    return app


app = create_app()
