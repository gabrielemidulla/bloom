"""Tests of hardware detection, overrides and cgroup limits."""

import pathlib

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


@pytest.mark.usefixtures("two_gpus")
def test_budgets_keep_headroom() -> None:
    machine = hardware.detect(ram_mb=10000)

    budgets = {d.id: d.budget_mb for d in machine.devices}
    assert budgets == {"cuda:0": 9000, "cuda:1": 18000, "cpu": 9000}
    assert machine.largest_gpu_mb() == 24000
    assert machine.overridden is True


@pytest.mark.usefixtures("two_gpus")
def test_gpu_override_sets_budgets_and_hides_gpus_past_the_list() -> None:
    machine = hardware.detect(gpu_mb=[2000])

    gpus = [(d.id, d.budget_mb) for d in machine.devices if d.kind == "cuda"]
    assert gpus == [("cuda:0", 1800)]


def test_cgroup_v2_limit(tmp_path: pathlib.Path) -> None:
    (tmp_path / "memory.max").write_text("2147483648\n")
    (tmp_path / "memory.current").write_text("1073741824\n")

    assert hardware._cgroup_memory(tmp_path) == (2147483648, 1073741824)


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

    limited = hardware._cgroup_memory(tmp_path)
    (v1 / "memory.limit_in_bytes").write_text(str(1 << 62))

    assert limited == (1 << 30, 100)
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
