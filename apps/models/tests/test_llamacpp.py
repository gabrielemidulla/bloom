"""Tests of the arguments `llama-server` is started with."""

import asyncio
import pathlib
import types

import pytest

from app import catalog
from app import scheduler
from app.engines import llamacpp
from app.engines import process


def _command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, device: str
) -> list[str]:
    started = {}

    async def start(command: list[str], **kwargs: object) -> object:
        started["command"] = command
        return process.ProcessHandle(
            base_url="http://127.0.0.1:4310/v1",
            process=types.SimpleNamespace(pid=7, returncode=None),
            log_path=tmp_path / "log",
            device=device,
        )

    monkeypatch.setattr(llamacpp.process, "start", start)
    engine = llamacpp.LlamaCpp("llama-server", process.Ports(4310), tmp_path)
    spec = scheduler.LoadSpec(
        key="tiny-q4",
        engine="llamacpp",
        placements=(),
        keep_alive=60,
        config=llamacpp.Config(
            model_path=tmp_path / "m.gguf", context=4096, embedding=False
        ),
    )
    asyncio.run(engine.spawn(spec, device, 2048))
    return started["command"]


@pytest.mark.parametrize(
    ("device", "layers"), [("cuda:0", "999"), ("cpu", "0")]
)
def test_llama_server_has_a_bounded_prompt_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    device: str,
    layers: str,
) -> None:
    command = _command(monkeypatch, tmp_path, device)

    assert command[command.index("--n-gpu-layers") + 1] == layers
    # Its default is 8 GiB of RAM, which Bloom would not account for.
    assert command[command.index("--cache-ram") + 1] == "1024"
    engine = llamacpp.LlamaCpp("llama-server", process.Ports(4310), tmp_path)
    variant = types.SimpleNamespace(memory=catalog.Memory(weights_mb=2000))
    need = engine.need(variant, device.partition(":")[0], 4096)
    # The cache and the process, in RAM next to a model on a GPU.
    assert need.ram_mb == (0 if device == "cpu" else 1024 + 300)
    # It runs in nothing less than its want.
    assert need.min_mb == need.want_mb == 2000


def test_an_engine_sees_only_its_gpu_numbered_as_nvml_numbers_it() -> None:
    gpu = process.device_env("cuda:1")
    cpu = process.device_env("cpu")

    assert gpu["CUDA_VISIBLE_DEVICES"] == "1"
    assert gpu["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
    assert cpu["CUDA_VISIBLE_DEVICES"] == ""


def test_llama_server_wants_what_it_learned_it_holds(
    tmp_path: pathlib.Path,
) -> None:
    engine = llamacpp.LlamaCpp("llama-server", process.Ports(4310), tmp_path)
    variant = types.SimpleNamespace(memory=catalog.Memory(weights_mb=2000))

    need = engine.need(variant, "cuda", 4096, learned_mb=2400)

    assert (need.want_mb, need.min_mb) == (2400, 2400)
    assert engine.learns(types.SimpleNamespace())
