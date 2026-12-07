"""The `llamacpp` engine: one `llama-server` process per loaded model.

A variant with a fixed window serves one conversation at a time, in one
slot. When such an instance stops, its slot (the conversation's KV cache
and the context checkpoints of a hybrid model) is saved to a file, and
restored when the same variant loads again, before its first request: the
conversation is not read again, and it may restart to grow. The file is
keyed by the model's file and the window, kept in the variant's directory
(deleted with it), and all such files are kept within `_CACHE_MB`, least
recently used first out. A save or restore that fails is logged, and the
model starts without it. What a slot holds is the tokens of the last
request and their cache: a later request reuses it only as far as its own
tokens are the same, as it would without a restart.
"""

import contextlib
import dataclasses
import hashlib
import logging
import math
import os
import pathlib
import shutil

import httpx

from app import catalog
from app import ledger
from app.engines import process

_LOG = logging.getLogger(__name__)

# llama-server keeps recent prompts in RAM to reuse them, 8 GiB of it by
# default: bounded, so that Bloom can account for it. A long prompt of a
# hybrid model takes 0.5–1.1 GiB there (Qwen4, measured): this keeps one,
# and the conversation going on stays in the slot's KV cache anyway.
_CACHE_RAM_MB = 1024
# System RAM the process itself holds next to a model on a GPU.
_PROCESS_MB = 300
_MIB = 1024 * 1024
# With experts in RAM, each physical batch streams their weights to the GPU:
# larger batches stream them fewer times per prompt.
_EXPERTS_UBATCH = 1024
# Disk all saved conversations may take: Qwen4's file is about 7.8 KB per
# token plus 190 MiB of checkpoints (1.1 GB at 113k tokens, measured).
_CACHE_MB = 4096
# A save leaves at least this much of the disk free besides the cache.
_DISK_FLOOR_MB = 1024
# Saving 1.1 GB took 0.7 s and restoring it 0.35 s; a stalled disk must not
# hold a load or a stop for long.
_SLOT_TIMEOUT = 30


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
    """

    model_path: pathlib.Path
    context: int
    embedding: bool
    projector: pathlib.Path | None = None
    one_window: bool = False
    kv_cache: str | None = None
    experts: catalog.Experts | None = None


class LlamaCpp:
    """Runs `llama-server`.

    Args:
        binary: Path or name of `llama-server`.
        ports: Port allocator.
        log_dir: Where each instance's log goes.
        models_dir: The store's variant directories, where conversations
            are saved across restarts (`<variant>/kv/`); None saves none.
    """

    def __init__(
        self,
        binary: str,
        ports: process.Ports,
        log_dir: pathlib.Path,
        models_dir: pathlib.Path | None = None,
    ) -> None:
        self._binary = binary
        self._ports = ports
        self._log_dir = log_dir
        self._models_dir = models_dir
        # Per port, the file its instance's slot is saved to, and whether
        # it is still to be restored.
        self._slots: dict[int, pathlib.Path] = {}
        self._restore: set[int] = set()
        if models_dir is not None:
            # Halves of saves a crash cut short.
            for partial in models_dir.glob("*/kv/*.partial"):
                partial.unlink(missing_ok=True)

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
        whose expert layers may run from RAM. Those are read for every
        token, so they are reserved there even when they are mapped from
        their file: page cache the kernel reclaimed would be read from disk
        again at each token. It restarts to grow only where its
        conversation is saved and restored across the restart (a fixed
        window): elsewhere a restart would lose it to gain a few layers.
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
            (memory.ram_mb or _PROCESS_MB) + _CACHE_RAM_MB + projector,
            regrows=bool(self._models_dir and variant.context),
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
            # Embeddings never reuse a prompt.
            "0" if config.embedding else str(_CACHE_RAM_MB),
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
            command += ["--n-cpu-moe", str(config.experts.layers - moved)]
            command += ["--ubatch-size", str(_EXPERTS_UBATCH)]
        slot = self._slot_file(spec)
        if slot is not None:
            slot.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            command += ["--slot-save-path", str(slot.parent)]
        try:
            handle = await process.start(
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
        if slot is not None:
            self._slots[port] = slot
            if slot.exists():
                self._restore.add(port)
        return handle

    async def health(self, handle: process.ProcessHandle) -> bool:
        """Returns whether the model is loaded (`/health` answers 200).

        Once it is, it restores the conversation it saved when it last
        stopped, if any, before it counts as loaded.
        """
        if not await process.health(handle, "/health"):
            return False
        port = process.port_of(handle)
        if port in self._restore:
            self._restore.discard(port)
            await self._restore_slot(handle, self._slots[port])
        return True

    async def stop(self, handle: process.ProcessHandle, keep: bool) -> None:
        """Stops the server; saves its conversation if it keeps one.

        Not saved, and any earlier save deleted, when not `keep`: the
        person unloaded it, and asked it to forget.
        """
        port = process.port_of(handle)
        slot = self._slots.pop(port, None)
        self._restore.discard(port)
        if slot is not None and not keep:
            slot.unlink(missing_ok=True)
        elif slot is not None and not handle.exited:
            await self._save_slot(handle, slot)
        await process.stop(handle)
        self._ports.give_back(port)

    def _slot_file(self, spec: ledger.LoadSpec) -> pathlib.Path | None:
        """Returns where an instance's conversation is saved, if it is.

        Only for one conversation at a time (a fixed window), never for
        embeddings. The name changes with the model's file, the window, its
        cache's type and the build of `llama-server`, so that no file is
        restored into what it was not made with.
        """
        config: Config = spec.config
        if not self._models_dir or config.embedding or not config.one_window:
            return None
        binary = shutil.which(self._binary)
        build = pathlib.Path(binary).resolve().stat() if binary else None
        made_with = "|".join(
            (
                str(config.model_path.resolve()),
                str(config.context),
                str(config.kv_cache),
                str(config.projector and config.projector.resolve()),
                f"{build.st_size}:{build.st_mtime_ns}" if build else "",
            )
        )
        digest = hashlib.sha256(made_with.encode()).hexdigest()[:16]
        return self._models_dir / spec.key / "kv" / f"{digest}.bin"

    async def _save_slot(
        self, handle: process.ProcessHandle, slot: pathlib.Path
    ) -> None:
        """Saves slot 0 to `slot`, within the disk the cache may take."""
        try:
            free_mb = shutil.disk_usage(slot.parent).free // _MIB
        except OSError:  # Its model was deleted while it ran.
            return
        if free_mb < _CACHE_MB + _DISK_FLOOR_MB:
            _LOG.warning(
                "Not saving the conversation of %s: %s MiB of disk free",
                slot.parent.parent.name,
                free_mb,
            )
            return
        partial = slot.with_suffix(".partial")
        try:
            # It holds the conversation's text: for its owner only.
            # llama-server truncates what it finds, keeping its mode.
            os.close(os.open(partial, os.O_WRONLY | os.O_CREAT, 0o600))
            await self._slot_action(handle, "save", partial.name)
        except (OSError, httpx.HTTPError, RuntimeError) as error:
            partial.unlink(missing_ok=True)
            _LOG.warning(
                "Could not save the conversation of %s: %s",
                slot.parent.parent.name,
                error,
            )
            return
        # A model deleted meanwhile takes its directory, and the file, along.
        with contextlib.suppress(OSError):
            os.replace(partial, slot)
            self._prune(slot)

    async def _restore_slot(
        self, handle: process.ProcessHandle, slot: pathlib.Path
    ) -> None:
        """Restores slot 0 from `slot`; one that does not fit is deleted."""
        try:
            await self._slot_action(handle, "restore", slot.name)
        except (httpx.HTTPError, RuntimeError) as error:
            slot.unlink(missing_ok=True)
            _LOG.warning(
                "Could not restore the conversation of %s, which starts "
                "afresh: %s",
                slot.parent.parent.name,
                error,
            )
            return
        # Most recently used, for `_prune`.
        with contextlib.suppress(OSError):
            os.utime(slot)

    async def _slot_action(
        self, handle: process.ProcessHandle, action: str, filename: str
    ) -> None:
        """Asks `llama-server` to save or restore slot 0.

        Raises:
            httpx.HTTPError: It could not be asked.
            RuntimeError: It refused, saying why.
        """
        root = handle.base_url.removesuffix("/v1")
        async with httpx.AsyncClient(timeout=_SLOT_TIMEOUT) as client:
            reply = await client.post(
                f"{root}/slots/0",
                params={"action": action},
                json={"filename": filename},
            )
        if reply.status_code != httpx.codes.OK:
            raise RuntimeError(reply.text[:300])

    def _prune(self, kept: pathlib.Path) -> None:
        """Deletes older files of `kept`'s variant, then the least used."""
        for other in kept.parent.iterdir():
            if other != kept:
                other.unlink(missing_ok=True)
        files = sorted(
            self._models_dir.glob("*/kv/*"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        total = 0
        for path in files:
            total += path.stat().st_size
            if total > _CACHE_MB * _MIB:
                path.unlink(missing_ok=True)
