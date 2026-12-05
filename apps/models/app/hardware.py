"""Detects what this machine can run: GPUs, RAM, CPUs.

Every probe degrades instead of failing: no NVIDIA driver means no GPUs, an
unreadable cgroup means the host's RAM.
"""

import contextlib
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
# Bloom keeps this share of each device free for spikes and other programs.
HEADROOM = 0.10


class Gpu(pydantic.BaseModel):
    """An NVIDIA GPU.

    Attributes:
        index: NVML index, also the CUDA device index.
        name: Product name.
        total_mb: Total memory.
        free_mb: Memory free when Bloom started.
    """

    index: int
    name: str
    total_mb: int
    free_mb: int


class Device(pydantic.BaseModel):
    """A device the scheduler places instances on.

    Attributes:
        id: `cuda:<index>`, `metal` or `cpu`.
        kind: `cuda`, `metal` or `cpu`.
        total_mb: Total memory of the device.
        budget_mb: What Bloom may use: free memory at start (or the admin
            override) minus the headroom.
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
        ram_available_mb: RAM available when Bloom started.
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

    def _gpu_devices(self) -> list[Device]:
        return [device for device in self.devices if device.kind != "cpu"]


def detect(
    ram_mb: int | None = None, gpu_mb: list[int] | None = None
) -> Hardware:
    """Probes the machine.

    Args:
        ram_mb: Admin override of the RAM Bloom may use.
        gpu_mb: Admin override of the memory Bloom may use per GPU; GPUs past
            the end of the list are hidden.

    Returns:
        The detected hardware with per-device budgets.
    """
    system = platform.system().lower()
    machine = platform.machine().lower()
    ram_total, ram_available = _ram_mb()
    gpus = _nvidia_gpus()
    metal = system == "darwin" and machine == "arm64"
    devices: list[Device] = []
    for position, gpu in enumerate(gpus):
        free = gpu.free_mb
        if gpu_mb is not None:
            if position >= len(gpu_mb):
                continue
            free = gpu_mb[position]
        devices.append(
            Device(
                id=f"cuda:{gpu.index}",
                kind="cuda",
                total_mb=gpu.total_mb,
                budget_mb=_with_headroom(free),
            )
        )
    ram_free = ram_mb if ram_mb is not None else ram_available
    if metal:
        # Unified memory: Metal and the CPU share RAM. macOS lets the GPU
        # wire about three quarters of it, so that is Metal's share.
        metal_mb = ram_free * 3 // 4
        devices.append(
            Device(
                id="metal",
                kind="metal",
                total_mb=ram_total,
                budget_mb=_with_headroom(metal_mb),
            )
        )
        ram_free -= metal_mb
    devices.append(
        Device(
            id="cpu",
            kind="cpu",
            total_mb=ram_total,
            budget_mb=_with_headroom(ram_free),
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


def _with_headroom(free_mb: int) -> int:
    return max(0, int(free_mb * (1 - HEADROOM)))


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


def _ram_mb() -> tuple[int, int]:
    """Returns (total, available) RAM in MiB, within any cgroup limit."""
    memory = psutil.virtual_memory()
    total, available = memory.total, memory.available
    limit, usage = _cgroup_memory()
    if limit is not None and limit < total:
        total = limit
        if usage is not None:
            available = min(available, max(0, limit - usage))
    return total // _MIB, available // _MIB


def _cgroup_memory(
    root: pathlib.Path = pathlib.Path("/sys/fs/cgroup"),
) -> tuple[int | None, int | None]:
    """Returns the cgroup memory limit and usage in bytes, if limited."""
    candidates = [
        (root / "memory.max", root / "memory.current"),  # cgroup v2
        (
            root / "memory" / "memory.limit_in_bytes",  # cgroup v1
            root / "memory" / "memory.usage_in_bytes",
        ),
    ]
    for limit_path, usage_path in candidates:
        try:
            raw = limit_path.read_text().strip()
        except OSError:
            continue
        if raw == "max" or not raw.isdigit():
            return None, None
        try:
            usage = int(usage_path.read_text().strip())
        except (OSError, ValueError):
            usage = None
        # cgroup v1 reports "unlimited" as a huge number.
        limit = int(raw)
        return (limit, usage) if limit < 1 << 60 else (None, None)
    return None, None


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
            memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
            name = pynvml.nvmlDeviceGetName(handle)
            gpus.append(
                Gpu(
                    index=index,
                    name=name.decode() if isinstance(name, bytes) else name,
                    total_mb=memory.total // _MIB,
                    free_mb=memory.free // _MIB,
                )
            )
        return gpus
    except pynvml.NVMLError as error:
        _LOG.warning("NVML failed, ignoring GPUs: %s", error)
        return []
    finally:
        _shutdown()


def gpu_used_mb(index: int, pid: int | None = None) -> int | None:
    """Measures GPU memory in use, for the usage feedback after a load.

    Args:
        index: NVML index of the GPU.
        pid: If given, only memory used by this process (None when NVML cannot
            see it, e.g. inside a container's PID namespace).

    Returns:
        MiB in use, or None if it cannot be measured.
    """
    try:
        pynvml.nvmlInit()
    except pynvml.NVMLError:
        return None
    try:
        handle = pynvml.nvmlDeviceGetHandleByIndex(index)
        if pid is None:
            return pynvml.nvmlDeviceGetMemoryInfo(handle).used // _MIB
        for process in pynvml.nvmlDeviceGetComputeRunningProcesses(handle):
            if process.pid == pid and process.usedGpuMemory:
                return process.usedGpuMemory // _MIB
        return None
    except pynvml.NVMLError:
        return None
    finally:
        _shutdown()


def _shutdown() -> None:
    with contextlib.suppress(pynvml.NVMLError):
        pynvml.nvmlShutdown()
