"""The `speech` engine: Bloom's worker for faster-whisper and Kokoro.

Each loaded speech model is a `python -m app.speech_worker` process serving
the OpenAI audio endpoints, so it is placed, measured and stopped like any
other engine. Its libraries come with the `speech` extra.
"""

import dataclasses
import pathlib
import sys

from app import catalog
from app import ledger
from app.engines import process

# System RAM a worker on a GPU holds: Python, CTranslate2 or ONNX Runtime
# and their CUDA libraries. Not measured yet; on the safe side.
_RAM_MB = 1024


@dataclasses.dataclass(frozen=True)
class Config:
    """How to run one speech model.

    Attributes:
        task: `stt` or `tts`.
        model_dir: Directory with the variant's files.
    """

    task: str
    model_dir: pathlib.Path


class Speech:
    """Runs the speech worker.

    Args:
        ports: Port allocator.
        log_dir: Where each instance's log goes.
    """

    def __init__(self, ports: process.Ports, log_dir: pathlib.Path) -> None:
        self._ports = ports
        self._log_dir = log_dir

    def need(
        self,
        variant: catalog.Variant,
        kind: str,
        context: int,
        learned_mb: int | None = None,
    ) -> ledger.Need:
        """Returns the catalog's need; speech models have no context.

        The worker runs in nothing less: its libraries take no budget.
        """
        del context, learned_mb  # No context; it never learns.
        want = variant.memory.estimate_mb(0)
        return ledger.Need(want, want, 0 if kind == "cpu" else _RAM_MB)

    def learns(self, instance: ledger.Instance) -> bool:
        """False: the worker grows with the audio after its load."""
        del instance  # No instance.
        return False

    async def spawn(
        self, spec: ledger.LoadSpec, device: str, grant_mb: int
    ) -> process.ProcessHandle:
        """Starts a worker for `spec` on `device`; it needs its want."""
        del grant_mb  # Always its want.
        config: Config = spec.config
        port = self._ports.take()
        command = [
            sys.executable,
            "-m",
            "app.speech_worker",
            "--task",
            config.task,
            "--model-dir",
            str(config.model_dir),
            "--device",
            "cpu" if device == "cpu" else "cuda",
            "--port",
            str(port),
        ]
        return await process.start(
            command,
            port=port,
            device=device,
            log_path=self._log_dir / f"{spec.key}.log",
            env=process.device_env(device),
        )

    async def health(self, handle: process.ProcessHandle) -> bool:
        """Returns whether the worker has loaded its model."""
        return await process.health(handle, "/health")

    async def stop(self, handle: process.ProcessHandle, keep: bool) -> None:
        """Stops the worker and frees its port."""
        del keep  # It keeps nothing between loads.
        await process.stop(handle)
        self._ports.give_back(process.port_of(handle))
