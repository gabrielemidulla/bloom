"""The `llamacpp` engine: one `llama-server` process per loaded model."""

import dataclasses
import pathlib

from app import catalog
from app import scheduler
from app.engines import process

# llama-server keeps recent prompts in RAM to reuse them, 8 GiB of it by
# default: bounded, so that Bloom can account for it.
_CACHE_RAM_MB = 1024
# System RAM an instance on a GPU holds: that cache and the process itself.
_RAM_MB = _CACHE_RAM_MB + 300


@dataclasses.dataclass(frozen=True)
class Config:
    """How to run one GGUF model.

    Attributes:
        model_path: The GGUF file (the first part of a split model).
        context: Context size in tokens.
        embedding: Serve embeddings instead of completions.
    """

    model_path: pathlib.Path
    context: int
    embedding: bool


class LlamaCpp:
    """Runs `llama-server`.

    Args:
        binary: Path or name of `llama-server`.
        ports: Port allocator.
        log_dir: Where each instance's log goes.
    """

    def __init__(
        self, binary: str, ports: process.Ports, log_dir: pathlib.Path
    ) -> None:
        self._binary = binary
        self._ports = ports
        self._log_dir = log_dir

    def need(
        self,
        variant: catalog.Variant,
        kind: str,
        context: int,
        learned_mb: int | None = None,
    ) -> scheduler.Need:
        """Returns the catalog's need, or what it learned, on any kind.

        llama.cpp holds weights, KV cache and compute buffers wherever it
        runs, so the kind does not change the total. It runs in nothing
        less: with part of a model on the CPU it is several times slower.
        On a GPU it also holds its prompt cache and itself in RAM.
        """
        want = learned_mb or variant.memory.estimate_mb(context)
        return scheduler.Need(want, want, 0 if kind == "cpu" else _RAM_MB)

    def learns(self, instance: scheduler.Instance) -> bool:
        """True: llama-server allocates at load all it will hold."""
        del instance  # Every instance.
        return True

    async def spawn(
        self, spec: scheduler.LoadSpec, device: str, grant_mb: int
    ) -> process.ProcessHandle:
        """Starts `llama-server` for `spec` on `device`; it needs its want."""
        del grant_mb  # Always its want.
        config: Config = spec.config
        port = self._ports.take()
        on_gpu = device != "cpu"
        command = [
            self._binary,
            "--model",
            str(config.model_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--ctx-size",
            str(config.context),
            "--n-gpu-layers",
            "999" if on_gpu else "0",
            "--alias",
            spec.key,
            "--no-webui",
            "--cache-ram",
            str(_CACHE_RAM_MB),
        ]
        if config.embedding:
            # A whole input must fit in one physical batch to be embedded.
            batch = str(config.context)
            command += ["--embedding", "--batch-size", batch]
            command += ["--ubatch-size", batch]
        try:
            return await process.start(
                command,
                port=port,
                device=device,
                log_path=self._log_dir / f"{spec.key}.log",
                env=process.device_env(device),
            )
        except OSError as error:
            self._ports.give_back(port)
            raise RuntimeError(
                f"cannot run {self._binary!r} ({error.strerror}); install "
                "llama.cpp or set BLOOM_MODELS_LLAMA_SERVER"
            ) from error

    async def health(self, handle: process.ProcessHandle) -> bool:
        """Returns whether the model is loaded (`/health` answers 200)."""
        return await process.health(handle, "/health")

    async def stop(self, handle: process.ProcessHandle) -> None:
        """Stops the server and frees its port."""
        await process.stop(handle)
        self._ports.give_back(process.port_of(handle))
