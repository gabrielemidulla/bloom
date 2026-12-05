"""The `speech` engine: Bloom's worker for faster-whisper and Kokoro.

Each loaded speech model is a `python -m app.speech_worker` process serving
the OpenAI audio endpoints, so it is placed, measured and stopped like any
other engine. Its libraries come with the `speech` extra.
"""

import dataclasses
import pathlib
import sys

from app import catalog
from app import scheduler
from app.engines import process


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

    Attributes:
        host_ram_mb: System RAM an instance on a GPU also holds: Python,
            CTranslate2 or ONNX Runtime and their CUDA libraries. Not
            measured yet; on the safe side.
    """

    host_ram_mb = 1024

    def __init__(self, ports: process.Ports, log_dir: pathlib.Path) -> None:
        self._ports = ports
        self._log_dir = log_dir

    def estimate(
        self, variant: catalog.Variant, kind: str, context: int
    ) -> int:
        """Returns the catalog's estimate; speech models have no context."""
        del kind, context  # Unused.
        return variant.memory.estimate_mb(0)

    async def spawn(
        self, spec: scheduler.LoadSpec, placement: scheduler.Placement
    ) -> process.ProcessHandle:
        """Starts a worker for `spec` on `placement.device`."""
        config: Config = spec.config
        port = self._ports.take()
        device = "cpu" if placement.device == "cpu" else "cuda"
        command = [
            sys.executable,
            "-m",
            "app.speech_worker",
            "--task",
            config.task,
            "--model-dir",
            str(config.model_dir),
            "--device",
            device,
            "--port",
            str(port),
        ]
        return await process.start(
            command,
            port=port,
            device=placement.device,
            log_path=self._log_dir / f"{spec.key}.log",
            env=process.device_env(placement.device),
        )

    async def health(self, handle: process.ProcessHandle) -> bool:
        """Returns whether the worker has loaded its model."""
        return await process.health(handle, "/health")

    async def stop(self, handle: process.ProcessHandle) -> None:
        """Stops the worker and frees its port."""
        await process.stop(handle)
        self._ports.give_back(process.port_of(handle))
