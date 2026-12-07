"""Tests of the arguments `llama-server` is started with, and its needs."""

import asyncio
import os
import pathlib
import types

import pytest

from app import catalog
from app import config
from app import ledger
from app.engines import llamacpp
from app.engines import process

_QWEN4 = "qwen4-35b-a3b-ud-iq4_xs"
_WINDOWS = {262_144: _QWEN4, 131_072: f"{_QWEN4}-131k", 32_768: f"{_QWEN4}-32k"}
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


def _qwen4(window: int) -> catalog.Variant:
    shipped = catalog.load(
        [config.Settings.model_fields["catalog_dir"].default]
    )
    found = shipped.variant(_WINDOWS[window])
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
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    window: int,
    grant_mb: int,
) -> dict[str, str | None]:
    variant = _qwen4(window)
    need = _engine(tmp_path).need(variant, "cuda", window)
    shards = tmp_path / "UD-IQ4_XS"
    engine_config = llamacpp.Config(
        model_path=shards / "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf",
        context=window,
        embedding=False,
        projector=tmp_path / "mmproj-F16.gguf",
        one_window=True,
        kv_cache=variant.kv_cache,
        experts=variant.memory.experts,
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
    assert command[command.index("--cache-ram") + 1] == "1024"
    need = _engine(tmp_path).need(_variant(), device.partition(":")[0], 4096)
    # The cache and the process, in RAM next to a model on a GPU.
    assert need.ram_mb == (0 if device == "cpu" else 1024 + 300)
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

    assert gpu.ram_mb == 1024 + 300 + 100
    assert gpu.want_mb == cpu.want_mb == 2000


def test_mixture_of_experts_runs_in_its_want_less_its_experts(
    tmp_path: pathlib.Path,
) -> None:
    variant = _variant(
        memory={
            "weights_mb": 5000,
            "experts": {"layers": 4, "layer_mb": 500},
            "ram_mb": 1000,
        }
    )

    need = _engine(tmp_path).need(variant, "cuda", 4096)
    learned = _engine(tmp_path).need(variant, "cuda", 4096, learned_mb=6000)

    # Its own RAM, beside the prompt cache.
    assert (need.want_mb, need.min_mb, need.ram_mb) == (5000, 3000, 2024)
    assert (learned.want_mb, learned.min_mb) == (6000, 4000)


@pytest.mark.parametrize(("grant_mb", "ram_mb"), [(3000, 2000), (5000, 0)])
def test_experts_left_in_ram_are_reserved_there(
    tmp_path: pathlib.Path, grant_mb: int, ram_mb: int
) -> None:
    variant = _variant(
        memory={"weights_mb": 5000, "experts": {"layers": 4, "layer_mb": 500}}
    )

    need = _engine(tmp_path).need(variant, "cuda", 4096)

    # Read for every token, even mapped from their file: page cache the
    # kernel takes back would be read from disk at each one.
    assert ledger.needs(ledger.Placement("cuda:0", need), grant_mb) == {
        "cuda:0": grant_mb,
        "cpu": 1324 + ram_mb,
    }


def test_a_short_instance_is_not_restarted_to_grow(
    tmp_path: pathlib.Path,
) -> None:
    variant = _variant(
        memory={"weights_mb": 5000, "experts": {"layers": 4, "layer_mb": 500}}
    )

    # A restart would lose the conversation in its KV cache.
    assert not _engine(tmp_path).need(variant, "cuda", 4096).regrows


@pytest.mark.parametrize(("context", "regrows"), [(4096, True), (None, False)])
def test_a_short_instance_whose_conversation_is_saved_regrows(
    tmp_path: pathlib.Path, context: int | None, regrows: bool
) -> None:
    variant = _variant(
        memory={"weights_mb": 5000, "experts": {"layers": 4, "layer_mb": 500}},
        context=context,
    )

    assert _saving(tmp_path).need(variant, "cuda", 4096).regrows is regrows


def _saving(
    tmp_path: pathlib.Path, binary: str = "llama-server"
) -> llamacpp.LlamaCpp:
    """An engine that saves conversations under `tmp_path / "models"`."""
    return llamacpp.LlamaCpp(
        binary, process.Ports(4310), tmp_path, tmp_path / "models"
    )


class _Server:
    """Stands for `llama-server`: its slot is a file in its save path."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        self.commands: list[list[str]] = []
        self.actions: list[str] = []
        self.refuse: set[str] = set()
        self.slot = b"the conversation"
        self.restored: bytes | None = None
        self.save_path: str | None = None
        self.exited = False
        self._log = tmp_path / "log"
        monkeypatch.setattr(llamacpp.process, "start", self._start)
        monkeypatch.setattr(llamacpp.process, "health", self._health)
        monkeypatch.setattr(llamacpp.process, "stop", self._stop)

    async def _start(self, command: list[str], **kwargs: object) -> object:
        del kwargs  # Unused.
        self.commands.append(command)
        self.save_path = _flags(command).get("--slot-save-path")
        return process.ProcessHandle(
            base_url="http://127.0.0.1:4310/v1",
            process=types.SimpleNamespace(
                pid=7, returncode=1 if self.exited else None
            ),
            log_path=self._log,
            device="cuda:0",
        )

    async def _health(self, handle: object, path: str) -> bool:
        del handle, path  # Unused.
        return True

    async def _stop(self, handle: object) -> None:
        del handle  # Unused.

    async def action(self, handle: object, action: str, filename: str) -> None:
        del handle  # Unused.
        self.actions.append(f"{action} {filename}")
        assert self.save_path is not None
        file = pathlib.Path(self.save_path) / filename
        if action in self.refuse:
            if action == "save":
                file.write_bytes(self.slot[:3])  # Cut short.
            raise RuntimeError(f"Unable to {action} slot")
        if action == "save":
            file.write_bytes(self.slot)
        else:
            self.restored = file.read_bytes()


def _spec(
    tmp_path: pathlib.Path, key: str = "chat-q4", **fields: object
) -> ledger.LoadSpec:
    engine_config: dict[str, object] = {
        "model_path": tmp_path / "m.gguf",
        "context": 32_768,
        "embedding": False,
        "one_window": True,
        **fields,
    }
    return ledger.LoadSpec(
        key=key,
        engine="llamacpp",
        placements=(ledger.Placement("cuda:0", ledger.Need(1, 1)),),
        keep_alive=60,
        config=llamacpp.Config(**engine_config),  # type: ignore[arg-type]
    )


def _run(
    engine: llamacpp.LlamaCpp,
    server: _Server,
    spec: ledger.LoadSpec,
    monkeypatch: pytest.MonkeyPatch,
    keep: bool = True,
) -> None:
    """Loads `spec` and stops it, as the scheduler would."""
    monkeypatch.setattr(engine, "_slot_action", server.action)

    async def run() -> None:
        handle = await engine.spawn(spec, "cuda:0", 2048)
        assert await engine.health(handle)
        await engine.stop(handle, keep)

    asyncio.run(run())


def _saved(tmp_path: pathlib.Path) -> list[str]:
    return sorted(
        str(path.relative_to(tmp_path / "models"))
        for path in (tmp_path / "models").glob("*/kv/*")
    )


def test_a_conversation_is_saved_on_stop_and_restored_on_the_next_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    engine = _saving(tmp_path)
    server = _Server(monkeypatch, tmp_path)

    _run(engine, server, _spec(tmp_path), monkeypatch)
    [saved] = _saved(tmp_path)
    server.slot = b"later"
    _run(engine, server, _spec(tmp_path), monkeypatch)

    assert _flags(server.commands[0])["--slot-save-path"] == str(
        tmp_path / "models" / "chat-q4" / "kv"
    )
    name = pathlib.Path(saved).stem
    # Saved beside, then renamed: a stop cut short leaves no half a file.
    assert server.actions == [
        f"save {name}.partial",
        f"restore {name}.bin",
        f"save {name}.partial",
    ]
    assert server.restored == b"the conversation"
    assert _saved(tmp_path) == [saved]


def test_an_unload_by_hand_saves_nothing_and_forgets_the_last_save(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    engine = _saving(tmp_path)
    server = _Server(monkeypatch, tmp_path)

    _run(engine, server, _spec(tmp_path), monkeypatch)
    _run(engine, server, _spec(tmp_path), monkeypatch, keep=False)
    _run(engine, server, _spec(tmp_path), monkeypatch)

    assert [action.split()[0] for action in server.actions] == [
        "save",
        "restore",
        "save",
    ]


@pytest.mark.parametrize("fields", [{"embedding": True}, {"one_window": False}])
def test_only_one_conversation_at_a_time_is_saved(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    fields: dict[str, object],
) -> None:
    server = _Server(monkeypatch, tmp_path)

    _run(_saving(tmp_path), server, _spec(tmp_path, **fields), monkeypatch)

    assert "--slot-save-path" not in server.commands[0]
    assert server.actions == []


@pytest.mark.parametrize("fields", [{"context": 16_384}, {"kv_cache": "q8_0"}])
def test_a_conversation_is_not_restored_into_another_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    fields: dict[str, object],
) -> None:
    engine = _saving(tmp_path)
    server = _Server(monkeypatch, tmp_path)

    _run(engine, server, _spec(tmp_path), monkeypatch)
    _run(engine, server, _spec(tmp_path, **fields), monkeypatch)

    assert [action.split()[0] for action in server.actions] == ["save", "save"]
    # The old window's file goes: it would never be restored again.
    assert len(_saved(tmp_path)) == 1


def test_a_conversation_is_not_restored_by_another_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    binary = tmp_path / "llama-server"
    binary.write_bytes(b"build 1")
    binary.chmod(0o700)
    engine = _saving(tmp_path, str(binary))
    server = _Server(monkeypatch, tmp_path)

    _run(engine, server, _spec(tmp_path), monkeypatch)
    binary.write_bytes(b"build 22")
    _run(engine, server, _spec(tmp_path), monkeypatch)

    assert [action.split()[0] for action in server.actions] == ["save", "save"]


def test_a_conversation_is_kept_for_its_owner_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    server = _Server(monkeypatch, tmp_path)

    _run(_saving(tmp_path), server, _spec(tmp_path), monkeypatch)

    [saved] = (tmp_path / "models").glob("*/kv/*")
    assert saved.stat().st_mode & 0o777 == 0o600
    assert saved.parent.stat().st_mode & 0o777 == 0o700


def test_an_engine_that_exited_saves_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    server = _Server(monkeypatch, tmp_path)
    server.exited = True

    _run(_saving(tmp_path), server, _spec(tmp_path), monkeypatch)

    assert server.actions == []


def test_half_a_save_is_never_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    server = _Server(monkeypatch, tmp_path)
    server.refuse = {"save"}
    _run(_saving(tmp_path), server, _spec(tmp_path), monkeypatch)
    assert _saved(tmp_path) == []
    # One a crash left is gone at the next start.
    left = tmp_path / "models" / "chat-q4" / "kv" / "0123.partial"
    left.write_bytes(b"half")

    _saving(tmp_path)

    assert _saved(tmp_path) == []


def test_a_conversation_that_does_not_restore_is_deleted_and_it_loads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    engine = _saving(tmp_path)
    server = _Server(monkeypatch, tmp_path)
    _run(engine, server, _spec(tmp_path), monkeypatch)
    server.refuse = {"restore", "save"}

    _run(engine, server, _spec(tmp_path), monkeypatch)

    assert [action.split()[0] for action in server.actions] == [
        "save",
        "restore",
        "save",
    ]
    assert server.restored is None
    assert _saved(tmp_path) == []


def test_saved_conversations_keep_within_their_disk_least_used_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(llamacpp, "_CACHE_MB", 3)
    engine = _saving(tmp_path)
    server = _Server(monkeypatch, tmp_path)
    server.slot = b"x" * (900 * 1024)
    # Three fit; "a" is loaded again before a fourth comes.
    for key in ("a", "b", "c", "a", "d"):
        _run(engine, server, _spec(tmp_path, key=key), monkeypatch)
        # A second older each, as file times tell which was used last.
        for path in (tmp_path / "models").glob("*/kv/*.bin"):
            stat = path.stat()
            os.utime(path, (stat.st_atime - 1, stat.st_mtime - 1))

    assert [path.split("/")[0] for path in _saved(tmp_path)] == ["a", "c", "d"]


def test_half_saves_count_against_the_disk_conversations_take(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(llamacpp, "_CACHE_MB", 2)
    engine = _saving(tmp_path)
    server = _Server(monkeypatch, tmp_path)
    server.slot = b"x" * (900 * 1024)
    _run(engine, server, _spec(tmp_path, key="a"), monkeypatch)
    # Another instance's save, under way.
    busy = tmp_path / "models" / "b" / "kv" / "0123.partial"
    busy.parent.mkdir(parents=True)
    busy.write_bytes(b"x" * (900 * 1024))
    path = next((tmp_path / "models").glob("a/kv/*"))
    os.utime(path, (0, 0))

    _run(engine, server, _spec(tmp_path, key="c"), monkeypatch)

    assert [path.split("/")[0] for path in _saved(tmp_path)] == ["b", "c"]


def test_no_conversation_is_saved_on_a_nearly_full_disk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    free = (llamacpp._CACHE_MB + llamacpp._DISK_FLOOR_MB - 1) * 1024 * 1024
    monkeypatch.setattr(
        llamacpp.shutil,
        "disk_usage",
        lambda path: types.SimpleNamespace(free=free),
    )
    server = _Server(monkeypatch, tmp_path)

    _run(_saving(tmp_path), server, _spec(tmp_path), monkeypatch)

    assert server.actions == []
    assert _saved(tmp_path) == []


def test_embeddings_keep_no_prompt_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    engine_config = llamacpp.Config(
        model_path=tmp_path / "m.gguf", context=512, embedding=True
    )

    flags = _flags(_command(monkeypatch, tmp_path, "cuda:0", engine_config))

    assert flags["--cache-ram"] == "0"


@pytest.mark.parametrize(
    ("window", "least_mb", "want_mb", "ram_mb"),
    [
        (262_144, 11_654, 22_574, 5120),
        (131_072, 10_027, 20_947, 4352),
        (32_768, 8_807, 19_727, 2816),
    ],
)
def test_qwen4_runs_in_its_peak_with_every_expert_in_ram(
    tmp_path: pathlib.Path,
    window: int,
    least_mb: int,
    want_mb: int,
    ram_mb: int,
) -> None:
    need = _engine(tmp_path).need(_qwen4(window), "cuda", window)

    # Measured at 131k with all 26 layers of experts in RAM: a working
    # peak of 10,008 MiB; 416 MiB more per layer on the GPU (counted 420).
    assert (need.min_mb, need.want_mb) == (least_mb, want_mb)
    assert need.want_mb - need.min_mb == 26 * 420
    # Its own RAM, the 1 GiB prompt cache and the 858 MiB projector; the
    # experts the grant leaves out come on top.
    assert need.ram_mb == ram_mb + 1024 + 858
    assert not need.regrows


def test_qwen4_131k_on_a_12_gb_card_runs_as_measured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    flags = _qwen4_command(monkeypatch, tmp_path, 131_072, _ALONE_12_GB)

    # The command measured at a working peak of 11,256 MiB, but for
    # Bloom's own flags (port, alias, no web UI). b13004's defaults keep
    # the n-gram table in RAM, map the weights, and set `--jinja` and
    # `-b 2048`; each request sets its sampling and reasoning.
    for own in ("--host", "--port", "--alias", "--no-webui"):
        del flags[own]
    assert flags == {
        "--model": str(
            tmp_path / "UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
        ),
        "--mmproj": str(tmp_path / "mmproj-F16.gguf"),
        "--no-mmproj-offload": None,
        "--cache-ram": "1024",
        "--n-gpu-layers": "999",
        "--n-cpu-moe": "23",
        "--ctx-size": "131072",
        "--flash-attn": "on",
        "--parallel": "1",
        "--cache-type-k": "q4_0",
        "--cache-type-v": "q4_0",
        "--ubatch-size": "1024",
    }


@pytest.mark.parametrize(
    ("window", "grant_mb", "in_ram"),
    [
        # Measured at a working peak of 11,192 MiB.
        (32_768, _ALONE_12_GB, "20"),
        # A 16 GB card: 3,839 MiB above the least is 9 layers.
        (262_144, 16_384 - 379 - 512, "17"),
        # A 24 GB card: all it wants.
        (262_144, 22_574, "0"),
    ],
)
def test_a_larger_grant_moves_experts_to_the_gpu_and_keeps_the_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    window: int,
    grant_mb: int,
    in_ram: str,
) -> None:
    flags = _qwen4_command(monkeypatch, tmp_path, window, grant_mb)

    assert flags["--n-cpu-moe"] == in_ram
    assert flags["--ctx-size"] == str(window)
