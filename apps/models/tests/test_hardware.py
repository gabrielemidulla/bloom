"""Tests of hardware detection, overrides and cgroup limits."""

import pathlib
import types

import psutil
import pynvml
import pytest

from app import hardware


@pytest.fixture
def no_nvml(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise pynvml.NVMLError(pynvml.NVML_ERROR_LIBRARY_NOT_FOUND)

    monkeypatch.setattr(pynvml, "nvmlInit", fail)


@pytest.fixture
def two_gpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        hardware,
        "_nvidia_gpus",
        lambda: [
            hardware.Gpu(index=0, name="A", total_mb=12000, free_mb=10000),
            hardware.Gpu(index=1, name="B", total_mb=24000, free_mb=20000),
        ],
    )


@pytest.mark.usefixtures("no_nvml")
def test_without_nvml_only_the_cpu_is_a_device() -> None:
    machine = hardware.detect()

    assert machine.gpus == []
    assert [d.id for d in machine.devices] == ["cpu"]
    assert machine.largest_gpu_mb() == 0
    assert 0 < machine.devices[0].budget_mb <= machine.ram_available_mb


@pytest.fixture
def ram(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hardware, "_ram_mb", lambda: (32000, 20000, 300))


@pytest.mark.usefixtures("two_gpus", "ram")
def test_budgets_keep_a_fixed_reserve() -> None:
    machine = hardware.detect()

    # A GPU's budget is sized for the empty card, whatever other programs
    # held on it at start; RAM's by what was available.
    budgets = {d.id: d.budget_mb for d in machine.devices}
    assert budgets == {"cuda:0": 11488, "cuda:1": 23488, "cpu": 18976}
    assert machine.largest_gpu_mb() == 24000
    assert machine.overridden is False


@pytest.mark.usefixtures("two_gpus", "ram")
def test_overrides_cap_budgets_and_hide_gpus_past_the_list() -> None:
    small = hardware.detect(ram_mb=10000, gpu_mb=[2000])
    large = hardware.detect(ram_mb=99000, gpu_mb=[99000])

    assert [(d.id, d.budget_mb) for d in small.devices] == [
        ("cuda:0", 2000),
        ("cpu", 10000),
    ]
    assert [(d.id, d.budget_mb) for d in large.devices] == [
        ("cuda:0", 11488),
        ("cpu", 18976),
    ]
    assert small.overridden is True


@pytest.mark.usefixtures("ram")
def test_a_gpu_budget_leaves_out_what_its_driver_keeps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mib = 1024 * 1024
    monkeypatch.setattr(pynvml, "nvmlInit", lambda: None)
    monkeypatch.setattr(pynvml, "nvmlShutdown", lambda: None)
    monkeypatch.setattr(pynvml, "nvmlDeviceGetCount", lambda: 1)
    monkeypatch.setattr(pynvml, "nvmlDeviceGetHandleByIndex", lambda i: i)
    monkeypatch.setattr(pynvml, "nvmlDeviceGetName", lambda h: "RTX 3060")
    monkeypatch.setattr(
        pynvml,
        "nvmlDeviceGetMemoryInfo",
        lambda h, version: types.SimpleNamespace(
            total=12288 * mib, reserved=379 * mib, free=11908 * mib
        ),
    )

    machine = hardware.detect()

    # 12,288 less the driver's 379 and Bloom's 512: what the scheduler can
    # ever see free on the empty card.
    assert machine.devices[0].budget_mb == 11_397
    assert machine.gpus[0].reserved_mb == 379


@pytest.mark.usefixtures("ram")
def test_a_driver_without_the_v2_memory_call_keeps_its_gpus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mib = 1024 * 1024
    monkeypatch.setattr(pynvml, "nvmlInit", lambda: None)
    monkeypatch.setattr(pynvml, "nvmlShutdown", lambda: None)
    monkeypatch.setattr(pynvml, "nvmlDeviceGetCount", lambda: 1)
    monkeypatch.setattr(pynvml, "nvmlDeviceGetHandleByIndex", lambda i: i)
    monkeypatch.setattr(pynvml, "nvmlDeviceGetName", lambda h: "RTX 3060")

    def memory_info(handle: int, version: int | None = None) -> object:
        del handle  # Unused.
        if version is not None:
            raise pynvml.NVMLError(pynvml.NVML_ERROR_FUNCTION_NOT_FOUND)
        return types.SimpleNamespace(total=12288 * mib, free=11908 * mib)

    monkeypatch.setattr(pynvml, "nvmlDeviceGetMemoryInfo", memory_info)

    machine = hardware.detect()

    assert [gpu.name for gpu in machine.gpus] == ["RTX 3060"]
    assert machine.gpus[0].reserved_mb == 0
    assert machine.devices[0].budget_mb == 12288 - 512


def _nvml(
    monkeypatch: pytest.MonkeyPatch, processes: list[tuple[int, int]]
) -> None:
    mib = 1024 * 1024
    monkeypatch.setattr(pynvml, "nvmlInit", lambda: None)
    monkeypatch.setattr(pynvml, "nvmlShutdown", lambda: None)
    monkeypatch.setattr(pynvml, "nvmlDeviceGetHandleByIndex", lambda i: i)
    monkeypatch.setattr(
        pynvml,
        "nvmlDeviceGetMemoryInfo",
        lambda h: types.SimpleNamespace(total=12288 * mib, used=5000 * mib),
    )
    monkeypatch.setattr(
        pynvml,
        "nvmlDeviceGetComputeRunningProcesses",
        lambda h: [
            types.SimpleNamespace(pid=pid, usedGpuMemory=mb * mib)
            for pid, mb in processes
        ],
    )


def test_gpu_usage_attributes_memory_to_our_processes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _nvml(monkeypatch, [(10, 3000), (11, 1000), (99, 1000)])

    usage = hardware.usage("cuda:0", [10, 11, 12])

    # 12 has not created its CUDA context yet: it holds nothing there.
    assert usage == hardware.Usage(
        total_mb=12288, used_mb=5000, held_mb={10: 3000, 11: 1000}
    )


def test_gpu_usage_cannot_tell_ours_when_nvml_lists_none_of_our_pids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _nvml(monkeypatch, [(4321, 3000)])

    usage = hardware.usage("cuda:0", [10])

    assert usage.held_mb is None
    assert hardware.usage("cuda:0", []).held_mb == {}


@pytest.mark.usefixtures("no_nvml")
def test_unreadable_gpu_has_no_usage() -> None:
    assert hardware.usage("cuda:0") is None


class _Process:
    """A process with one child, 11, whose RSS is 3,000 MiB each."""

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def memory_info(self) -> types.SimpleNamespace:
        return types.SimpleNamespace(rss=3000 * 1024 * 1024)

    def children(self, recursive: bool) -> list:
        del recursive  # Unused.
        return [_Process(self.pid + 1)] if self.pid == 10 else []


@pytest.mark.usefixtures("ram")
def test_ram_usage_counts_what_our_engines_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hardware, "_own_ram_mb", lambda pid: (pid * 100, pid))

    usage = hardware.usage("cpu", [10])

    assert usage == hardware.Usage(
        total_mb=32000,
        used_mb=12000,
        held_mb={10: 1000},
        shared_mb={10: 10},
        shmem_mb=300,
    )


def test_an_engine_holds_its_shared_memory_but_not_its_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(psutil, "Process", _Process)
    # sd-server with FLUX.2 klein 4B q8 at its least, as measured: its
    # weights in shared anonymous memory, which is not available RAM.
    for pid, anon, files, shmem in [(10, 850, 200, 6010), (11, 100, 50, 0)]:
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "status").write_text(
            f"Name:\tsd-server\nVmRSS:\t{(anon + files + shmem) * 1024} kB\n"
            f"RssAnon:\t{anon * 1024} kB\nRssFile:\t{files * 1024} kB\n"
            f"RssShmem:\t{shmem * 1024} kB\n"
        )

    assert hardware._own_ram_mb(10, tmp_path) == (850 + 6010 + 100, 6010)


def test_a_child_that_exits_mid_read_leaves_the_others_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    class Gone(_Process):
        def memory_info(self) -> types.SimpleNamespace:
            raise psutil.NoSuchProcess(self.pid)

    class Parent(_Process):
        def children(self, recursive: bool) -> list:
            del recursive  # Unused.
            return [Gone(11), _Process(12)]

    monkeypatch.setattr(psutil, "Process", Parent)
    for pid in (10, 12):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "status").write_text("RssAnon:\t102400 kB\n")

    assert hardware._own_ram_mb(10, tmp_path) == (200, 0)


def test_without_procfs_an_engine_holds_its_rss(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    monkeypatch.setattr(psutil, "Process", _Process)

    assert hardware._own_ram_mb(10, tmp_path) == (6000, 0)


def test_cgroup_v2_limit(tmp_path: pathlib.Path) -> None:
    (tmp_path / "memory.max").write_text("2147483648\n")
    (tmp_path / "memory.current").write_text("1073741824\n")

    assert hardware._cgroup_memory(tmp_path) == (2147483648, 1073741824)


def test_cgroup_usage_leaves_out_inactive_page_cache(
    tmp_path: pathlib.Path,
) -> None:
    (tmp_path / "memory.max").write_text("2147483648\n")
    (tmp_path / "memory.current").write_text("1073741824\n")
    (tmp_path / "memory.stat").write_text(
        "anon 100\nfile 900000000\ninactive_file 800000000\n"
    )

    assert hardware._cgroup_memory(tmp_path) == (2147483648, 273741824)


def test_cgroup_v2_unlimited(tmp_path: pathlib.Path) -> None:
    (tmp_path / "memory.max").write_text("max\n")

    assert hardware._cgroup_memory(tmp_path) == (None, None)


def test_cgroup_v1_limit_and_its_unlimited_value(
    tmp_path: pathlib.Path,
) -> None:
    v1 = tmp_path / "memory"
    v1.mkdir()
    (v1 / "memory.limit_in_bytes").write_text(str(1 << 30))
    (v1 / "memory.usage_in_bytes").write_text("100")
    (v1 / "memory.stat").write_text("cache 90\ntotal_inactive_file 40\n")

    limited = hardware._cgroup_memory(tmp_path)
    (v1 / "memory.limit_in_bytes").write_text(str(1 << 62))

    assert limited == (1 << 30, 60)
    assert hardware._cgroup_memory(tmp_path) == (None, None)


def test_no_cgroup(tmp_path: pathlib.Path) -> None:
    assert hardware._cgroup_memory(tmp_path) == (None, None)


def test_cpu_name_from_proc_cpuinfo(tmp_path: pathlib.Path) -> None:
    cpuinfo = tmp_path / "cpuinfo"
    cpuinfo.write_text(
        "processor\t: 0\nmodel name\t: AMD Ryzen 7 5800X 8-Core Processor\n"
    )

    name = hardware._cpu_name("linux", cpuinfo)

    assert name == "AMD Ryzen 7 5800X 8-Core Processor"


def test_cpu_name_is_none_when_unknown(tmp_path: pathlib.Path) -> None:
    (tmp_path / "cpuinfo").write_text("processor\t: 0\nCPU part\t: 0xd0c\n")

    assert hardware._cpu_name("linux", tmp_path / "cpuinfo") is None
    assert hardware._cpu_name("linux", tmp_path / "missing") is None


def test_a_device_is_called_as_people_tell_it_apart() -> None:
    gpus = [
        hardware.Gpu(
            index=0, name="NVIDIA GeForce RTX 3060", total_mb=1, free_mb=1
        ),
        hardware.Gpu(index=1, name="NVIDIA RTX A4000", total_mb=1, free_mb=1),
    ]

    assert hardware.called("cpu", gpus) == "RAM"
    assert hardware.called("cuda:0", gpus[:1]) == "the GPU"
    assert hardware.called("metal") == "the GPU"
    assert [hardware.called(d, gpus) for d in ("cuda:0", "cuda:1")] == [
        "GPU 1 (RTX 3060)",
        "GPU 2 (RTX A4000)",
    ]
