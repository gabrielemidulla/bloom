"""Wires catalog, store, state, scheduler and engines into one service."""

import asyncio
from collections.abc import AsyncIterator, Sequence
import contextlib
import datetime
import logging
import time

import httpx

from app import catalog as catalog_lib
from app import config
from app import events
from app import hardware
from app import ledger
from app import library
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
# How often a library checkpoint's first pictures are sampled.
_SAMPLE_SECONDS = 0.25
# What a person can do about each cause of an `insufficient_memory`.
_ACTIONS = {
    "pinned": "unpin a model",
    "others": "close programs using that memory",
    "stray": "restart the model manager",
    "unreadable": "check the GPU driver with `nvidia-smi`, then try again",
}


class PullError(Exception):
    """`BLOOM_MODELS_PULL` names a variant the catalog does not have."""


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
        engines: dict[str, ledger.Engine] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        usage: sched.ReadUsage = hardware.usage,
    ) -> None:
        self.settings = settings
        self.catalog = catalog
        self.hardware = hw
        self.usage = usage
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
        secret_key = settings.secret_key
        self.library = library.Library(
            settings.data_dir,
            catalog,
            self.store,
            self.state,
            self.client,
            secret_key.get_secret_value() if secret_key else None,
            settings.hf_endpoint,
            hf_token.get_secret_value() if hf_token else None,
        )
        ports = process.Ports(settings.engine_port)
        logs = settings.data_dir / "logs"
        self.engines: dict[str, ledger.Engine] = {
            "llamacpp": llamacpp.LlamaCpp(
                settings.llama_server, ports, logs, self.store.models
            ),
            "speech": speech.Speech(ports, logs),
            "sdcpp": sdcpp.SdCpp(
                settings.sd_server,
                ports,
                logs,
                self.client,
                self.library.links,
            ),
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
            names={
                device.id: hardware.called(device.id, hw.gpus)
                for device in hw.devices
            },
            warm_for=settings.warm_for,
            on_event=self._on_instance_event,
            queue_max=settings.queue_max,
            queue_timeout=settings.queue_timeout,
            load_timeout=settings.load_timeout,
        )
        self.library.loaded = lambda key: self.scheduler.get(key) is not None
        self._loaded_at: dict[str, datetime.datetime] = {}
        self._reaper: asyncio.Task | None = None

    async def start(self) -> None:
        """Starts the keep-alive reaper and the downloads asked at start.

        Raises:
            PullError: `BLOOM_MODELS_PULL` names a variant the catalog does
                not have.
        """
        pulled = [self.catalog.variant(name) for name in self.settings.pull]
        unknown = [
            name
            for name, found in zip(self.settings.pull, pulled, strict=True)
            if found is None
        ]
        if unknown:
            message = (
                f"BLOOM_MODELS_PULL names {', '.join(unknown)}, which the "
                "catalog does not have. Use variant ids from GET /catalog, "
                "e.g. flux.2-klein-4b-q4_0, separated by commas."
            )
            raise PullError(message)
        for found in pulled:
            assert found is not None
            missing = self.store.missing_bytes(found[1])
            if not missing:
                _LOG.info("Pulling %s: already downloaded", found[1].id)
                continue
            self.downloader.start(*found)
            _LOG.info(
                "Pulling %s: %.1f GB to fetch", found[1].id, missing / 1e9
            )
        self._reaper = asyncio.create_task(self._reap_forever())

    async def close(self) -> None:
        """Stops downloads, the reaper and every engine."""
        if self._reaper:
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper
        await self.downloader.close()
        await self.library.close()
        await self.scheduler.shutdown()
        await self.client.aclose()

    async def _reap_forever(self) -> None:
        while True:
            await asyncio.sleep(_REAP_INTERVAL)
            try:
                await self.scheduler.reap()
            except Exception:  # Keep reaping whatever one stop did.
                _LOG.exception("Reaping instances failed")

    def name(self, variant_id: str) -> str:
        """Returns the name of a variant's model, or the id if unknown."""
        found = self.catalog.variant(variant_id)
        return found[0].name if found else variant_id

    def facts(self) -> resolve.Facts:
        """Returns what resolution needs, as of now."""
        return resolve.Facts(
            catalog=self.catalog,
            hardware=self.hardware,
            bindings=self.state.bindings(),
            context=self.settings.context,
            embed_context=self.settings.embed_context,
            need=self.need,
            store=self.store,
            remote=self.remote_models(),
            ram_cap_mb=self.settings.ram_mb,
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

    def need(
        self, variant: catalog_lib.Variant, kind: str, context: int
    ) -> ledger.Need:
        """Returns the engine's need, given what it learned, if anything."""
        learned = self.state.footprint_mb(variant.id, kind, context)
        return self.engines[variant.engine].need(
            variant, kind, context, learned
        )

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

    def spec(self, binding: state.Binding) -> ledger.LoadSpec:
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
                f"{model.name} does not fit on any device of this machine"
                f"{resolve.window(variant)}. Bind "
                f"{resolve.instead(facts, model, variant)} to the role.",
            )
        directory = self.store.variant_dir(variant)
        if variant.engine == "llamacpp":
            files = variant.source.files
            # The first of a split model's shards: llama-server finds the
            # rest next to it.
            gguf = min(
                f.path
                for f in files
                if f.component is None and f.path.endswith(".gguf")
            )
            projector = next(
                (f.path for f in files if f.component == "mmproj"), None
            )
            engine_config = llamacpp.Config(
                model_path=directory / gguf,
                context=resolve.context_for(facts, model, variant),
                embedding=model.capability == catalog_lib.Capability.EMBED,
                projector=directory / projector if projector else None,
                one_window=variant.context is not None,
                kv_cache=variant.kv_cache,
                experts=variant.memory.experts,
            )
        elif variant.engine == "sdcpp":
            assert model.image is not None
            engine_config = sdcpp.Config(
                model_dir=directory,
                one_piece=variant.memory.one_piece,
                encoder_in_ram=variant.memory.encoder_in_ram,
                references=bool(
                    variant.memory.ref_first_mb or variant.memory.ref_mb
                ),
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
        return ledger.LoadSpec(
            key=variant.id,
            engine=variant.engine,
            placements=tuple(candidates),
            keep_alive=keep_alive,
            config=engine_config,
            name=model.name,
        )

    @contextlib.asynccontextmanager
    async def acquire(
        self,
        spec: ledger.LoadSpec,
        fewer_references: Sequence[ledger.LoadSpec] = (),
        *,
        loras: Sequence[str] = (),
        without_loras: Sequence[ledger.LoadSpec] = (),
    ) -> AsyncIterator[ledger.Instance]:
        """Holds an instance busy, turning scheduler errors into problems.

        Args:
            spec: What to load.
            fewer_references: For a request with reference pictures,
                which need more memory: `spec` with one fewer, two fewer
                and so on, down to none. Where it does not fit, the
                refusal says how many would.
            loras: The names of the LoRAs a request draws with, which
                need more memory too.
            without_loras: For such a request, `spec` without them, then
                with each of `fewer_references` without them: where only
                that fits, the refusal names the LoRAs.

        Yields:
            The ready instance.

        Raises:
            problems.ProblemError: The queue is full or the wait timed out
                (429), or no device can hold it or it failed to start
                (503).
        """
        try:
            instance = await self.scheduler.acquire(spec)
        except sched.QueueFullError as error:
            raise problems.ProblemError(
                429,
                "queue_full",
                "Busy",
                f"{error} Try again in {error.retry_after} s.",
                headers={"Retry-After": str(error.retry_after)},
            ) from None
        except sched.InsufficientMemoryError as error:
            name = self.name(spec.key)
            fewer = self._fewer(fewer_references, loras, without_loras)
            if fewer is not None:
                said, instead = fewer
                raise problems.ProblemError(
                    503,
                    "insufficient_memory",
                    "Not enough memory",
                    f"{name} cannot {said}: {error}. {instead}"
                    + "".join(
                        f", or {action}"
                        for cause, action in _ACTIONS.items()
                        if cause in error.causes
                    )
                    + ".",
                ) from None
            found = self.catalog.variant(spec.key)
            window = resolve.window(found[1]) if found else ""
            instead = (
                resolve.instead(self.facts(), *found)
                if found
                else "a smaller model"
            )
            raise problems.ProblemError(
                503,
                "insufficient_memory",
                "Not enough memory",
                f"{name} cannot load{window}: {error}. "
                f"{_advice(error.causes, instead)}",
            ) from None
        except sched.LoadFailedError as error:
            log = self.settings.data_dir / "logs" / f"{spec.key}.log"
            raise problems.ProblemError(
                503,
                "engine_failed",
                "Model failed to start",
                f"{error}. See the engine log at {log}.",
            ) from None
        plain = not loras and not fewer_references
        try:
            async with self.measuring(instance, plain):
                yield instance
        finally:
            self.scheduler.release(instance)

    @contextlib.asynccontextmanager
    async def measuring(
        self, instance: ledger.Instance, plain: bool
    ) -> AsyncIterator[None]:
        """Learns what a library checkpoint holds while it draws.

        Its first pictures (`checkpoint.LEARN_PICTURES`) on a GPU at its
        whole grant, without LoRAs or reference pictures, are sampled for
        the most its engine holds; the library keeps the peak, and the
        checkpoint never wants less than it again (`checkpoint.memory`).

        Args:
            instance: The instance drawing.
            plain: Whether the request draws without LoRAs or references.
        """
        device = instance.placement.device
        handle = instance.handle
        if (
            not plain
            or instance.short
            or handle is None
            or hardware.kind(device) != "cuda"
            or not self.library.learning(instance.key)
        ):
            yield
            return
        peak = 0

        async def read() -> None:
            nonlocal peak
            found = await asyncio.to_thread(self.usage, device, [handle.pid])
            if found is not None and found.held_mb:
                peak = max(peak, found.held_mb.get(handle.pid, 0))

        async def sample() -> None:
            while True:
                await read()
                await asyncio.sleep(_SAMPLE_SECONDS)

        task = asyncio.create_task(sample())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            # Once more at the end: what it holds after its last step.
            await read()
            if peak:
                await self.library.learn(instance.key, peak)

    def _on_instance_event(self, kind: str, instance: ledger.Instance) -> None:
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

    def _fewer(
        self,
        fewer_references: Sequence[ledger.LoadSpec],
        loras: Sequence[str],
        without_loras: Sequence[ledger.LoadSpec],
    ) -> tuple[str, str] | None:
        """What a refused request cannot do, and what would fit instead.

        It names what to reduce only where the plan can tell: fewer
        reference pictures, fewer LoRAs, either, or both together; None
        where even the model alone does not fit.
        """
        asked = len(fewer_references)
        most = next(
            (
                asked - 1 - index
                for index, fewer in enumerate(fewer_references)
                if not self.scheduler.refuses(fewer)
            ),
            None,
        )
        pictures = "picture" if asked == 1 else "pictures"
        taking = f"take {asked} reference {pictures}"
        if most:
            fewer_pictures = (
                f"Send at most {most} reference "
                f"{'picture' if most == 1 else 'pictures'}"
            )
        else:
            fewer_pictures = "Send it without reference pictures"
        named = " and ".join(
            [", ".join(loras[:-1]), loras[-1]] if len(loras) > 1 else loras
        )
        drawing = f"draw with {named}"
        unlora = bool(loras) and not self.scheduler.refuses(without_loras[0])
        if most is not None and unlora:
            return (
                f"{taking} and {drawing}",
                f"{fewer_pictures}, or draw with fewer LoRAs",
            )
        if most is not None:
            return taking, fewer_pictures
        if unlora:
            return drawing, "Draw with fewer LoRAs"
        if loras and asked and not self.scheduler.refuses(without_loras[-1]):
            return (
                f"{taking} and {drawing}",
                "Send fewer reference pictures and draw with fewer LoRAs",
            )
        return None

    def _learn(self, instance: ledger.Instance) -> None:
        """Remembers what an instance held after its load, within bounds.

        Only for an engine that `learns`, and only at its whole want: what
        it holds in less says nothing of what it wants. A smaller figure is
        learnt only when the driver attributed it to the process: in a
        device's growth, another program freeing memory looks the same.
        """
        measured = instance.measured_mb
        found = self.catalog.variant(instance.key)
        engine = self.engines[instance.spec.engine]
        if (
            measured is None
            or found is None
            or instance.short
            or not engine.learns(instance)
        ):
            return
        model, variant = found
        kind = hardware.kind(instance.placement.device)
        context = resolve.context_for(self.facts(), model, variant)
        prior = engine.need(variant, kind, context).want_mb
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

    def view(self, instance: ledger.Instance) -> schemas.Loaded:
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
            estimate_mb=instance.placement.need.want_mb,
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
            notes=self.notes(instance),
        )

    def notes(
        self, instance: ledger.Instance, *, unnamed: bool = False
    ) -> list[schemas.Note]:
        """Says what an instance gives up to run, as things are now.

        `unnamed` says "other models" for the models next to it.
        """
        return [
            schemas.Note.model_validate(note, from_attributes=True)
            for note in self.scheduler.notes(instance, unnamed=unnamed)
        ]


def _advice(causes: frozenset[str], instead: str) -> str:
    """Says what a person can do about what keeps a model from loading.

    Args:
        causes: What keeps it from loading (`Plan.causes`).
        instead: What to bind in its place (`resolve.instead`).
    """
    actions = [action for cause, action in _ACTIONS.items() if cause in causes]
    if not actions:
        return f"Bind {instead} to the role."
    said = " or ".join(actions)
    said = said[0].upper() + said[1:]
    if causes == {"unreadable"}:
        return f"{said}."
    return f"{said}, or bind {instead}."


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)
