"""Entry point of the model manager: `uvicorn app.main:app --port 4101`."""

from collections.abc import AsyncIterator, Callable
import contextlib
import logging

import fastapi

from app import catalog
from app import config
from app import hardware
from app import problems
from app import runtime
from app.api import catalog as catalog_api
from app.api import deps
from app.api import downloads
from app.api import events
from app.api import inference
from app.api import library
from app.api import loaded
from app.api import providers
from app.api import roles
from app.api import storage

_LOG = logging.getLogger(__name__)


def create_runtime(settings: config.Settings) -> runtime.Runtime:
    """Loads the catalog and probes the hardware for a real runtime.

    Args:
        settings: Service settings.

    Returns:
        The runtime, not yet started.
    """
    loaded_catalog = catalog.load(
        [settings.catalog_dir, settings.data_dir / "catalog"]
    )
    hw = hardware.detect(settings.ram_mb, settings.gpu_mb)
    _LOG.info(
        "Devices: %s",
        ", ".join(f"{d.id} ({d.budget_mb} MiB)" for d in hw.devices),
    )
    return runtime.Runtime(settings, loaded_catalog, hw)


def create_app(
    make_runtime: Callable[[config.Settings], runtime.Runtime] = (
        create_runtime
    ),
) -> fastapi.FastAPI:
    """Builds the FastAPI application.

    Reads no settings and opens nothing, so the OpenAPI schema can be
    exported by importing the app. Startup work happens in the lifespan.

    Args:
        make_runtime: Builds the runtime at startup; tests pass fakes here.

    Returns:
        The configured application.
    """

    @contextlib.asynccontextmanager
    async def lifespan(app: fastapi.FastAPI) -> AsyncIterator[None]:
        settings = config.get_settings()
        logging.basicConfig(
            level=settings.log_level,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        rt = make_runtime(settings)
        app.state.runtime = rt
        try:
            await rt.start()
        except runtime.PullError as error:
            # A mistake in the settings: its message says what to change.
            # The server still prints where the start stopped, but the
            # message comes first and no traceback of ours follows it.
            _LOG.critical("%s", error)
            await rt.close()
            raise SystemExit(1) from None
        try:
            yield
        finally:
            await rt.close()

    app = fastapi.FastAPI(
        lifespan=lifespan,
        title="Bloom model manager",
        version="0.1.0",
        # Operation ids are the endpoint function names.
        generate_unique_id_function=lambda route: route.name,
    )
    problems.install(app)
    protected = [fastapi.Depends(deps.require_token)]
    for router in (
        catalog_api.router,
        downloads.router,
        roles.router,
        providers.router,
        loaded.router,
        storage.router,
        library.router,
        events.router,
        inference.router,
    ):
        app.include_router(
            router,
            dependencies=protected,
            responses=problems.responses(401),
        )

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
