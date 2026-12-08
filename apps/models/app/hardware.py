"""Detects what this machine can run: GPUs, RAM, CPUs.

Every probe degrades instead of failing: no NVIDIA driver means no GPUs, an
unreadable cgroup means the host's RAM.
"""

from collections.abc import Callable, Collection, Sequence
import contextlib
import dataclasses
import logging
import os
import pathlib
import platform
import subprocess

import psutil
import pydantic
import pynvml

_LOG = logging.getLogger(__name__)
_MIB = 1024 * 1024
# Kept free on each GPU for its driver, spikes and other programs: absolute,
# since a CUDA context costs the same on a small card as on a large one.
GPU_RESERVE_MB = 512
# Kept free in RAM for the operating system and this service.
RAM_RESERVE_MB = 1024


@dataclasses.dataclass(frozen=True)
class Usage:
    """What a device holds now, in MiB.

    Attributes:
        total_mb: Size of the device.
        used_mb: In use by every program.
        held_mb: What each of the processes asked about holds, by PID; one
            the driver does not list holds nothing yet. None when the
            driver lists none of them, as where it cannot attribute memory
            to processes.
        shared_mb: Of `held_mb`, what is shared memory, by PID, where it
            can be told apart.
        shmem_mb: RAM: the shared memory every program holds in RAM.
    """

    total_mb: int
    used_mb: int
    held_mb: dict[int, int] | None
    shared_mb: dict[int, int] = dataclasses.field(default_factory=dict)
    shmem_mb: int = 0


class Gpu(pydantic.BaseModel):
    """An NVIDIA GPU.

    Attributes:
        index: NVML index, also the CUDA device index.
        name: Product name.
        total_mb: Total memory.
        free_mb: Memory free when it was read.
        reserved_mb: Memory its driver keeps for itself, which no program
            can have but every reading of what is used counts.
    """

    index: int
    name: str
    total_mb: int
    free_mb: int
    reserved_mb: int = 0


class Device(pydantic.BaseModel):
    """A device the scheduler places instances on.

    Attributes:
        id: `cuda:<index>`, `metal` or `cpu`.
        kind: `cuda`, `metal` or `cpu`.
        total_mb: Total memory of the device.
        budget_mb: What Bloom may use there, at most the admin's cap: a
            GPU's size minus the fixed reserve, since what other programs
            hold on a GPU comes and goes; RAM available at start minus the
            reserve. Resolution sizes models by it; the scheduler re-reads
            the device before every load instead.
    """

    id: str
    kind: str
    total_mb: int
    budget_mb: int


class Hardware(pydantic.BaseModel):
    """What this machine offers.

    Attributes:
        platform: OS and architecture, e.g. `linux-x86_64`.
        cpu_name: CPU model name, if the OS says.
        cpu_count: Logical CPUs available to this process.
        ram_total_mb: RAM, honouring a cgroup limit.
        ram_available_mb: RAM available when it was read.
        gpus: NVIDIA GPUs.
        metal: Whether Apple Metal is available.
        overridden: Whether an admin override replaced detected values.
        devices: Devices with Bloom's memory budget on each.
    """

    platform: str
    cpu_name: str | None
    cpu_count: int
    ram_total_mb: int
    ram_available_mb: int
    gpus: list[Gpu]
    metal: bool
    overridden: bool
    devices: list[Device]

    def largest_gpu_mb(self) -> int:
        """Returns the total memory of the largest GPU, 0 without one."""
        return max(
            (device.total_mb for device in self._gpu_devices()), default=0
        )

    def now(
        self, read: Callable[[str, Collection[int]], Usage | None]
    ) -> "Hardware":
        """Reads what is free on this machine now.

        Budgets stay as detected: they are sized for the empty machine. A
        device that cannot be read keeps its reading from the start.

        Args:
            read: Reads what a device holds now, as `usage` does.

        Returns:
            This machine, with each GPU's free memory and the available
            RAM as of now.
        """
        gpus = []
        for gpu in self.gpus:
            held = read(f"cuda:{gpu.index}", ())
            free = gpu.free_mb if held is None else gpu.total_mb - held.used_mb
            gpus.append(gpu.model_copy(update={"free_mb": max(0, free)}))
        ram = read("cpu", ())
        available = (
            self.ram_available_mb
            if ram is None
            else max(0, self.ram_total_mb - ram.used_mb)
        )
        return self.model_copy(
            update={"gpus": gpus, "ram_available_mb": available}
        )

    def _gpu_devices(self) -> list[Device]:
        return [device for device in self.devices if device.kind != "cpu"]


def detect(
    ram_mb: int | None = None, gpu_mb: list[int] | None = None
) -> Hardware:
    """Probes the machine.

    Args:
        ram_mb: Admin cap on the RAM Bloom may use.
        gpu_mb: Admin cap on the memory Bloom may use per GPU; GPUs past the
            end of the list are hidden.

    Returns:
        The detected hardware with per-device budgets.
    """
    system = platform.system().lower()
    machine = platform.machine().lower()
    ram_total, ram_available, _ = _ram_mb()
    gpus = _nvidia_gpus()
    metal = _has_metal()
    devices: list[Device] = []
    for position, gpu in enumerate(gpus):
        # Sized for the empty card: a program that happens to hold memory
        # at start must not fix a smaller model, or the CPU, for good. What
        # the driver keeps is never there, and the scheduler sees it used.
        budget = gpu.total_mb - gpu.reserved_mb - GPU_RESERVE_MB
        if gpu_mb is not None:
            if position >= len(gpu_mb):
                continue
            budget = min(budget, gpu_mb[position])
        devices.append(
            Device(
                id=f"cuda:{gpu.index}",
                kind="cuda",
                total_mb=gpu.total_mb,
                budget_mb=max(0, budget),
            )
        )
    ram_free = ram_available - RAM_RESERVE_MB
    if ram_mb is not None:
        ram_free = min(ram_free, ram_mb)
    if metal:
        # Unified memory: Metal and the CPU share RAM. macOS lets the GPU
        # wire about three quarters of it, so that is Metal's share.
        metal_mb = ram_free * 3 // 4
        devices.append(
            Device(
                id="metal",
                kind="metal",
                total_mb=ram_total,
                budget_mb=max(0, metal_mb - GPU_RESERVE_MB),
            )
        )
        ram_free -= metal_mb
    devices.append(
        Device(
            id="cpu",
            kind="cpu",
            total_mb=ram_total,
            budget_mb=max(0, ram_free),
        )
    )
    return Hardware(
        platform=f"{system}-{machine}",
        cpu_name=_cpu_name(system),
        cpu_count=len(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity")
        else os.cpu_count() or 1,
        ram_total_mb=ram_total,
        ram_available_mb=ram_available,
        gpus=gpus,
        metal=metal,
        overridden=ram_mb is not None or gpu_mb is not None,
        devices=devices,
    )


def _cpu_name(
    system: str, cpuinfo: pathlib.Path = pathlib.Path("/proc/cpuinfo")
) -> str | None:
    """Returns the CPU's model name, or None if the OS does not say."""
    try:
        if system == "linux":
            for line in cpuinfo.read_text().splitlines():
                key, _, value = line.partition(":")
                if key.strip() == "model name" and value.strip():
                    return value.strip()
            return None
        if system == "darwin":
            return (
                subprocess.run(
                    ["sysctl", "-n", "machdep.cpu.brand_string"],
                    capture_output=True,
                    check=True,
                    text=True,
                    timeout=2,
                ).stdout.strip()
                or None
            )
        return platform.processor() or None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _ram_mb() -> tuple[int, int, int]:
    """Returns (total, available, shared) RAM in MiB, within a cgroup limit."""
    memory = psutil.virtual_memory()
    total, available = memory.total, memory.available
    limit, usage = _cgroup_memory()
    if limit is not None and limit < total:
        total = limit
        if usage is not None:
            available = min(available, max(0, limit - usage))
    # `shared` is /proc/meminfo's Shmem; macOS has none.
    shared = getattr(memory, "shared", 0)
    return total // _MIB, available // _MIB, shared // _MIB


def _cgroup_memory(
    root: pathlib.Path = pathlib.Path("/sys/fs/cgroup"),
) -> tuple[int | None, int | None]:
    """Returns the cgroup memory limit and usage in bytes, if limited.

    The usage leaves out inactive page cache, such as model files read
    once: the kernel reclaims it before it lets the cgroup run out.
    """
    candidates = [
        # cgroup v2, then v1.
        (root, "memory.max", "memory.current", "inactive_file"),
        (
            root / "memory",
            "memory.limit_in_bytes",
            "memory.usage_in_bytes",
            "total_inactive_file",
        ),
    ]
    for directory, limit_name, usage_name, inactive in candidates:
        try:
            raw = (directory / limit_name).read_text().strip()
        except OSError:
            continue
        if raw == "max" or not raw.isdigit():
            return None, None
        try:
            usage = int((directory / usage_name).read_text().strip())
        except (OSError, ValueError):
            usage = None
        else:
            usage = max(0, usage - _stat(directory / "memory.stat", inactive))
        # cgroup v1 reports "unlimited" as a huge number.
        limit = int(raw)
        return (limit, usage) if limit < 1 << 60 else (None, None)
    return None, None


def _stat(path: pathlib.Path, key: str) -> int:
    """Returns one counter of a cgroup's `memory.stat`, 0 if absent."""
    try:
        for line in path.read_text().splitlines():
            name, _, value = line.partition(" ")
            if name == key and value.strip().isdigit():
                return int(value)
    except OSError:
        pass
    return 0


def _nvidia_gpus() -> list[Gpu]:
    """Lists NVIDIA GPUs through NVML; an empty list if NVML is unusable."""
    try:
        pynvml.nvmlInit()
    except pynvml.NVMLError as error:
        _LOG.info("No NVIDIA GPUs: %s", error)
        return []
    try:
        gpus = []
        for index in range(pynvml.nvmlDeviceGetCount()):
            handle = pynvml.nvmlDeviceGetHandleByIndex(index)
            try:
                memory = pynvml.nvmlDeviceGetMemoryInfo(
                    handle, version=pynvml.nvmlMemory_v2
                )
                reserved = memory.reserved
            except pynvml.NVMLError as error:
                # Older drivers lack v2: the card still works, its budget is
                # only less exact.
                _LOG.info("NVML has no reserved memory: %s", error)
                memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
                reserved = 0
            name = pynvml.nvmlDeviceGetName(handle)
            gpus.append(
                Gpu(
                    index=index,
                    name=name.decode() if isinstance(name, bytes) else name,
                    total_mb=memory.total // _MIB,
                    free_mb=memory.free // _MIB,
                    reserved_mb=reserved // _MIB,
                )
            )
        return gpus
    except pynvml.NVMLError as error:
        _LOG.warning("NVML failed, ignoring GPUs: %s", error)
        return []
    finally:
        _shutdown()


def kind(device: str) -> str:
    """Returns a device id's kind: `cuda`, `metal` or `cpu`."""
    return device.partition(":")[0]


def called(device: str, gpus: Sequence[Gpu] = ()) -> str:
    """Returns what people call a device in a sentence.

    Args:
        device: `cuda:<index>`, `metal` or `cpu`.
        gpus: This machine's GPUs, to tell one of several apart.

    Returns:
        "RAM", "the GPU", or "GPU 2 (RTX 3060)" when there are several.
    """
    if kind(device) == "cpu":
        return "RAM"
    index = int(device.partition(":")[2] or 0)
    gpu = next((g for g in gpus if g.index == index), None)
    if gpu is None or len(gpus) == 1:
        return "the GPU"
    model = gpu.name.removeprefix("NVIDIA ").removeprefix("GeForce ")
    return f"GPU {index + 1} ({model})"


def usage(device: str, pids: Collection[int] = ()) -> Usage | None:
    """Reads what a device holds now; cheap enough to call before each load.

    Args:
        device: `cuda:<index>`, `metal` or `cpu`.
        pids: Processes whose share to report: Bloom's engines there.

    Returns:
        The usage, or None if the device cannot be read.
    """
    if kind(device) == "cuda":
        return _gpu_usage(int(device.partition(":")[2]), pids)
    total, available, shmem = _ram_mb()
    metal_share = total * 3 // 4 if _has_metal() else 0
    if kind(device) == "metal":
        # Unified memory, and no Mac to test a live reading on: Metal keeps
        # its fixed share of RAM.
        return Usage(total_mb=metal_share, used_mb=0, held_mb={})
    own = {pid: _own_ram_mb(pid) for pid in pids}
    return Usage(
        total_mb=total - metal_share,
        used_mb=total - available,
        held_mb={pid: held for pid, (held, _) in own.items()},
        shared_mb={pid: shared for pid, (_, shared) in own.items()},
        shmem_mb=shmem,
    )


def _has_metal() -> bool:
    return (
        platform.system().lower() == "darwin"
        and platform.machine().lower() == "arm64"
    )


def _own_ram_mb(
    pid: int, proc: pathlib.Path = pathlib.Path("/proc")
) -> tuple[int, int]:
    """Returns the RAM a process and its children hold themselves.

    What the kernel does not count as available: anonymous and shared
    memory, RSS less file-backed pages. A model file mapped from the page
    cache is available, so nobody's to reserve (without a cgroup memory
    limit: under one, `_cgroup_memory` counts active page cache as used).
    Shared memory is not, and is the engine's: sd-server was measured to
    keep its weights in shared anonymous mappings (6 GB for FLUX.2 klein
    4B q8), which, left out, read as other programs' memory. It sums each
    process's own: shared memory a parent and a forked child both map
    would count twice, but neither engine forks.

    Returns:
        Both in MiB: what they hold, and of that their shared memory.
    """
    try:
        parent = psutil.Process(pid)
        processes = [parent, *parent.children(recursive=True)]
    except psutil.Error:
        return 0, 0
    total = shared = 0
    for each in processes:
        try:
            status = (proc / str(each.pid) / "status").read_text()
        except OSError:
            # No procfs (macOS): nothing tells file pages apart. One that
            # exited meanwhile holds nothing.
            with contextlib.suppress(psutil.Error):
                total += each.memory_info().rss
            continue
        for line in status.splitlines():
            name, _, value = line.partition(":")
            if name in ("RssAnon", "RssShmem"):
                total += int(value.split()[0]) * 1024
            if name == "RssShmem":
                shared += int(value.split()[0]) * 1024
    return total // _MIB, shared // _MIB


def _gpu_usage(index: int, pids: Collection[int]) -> Usage | None:
    try:
        pynvml.nvmlInit()
    except pynvml.NVMLError as error:
        _LOG.warning("Cannot read cuda:%s: %s", index, error)
        return None
    try:
        handle = pynvml.nvmlDeviceGetHandleByIndex(index)
        memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
        held = {
            process.pid: process.usedGpuMemory
            for process in pynvml.nvmlDeviceGetComputeRunningProcesses(handle)
            if process.usedGpuMemory is not None
        }
    except pynvml.NVMLError as error:
        _LOG.warning("Cannot read cuda:%s: %s", index, error)
        return None
    finally:
        _shutdown()
    ours = {pid: held[pid] // _MIB for pid in pids if pid in held}
    return Usage(
        total_mb=memory.total // _MIB,
        used_mb=memory.used // _MIB,
        held_mb=ours if ours or not pids else None,
    )


def _shutdown() -> None:
    with contextlib.suppress(pynvml.NVMLError):
        pynvml.nvmlShutdown()
