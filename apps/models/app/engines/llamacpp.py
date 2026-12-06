"""The `llamacpp` engine: one `llama-server` process per loaded model."""

import dataclasses
import math
import pathlib

from app import catalog
from app import ledger
from app.engines import process

# llama-server keeps recent prompts in RAM to reuse them, 8 GiB of it by
# default: bounded, so that Bloom can account for it. A long prompt of a
# hybrid model takes 0.5–1.1 GiB there (Qwen4, measured), so this keeps two.
_CACHE_RAM_MB = 2048
# System RAM an instance on a GPU holds: that cache and the process itself.
_RAM_MB = _CACHE_RAM_MB + 300
_MIB = 1024 * 1024
# With experts in RAM, each physical batch streams their weights to the GPU:
# larger batches stream them fewer times per prompt.
_EXPERTS_UBATCH = 1024


@dataclasses.dataclass(frozen=True)
class Config:
    """How to run one GGUF model.

    Attributes:
        model_path: The GGUF file (the first shard of a split model, which
            llama-server finds the others next to).
        context: Context size in tokens.
        embedding: Serve embeddings instead of completions.
        projector: The vision projector, run on the CPU.
        one_window: Serve one request at a time, with the whole window: a
            variant with a fixed window.
        kv_cache: The type its KV cache is quantized to.
        experts: Expert layers that may run from RAM, as many as the grant
            leaves out.
        cpu_tensors: Tensor patterns kept in RAM whatever the grant.
        mapped: Read the weights mapped from their files, and large tables
            row by row as needed, as its memory was measured.
    """

    model_path: pathlib.Path
    context: int
    embedding: bool
    projector: pathlib.Path | None = None
    one_window: bool = False
    kv_cache: str | None = None
    experts: catalog.Experts | None = None
    cpu_tensors: tuple[str, ...] = ()
    mapped: bool = False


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
    ) -> ledger.Need:
        """Returns the catalog's need, or what it learned, on any kind.

        llama.cpp holds weights, KV cache and compute buffers wherever it
        runs, so the kind does not change the total. On a GPU it also
        holds its prompt cache, itself and a vision projector in RAM; it
        runs in nothing less than its want, but for a mixture of experts,
        whose expert layers may run from RAM: from the file they are mapped
        from, when its weights are (then they take no RAM of its own).
        """
        memory = variant.memory
        want = learned_mb or memory.estimate_mb(context)
        if kind == "cpu":
            return ledger.Need(want, want)
        experts = memory.experts
        projector = sum(
            math.ceil(file.bytes / _MIB)
            for file in variant.source.files
            if file.component == "mmproj"
        )
        return ledger.Need(
            want,
            want - (experts.layers * experts.layer_mb if experts else 0),
            (memory.ram_mb or _RAM_MB) + projector,
            spill=0 if memory.mapped_mb else 1,
            mapped_mb=memory.mapped_mb,
        )

    def learns(self, instance: ledger.Instance) -> bool:
        """True: llama-server allocates at load all it will hold."""
        del instance  # Every instance.
        return True

    async def spawn(
        self, spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> process.ProcessHandle:
        """Starts `llama-server` for `spec` on `device` within its grant.

        A grant below its want leaves the experts of as many layers in RAM
        as it falls short by; the context is the same whatever the grant.
        """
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
        if config.projector:
            command += ["--mmproj", str(config.projector)]
            command += ["--no-mmproj-offload"]
        if config.one_window:
            command += ["--parallel", "1"]
        if config.kv_cache:
            command += ["--cache-type-k", config.kv_cache]
            command += ["--cache-type-v", config.kv_cache]
            # A quantized V cache needs flash attention.
            command += ["--flash-attn", "on"]
        if config.experts and on_gpu:
            need = next(p for p in spec.placements if p.device == device).need
            moved = (grant_mb - need.min_mb) // config.experts.layer_mb
            in_ram = max(0, config.experts.layers - moved)
            command += ["--n-cpu-moe", str(in_ram)]
            command += ["--ubatch-size", str(_EXPERTS_UBATCH)]
        if config.cpu_tensors:
            command += [
                "--override-tensor",
                ",".join(f"{pattern}=CPU" for pattern in config.cpu_tensors),
            ]
        if config.mapped:
            command += ["--load-mode", "mmap", "--lazy-mode", "on"]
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
