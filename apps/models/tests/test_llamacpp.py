"""Tests of the arguments `llama-server` is started with, and its needs."""

import asyncio
import pathlib
import types

import pytest

from app import catalog
from app import config
from app import ledger
from app.engines import llamacpp
from app.engines import process

_QWEN4 = "qwen4-35b-a3b-ud-iq4_xs"
# A 12 GB card alone: 12,288 MiB less the 379 its driver keeps and Bloom's
# 512 reserve.
_ALONE_12_GB = 12_288 - 379 - 512


def _engine(tmp_path: pathlib.Path) -> llamacpp.LlamaCpp:
    return llamacpp.LlamaCpp("llama-server", process.Ports(4310), tmp_path)


def _variant(**fields: object) -> catalog.Variant:
    return catalog.Variant.model_validate(
        {
            "id": "v",
            "engine": "llamacpp",
            "source": {
                "hf_repo": "org/repo",
                "revision": "0" * 40,
                "files": [{"path": "m.gguf", "bytes": 1, "sha256": "0" * 64}],
            },
            "memory": {"weights_mb": 2000},
            "devices": ["cuda", "cpu"],
            "quality": 1,
            **fields,
        }
    )


def _qwen4() -> catalog.Variant:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    found = shipped.variant(_QWEN4)
    assert found is not None
    return found[1]


def _command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    device: str,
    engine_config: llamacpp.Config | None = None,
    need: ledger.Need | None = None,
    grant_mb: int = 2048,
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
    spec = ledger.LoadSpec(
        key="tiny-q4",
        engine="llamacpp",
        placements=(ledger.Placement(device, need or ledger.Need(1, 1)),),
        keep_alive=60,
        config=engine_config
        or llamacpp.Config(
            model_path=tmp_path / "m.gguf", context=4096, embedding=False
        ),
    )
    asyncio.run(_engine(tmp_path).spawn(spec, device, grant_mb))
    return started["command"]


def _flags(command: list[str]) -> dict[str, str | None]:
    """Reads a command line as its flags and their values."""
    flags: dict[str, str | None] = {}
    for index, word in enumerate(command[1:], 1):
        if word.startswith("--"):
            following = command[index + 1 : index + 2]
            value = following[0] if following else None
            flags[word] = None if value and value.startswith("--") else value
    return flags


def _qwen4_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, grant_mb: int
) -> dict[str, str | None]:
    variant = _qwen4()
    need = _engine(tmp_path).need(variant, "cuda", 262_144)
    shards = tmp_path / "UD-IQ4_XS"
    engine_config = llamacpp.Config(
        model_path=shards / "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
        context=262_144,
        embedding=False,
        projector=tmp_path / "mmproj-F16.gguf",
        one_window=True,
        kv_cache=variant.kv_cache,
        experts=variant.memory.experts,
        cpu_tensors=tuple(variant.cpu_tensors),
        mapped=True,
    )
    command = _command(
        monkeypatch, tmp_path, "cuda:0", engine_config, need, grant_mb
    )
    return _flags(command)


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
    assert command[command.index("--cache-ram") + 1] == "2048"
    need = _engine(tmp_path).need(_variant(), device.partition(":")[0], 4096)
    # The cache and the process, in RAM next to a model on a GPU.
    assert need.ram_mb == (0 if device == "cpu" else 2048 + 300)
    # It runs in nothing less than its want.
    assert need.min_mb == need.want_mb == 2000


def test_a_plain_model_gets_no_trait_of_another(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    flags = _flags(_command(monkeypatch, tmp_path, "cuda:0"))

    for flag in (
        "--mmproj",
        "--parallel",
        "--cache-type-k",
        "--flash-attn",
        "--n-cpu-moe",
        "--override-tensor",
        "--load-mode",
    ):
        assert flag not in flags


def test_an_engine_sees_only_its_gpu_numbered_as_nvml_numbers_it() -> None:
    gpu = process.device_env("cuda:1")
    cpu = process.device_env("cpu")

    assert gpu["CUDA_VISIBLE_DEVICES"] == "1"
    assert gpu["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
    assert cpu["CUDA_VISIBLE_DEVICES"] == ""


def test_llama_server_wants_what_it_learned_it_holds(
    tmp_path: pathlib.Path,
) -> None:
    engine = _engine(tmp_path)

    need = engine.need(_variant(), "cuda", 4096, learned_mb=2400)

    assert (need.want_mb, need.min_mb) == (2400, 2400)
    assert engine.learns(types.SimpleNamespace())


def test_a_vision_projector_is_counted_in_ram_next_to_a_gpu(
    tmp_path: pathlib.Path,
) -> None:
    projector = {
        "path": "mmproj.gguf",
        "bytes": 100 * 1024 * 1024,
        "sha256": "1" * 64,
        "component": "mmproj",
    }
    variant = _variant(
        source={
            "hf_repo": "org/repo",
            "revision": "0" * 40,
            "files": [
                {"path": "m.gguf", "bytes": 1, "sha256": "0" * 64},
                projector,
            ],
        }
    )

    gpu = _engine(tmp_path).need(variant, "cuda", 4096)
    cpu = _engine(tmp_path).need(variant, "cpu", 4096)

    assert gpu.ram_mb == 2048 + 300 + 100
    assert gpu.want_mb == cpu.want_mb == 2000


def test_mixture_of_experts_runs_in_its_want_less_its_experts(
    tmp_path: pathlib.Path,
) -> None:
    variant = _variant(
        memory={
            "weights_mb": 5000,
            "experts": {"layers": 4, "layer_mb": 500},
            "ram_mb": 1000,
            "mapped_mb": 3000,
        }
    )

    need = _engine(tmp_path).need(variant, "cuda", 4096)
    learned = _engine(tmp_path).need(variant, "cuda", 4096, learned_mb=6000)

    assert (need.want_mb, need.min_mb, need.ram_mb) == (5000, 3000, 1000)
    # What it maps is never reserved, nor the experts it reads from there.
    assert need.mapped_mb == 3000
    assert ledger.needs(ledger.Placement("cuda:0", need), 3000) == {
        "cuda:0": 3000,
        "cpu": 1000,
    }
    assert (learned.want_mb, learned.min_mb) == (6000, 4000)


def test_experts_it_copies_into_ram_are_reserved_there(
    tmp_path: pathlib.Path,
) -> None:
    variant = _variant(
        memory={"weights_mb": 5000, "experts": {"layers": 4, "layer_mb": 500}}
    )

    need = _engine(tmp_path).need(variant, "cuda", 4096)

    assert ledger.needs(ledger.Placement("cuda:0", need), 3000) == {
        "cuda:0": 3000,
        "cpu": 2348 + 2000,
    }


def test_qwen4_on_a_12_gb_card_runs_at_its_window_with_25_layers_in_ram(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    need = _engine(tmp_path).need(_qwen4(), "cuda", 262_144)

    # Measured: 11,380 MiB at the least, whole-card peaks of 11,659 to
    # 11,779 with the driver's 379; 420 MiB more per layer of experts.
    assert need.min_mb == 11_380
    assert need.want_mb == 11_380 + 25 * 420
    assert need.min_mb <= _ALONE_12_GB < need.want_mb
    # 3.7 GiB measured, its 858 MiB projector included; 20 GiB mapped.
    assert need.ram_mb == 3072 + 858
    assert (need.spill, need.mapped_mb) == (0, 20_480)

    flags = _qwen4_command(monkeypatch, tmp_path, _ALONE_12_GB)

    # The measured command, but for Bloom's own flags (port, alias, no web
    # UI), b13004's defaults it repeated (`--jinja`, `-b 2048`), `-ngl 99`
    # for every layer (999 here), and sampling and `--reasoning on`, which
    # each request sets instead.
    for own in ("--host", "--port", "--alias", "--no-webui"):
        del flags[own]
    assert flags == {
        "--model": str(
            tmp_path / "UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
        ),
        "--mmproj": str(tmp_path / "mmproj-F16.gguf"),
        "--no-mmproj-offload": None,
        "--load-mode": "mmap",
        "--lazy-mode": "on",
        "--cache-ram": "2048",
        "--override-tensor": "per_layer_token_embd=CPU,"
        r"blk\.25\.ffn_(up|down)_exps\.weight=CPU",
        "--n-gpu-layers": "999",
        "--n-cpu-moe": "25",
        "--ctx-size": "262144",
        "--flash-attn": "on",
        "--parallel": "1",
        "--cache-type-k": "q4_0",
        "--cache-type-v": "q4_0",
        "--ubatch-size": "1024",
    }


@pytest.mark.parametrize(
    ("grant_mb", "in_ram"),
    [
        # 16 GB: 4,113 MiB above the least is 9 layers' experts.
        (16_384 - 379 - 512, "16"),
        # 24 GB: all it wants.
        (11_380 + 25 * 420, "0"),
    ],
)
def test_a_larger_grant_moves_experts_to_the_gpu_and_keeps_the_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    grant_mb: int,
    in_ram: str,
) -> None:
    flags = _qwen4_command(monkeypatch, tmp_path, grant_mb)

    assert flags["--n-cpu-moe"] == in_ram
    assert flags["--ctx-size"] == "262144"
