"""Wires catalog, store, state, scheduler and engines into one service."""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import dataclasses
import datetime
import logging
import time

import httpx

from app import catalog as catalog_lib
from app import config
from app import events
from app import hardware
from app import problems
from app import providers
from app import resolve
from app import scheduler as sched
from app import schemas
from app import state
from app import store as store_lib
from app.engines import llamacpp
from app.engines import process
from app.engines import sdcpp
from app.engines import speech

_LOG = logging.getLogger(__name__)
_REAP_INTERVAL = 5
# A measurement this far from the catalog's prior is more likely polluted
# (another program allocating during the load) or a broken prior than true.
_LEARN_RANGE = (0.6, 1.5)


class Runtime:
    """The service's state, built once at startup.

    Args:
        settings: Service settings.
        catalog: The loaded catalog.
        hw: Detected hardware.
        engines: Engines replacing the default ones, by name.
        transport: HTTP transport for downloads and engine requests; the
            network when omitted.
        usage: Reads what a device holds, given our engines' PIDs there.
    """

    def __init__(
        self,
        settings: config.Settings,
        catalog: catalog_lib.Catalog,
        hw: hardware.Hardware,
        engines: dict[str, sched.Engine] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        usage: sched.ReadUsage = hardware.usage,
    ) -> None:
        self.settings = settings
        self.catalog = catalog
        self.hardware = hw
        self.bus = events.Bus()
        self.state = state.Store(settings.data_dir / "state.sqlite3")
        self.store = store_lib.BlobStore(settings.data_dir)
        self.client = httpx.AsyncClient(
            transport=transport,
            # Hugging Face redirects to its CDN. Requests to a cloud
            # provider never follow one (see `providers`).
            follow_redirects=True,
            timeout=httpx.Timeout(10, read=None),
        )
        hf_token = settings.hf_token
        self.downloader = store_lib.Downloader(
            self.store,
            self.client,
            settings.hf_endpoint,
            hf_token.get_secret_value() if hf_token else None,
            lambda kind, download: self.bus.publish(
                f"download.{kind}", download
            ),
        )
        ports = process.Ports(settings.engine_port)
        logs = settings.data_dir / "logs"
        self.engines: dict[str, sched.Engine] = {
            "llamacpp": llamacpp.LlamaCpp(settings.llama_server, ports, logs),
            "speech": speech.Speech(ports, logs),
            "sdcpp": sdcpp.SdCpp(settings.sd_server, ports, logs, self.client),
            **(engines or {}),
        }
        gpus = [device.id for device in hw.devices if device.kind == "cuda"]
        caps = dict(zip(gpus, settings.gpu_mb or [], strict=False))
        if settings.ram_mb is not None:
            caps["cpu"] = settings.ram_mb
        self.scheduler = sched.Scheduler(
            self.engines,
            usage,
            reserve_mb={
                device.id: hardware.RAM_RESERVE_MB
                if device.kind == "cpu"
                else hardware.GPU_RESERVE_MB
                for device in hw.devices
            },
            cap_mb=caps,
            on_event=self._on_instance_event,
            queue_max=settings.queue_max,
            queue_timeout=settings.queue_timeout,
            load_timeout=settings.load_timeout,
        )
        self._loaded_at: dict[str, datetime.datetime] = {}
        self._reaper: asyncio.Task | None = None

    async def start(self) -> None:
        """Starts the keep-alive reaper."""
        self._reaper = asyncio.create_task(self._reap_forever())

    async def close(self) -> None:
        """Stops downloads, the reaper and every engine."""
        if self._reaper:
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper
        await self.downloader.close()
        await self.scheduler.shutdown()
        await self.client.aclose()

    async def _reap_forever(self) -> None:
        while True:
            await asyncio.sleep(_REAP_INTERVAL)
            try:
                await self.scheduler.reap()
            except Exception:  # Keep reaping whatever one stop did.
                _LOG.exception("Reaping instances failed")

    def facts(self) -> resolve.Facts:
        """Returns what resolution needs, as of now."""
        return resolve.Facts(
            catalog=self.catalog,
            hardware=self.hardware,
            bindings=self.state.bindings(),
            context=self.settings.context,
            embed_context=self.settings.embed_context,
            estimate=self.estimate,
            store=self.store,
            remote=self.remote_models(),
        )

    def remote_models(self) -> dict[str, providers.Remote]:
        """Returns every provider's offered models by variant id."""
        return {
            f"{provider.id}:{model.model}": providers.remote(provider, model)
            for provider in self.state.providers().values()
            for model in provider.models
        }

    def api_key(self, provider: state.Provider) -> str | None:
        """Returns a provider's key in the clear, if it has one."""
        blob = self.state.provider_key(provider.id)
        if not blob:
            return None
        secret = self.settings.secret_key
        if secret is None:
            raise problems.ProblemError(
                409,
                "secret_key_missing",
                "No secret key",
                "The model manager has no BLOOM_MODELS_SECRET_KEY, so it "
                "cannot read providers' keys. Set it to core's "
                "BLOOM_SECRET_KEY and restart it.",
            )
        return providers.decrypt(secret.get_secret_value(), provider, blob)

    def estimate(
        self, variant: catalog_lib.Variant, kind: str, context: int
    ) -> int:
        """Returns the learned footprint, else the engine's estimate."""
        learned = self.state.footprint_mb(variant.id, kind, context)
        if learned is not None:
            return learned
        return self.engines[variant.engine].estimate(variant, kind, context)

    def binding(
        self, role: str, capability: catalog_lib.Capability
    ) -> state.Binding:
        """Returns the binding of a role used for `capability`.

        Raises:
            problems.ProblemError: The role is unbound or for something else.
        """
        binding = self.state.binding(role)
        if binding is None:
            raise problems.ProblemError(
                404,
                "role_not_bound",
                "Role not bound",
                f"No model is bound to {role!r}. Bind one with "
                f"PUT /roles/{role} (POST /plan suggests one).",
            )
        if binding.capability != capability:
            raise problems.ProblemError(
                400,
                "capability_mismatch",
                "Wrong kind of model",
                f"{role!r} is a {binding.capability} role; this endpoint "
                f"needs {capability}.",
            )
        return binding

    def spec(self, binding: state.Binding) -> sched.LoadSpec:
        """Builds what the scheduler loads for a binding.

        Raises:
            problems.ProblemError: The variant is unknown, not downloaded,
                or too large for every device.
        """
        keep_alive = binding.keep_alive or self.settings.keep_alive
        found = self.catalog.variant(binding.variant)
        if found is None:
            raise problems.ProblemError(
                409,
                "variant_not_in_catalog",
                "Model removed from the catalog",
                f"{binding.role!r} is bound to {binding.variant!r}, which is "
                "no longer in the catalog. Bind the role again.",
            )
        model, variant = found
        missing = self.store.missing_bytes(variant)
        if missing:
            raise problems.ProblemError(
                409,
                "model_not_downloaded",
                "Model not downloaded",
                f"{model.name} ({variant.id}) is not downloaded yet: "
                f"{missing / 1e9:.1f} GB to go. Start it with POST /downloads "
                f'{{"variant": "{variant.id}"}}.',
            )
        facts = self.facts()
        candidates = resolve.placements(facts, model, variant)
        if not candidates:
            raise problems.ProblemError(
                503,
                "insufficient_memory",
                "Not enough memory",
                f"{model.name} does not fit on any device of this machine. "
                "Bind a smaller model to the role.",
            )
        directory = self.store.variant_dir(variant)
        if variant.engine == "llamacpp":
            gguf = sorted(
                file.path
                for file in variant.source.files
                if file.path.endswith(".gguf")
            )[0]
            engine_config = llamacpp.Config(
                model_path=directory / gguf,
                context=resolve.context_for(facts, model),
                embedding=model.capability == catalog_lib.Capability.EMBED,
            )
        elif variant.engine == "sdcpp":
            assert model.image is not None
            engine_config = sdcpp.Config(
                model_dir=directory,
                files={
                    str(file.component): directory / file.path
                    for file in variant.source.files
                },
                steps=model.image.steps,
                cfg_scale=model.image.cfg_scale,
            )
        else:
            engine_config = speech.Config(
                task=model.capability.value, model_dir=directory
            )
        ram = self.engines[variant.engine].host_ram_mb
        return sched.LoadSpec(
            key=variant.id,
            engine=variant.engine,
            placements=tuple(
                dataclasses.replace(placement, ram_mb=ram)
                for placement in candidates
            ),
            keep_alive=keep_alive,
            config=engine_config,
        )

    @contextlib.asynccontextmanager
    async def acquire(
        self, spec: sched.LoadSpec
    ) -> AsyncIterator[sched.Instance]:
        """Holds an instance busy, turning scheduler errors into problems.

        Yields:
            The ready instance.
        """
        try:
            instance = await self.scheduler.acquire(spec)
        except sched.QueueFullError as error:
            raise problems.ProblemError(
                429,
                "queue_full",
                "Busy",
                f"{error} Retry in {error.retry_after} s.",
                headers={"Retry-After": str(error.retry_after)},
            ) from None
        except sched.InsufficientMemoryError as error:
            causes = " or ".join(
                cause
                for cause, applies in (
                    ("unpin a model", error.pinned),
                    ("close programs using that memory", error.others),
                )
                if applies
            )
            raise problems.ProblemError(
                503,
                "insufficient_memory",
                "Not enough memory",
                f"{spec.key} cannot load: {error}. "
                + (
                    f"{causes.capitalize()}, or bind a smaller model."
                    if causes
                    else "Bind a smaller model to the role."
                ),
            ) from None
        except sched.LoadFailedError as error:
            raise problems.ProblemError(
                503,
                "engine_failed",
                "Model failed to start",
                f"{error}. See the engine log in the data directory.",
            ) from None
        try:
            yield instance
        finally:
            self.scheduler.release(instance)

    def _on_instance_event(self, kind: str, instance: sched.Instance) -> None:
        _LOG.info(
            "%s %s on %s (%s MiB)",
            kind.capitalize(),
            instance.key,
            instance.placement.device,
            instance.reserved_mb,
        )
        if kind == "loaded":
            self._loaded_at[instance.key] = _now()
            self._learn(instance)
        self.bus.publish(f"instance.{kind}", self.view(instance))
        if kind in ("unloaded", "failed"):
            self._loaded_at.pop(instance.key, None)

    def _learn(self, instance: sched.Instance) -> None:
        """Remembers what llama-server held after its load, within bounds.

        Only llama-server allocates at load all it ever holds. sd-server
        draws its buffers per picture and frees them after, the speech
        worker grows with the audio: learning from either would shrink the
        next reservation below what a request needs. A smaller figure is
        learnt only when the driver attributed it to the process: in a
        device's growth, another program freeing memory looks the same.
        """
        measured = instance.measured_mb
        found = self.catalog.variant(instance.key)
        if (
            measured is None
            or found is None
            or instance.spec.engine != "llamacpp"
        ):
            return
        kind = _kind(instance.placement.device)
        context = _context(instance.spec)
        prior = self.engines[instance.spec.engine].estimate(
            found[1], kind, context
        )
        low, high = _LEARN_RANGE
        if measured > high * prior:
            _LOG.warning(
                "%s held %s MiB on %s after loading, against a catalog "
                "estimate of %s MiB. Check its memory in the catalog.",
                instance.key,
                measured,
                instance.placement.device,
                prior,
            )
        if measured < low * prior or (
            measured < prior and not instance.measured_exactly
        ):
            return
        self.state.record_footprint(
            instance.key, kind, context, min(measured, int(high * prior))
        )

    def view(self, instance: sched.Instance) -> schemas.Loaded:
        """Describes an instance for the API."""
        bindings = self.state.bindings()
        roles = sorted(
            role
            for role, binding in bindings.items()
            if instance.key == binding.variant
        )
        found = self.catalog.variant(instance.key)
        idle_for = time.monotonic() - instance.last_used
        return schemas.Loaded(
            id=instance.key,
            model=found[0].id if found else None,
            variant=found[1].id if found else None,
            engine=instance.spec.engine,
            device=instance.placement.device,
            state=instance.state.value,
            estimate_mb=instance.placement.estimate_mb,
            measured_mb=instance.measured_mb,
            reserved_mb=instance.reserved_mb,
            pinned=instance.pinned,
            busy=instance.busy,
            keep_alive=instance.keep_alive,
            unloads_in=None
            if instance.pinned or instance.busy
            else max(0.0, instance.keep_alive - idle_for),
            loaded_at=self._loaded_at.get(instance.key),
            roles=roles,
        )


def _kind(device: str) -> str:
    return device.partition(":")[0]


def _context(spec: sched.LoadSpec) -> int:
    return (
        spec.config.context if isinstance(spec.config, llamacpp.Config) else 0
    )


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)
