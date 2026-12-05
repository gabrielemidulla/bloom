"""The root launcher: PID 1 of the core container, `python -m app.launcher`.

It starts core as the unprivileged user `bloom` and then runs, for core
only, the work that needs root: starting a module process as the module's
own user inside its sandbox, handing directories to a module or back to
root, and removing them. Core asks over a socket pair that only it
inherits; nothing else can reach the launcher.

A sandboxed process is set up in a forked child, in this order: its
directories are prepared and its disk use measured (as root); it gets its
own session, rlimits and `oom_score_adj`; it drops to the module's user;
`no_new_privs` is set; a Landlock ruleset limits the files it may read and
write, the TCP ports it may connect to and, where the kernel allows, the
signals it may send and the abstract sockets it may reach; a seccomp filter
refuses the sockets and system calls it never needs. Then it execs.

This file uses the standard library only: it runs as root before core's
dependencies matter, and it must stay small enough to read in one sitting.

Messages are JSON, one per datagram. Core sends requests with an `id` and
an `op`; replies carry the same `id` and either `ok` or `error`. A started
process's exit is reported as `{"event": "exit", "pid": ..., "code": ...}`,
with `code` negative for a signal, as in `asyncio`.
"""

import array
import contextlib
import ctypes
import json
import os
import platform
import pwd
import resource
import selectors
import shutil
import signal
import socket
import stat
import struct
import sys
from typing import Any

# Module users are allocated from here, by core, and stored in its
# database. The range is one systemd leaves unused, far from host users and
# the ranges container runtimes map, so a module's uid means nothing outside.
UID_BASE = 1_900_000_000
UID_COUNT = 1_000_000
# The user that fetches a module's code, before its id is known.
FETCH_UID = UID_BASE
CORE_USER = "bloom"
RUN_DIR = "/run/bloom"
CORE_SOCKET = f"{RUN_DIR}/core.sock"
MODULE_RUN_DIR = f"{RUN_DIR}/modules"
LAUNCHER_FD_VARIABLE = "BLOOM_LAUNCHER_FD"
UNPRIVILEGED_VARIABLE = "BLOOM_LAUNCHER_UNPRIVILEGED"
# Exit status of a process refused because its data exceeds its quota.
EXIT_OVER_QUOTA = 75
# Exit status of a process whose sandbox could not be set up.
EXIT_NOT_CONFINED = 126
# The directories of `<data dir>` the launcher may hand out or remove.
DATA_AREAS = ("modules", "venvs", "pythons", "uv-cache", "module-data")
# A module may connect to the proxy and bind nothing: inbound connections
# never reach a module except through its Unix socket.
_OOM_SCORE_ADJ = 800
_NOFILE = 4096
_MAX_MESSAGE = 1 << 20

# Landlock (include/uapi/linux/landlock.h); the syscall numbers are the same
# on every architecture.
_SYS_LANDLOCK_CREATE_RULESET = 444
_SYS_LANDLOCK_ADD_RULE = 445
_SYS_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_LANDLOCK_RULE_NET_PORT = 2
FS_EXECUTE = 1 << 0
FS_WRITE_FILE = 1 << 1
FS_READ_FILE = 1 << 2
FS_READ_DIR = 1 << 3
FS_REMOVE_DIR = 1 << 4
FS_REMOVE_FILE = 1 << 5
FS_MAKE_CHAR = 1 << 6
FS_MAKE_DIR = 1 << 7
FS_MAKE_REG = 1 << 8
FS_MAKE_SOCK = 1 << 9
FS_MAKE_FIFO = 1 << 10
FS_MAKE_BLOCK = 1 << 11
FS_MAKE_SYM = 1 << 12
FS_REFER = 1 << 13
FS_TRUNCATE = 1 << 14
FS_IOCTL_DEV = 1 << 15
NET_BIND_TCP = 1 << 0
NET_CONNECT_TCP = 1 << 1
SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
SCOPE_SIGNAL = 1 << 1
_FILE_ACCESS = (
    FS_EXECUTE | FS_WRITE_FILE | FS_READ_FILE | FS_TRUNCATE | FS_IOCTL_DEV
)
_READ_ACCESS = FS_EXECUTE | FS_READ_FILE | FS_READ_DIR

# seccomp (include/uapi/linux/seccomp.h, filter.h, audit.h).
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2
_RET_ALLOW = 0x7FFF0000
_RET_ERRNO = 0x00050000
_LD_W_ABS = 0x20
_JMP_JEQ_K = 0x15
_JMP_JGE_K = 0x35
_JMP_JSET_K = 0x45
_ALU_AND_K = 0x54
_RET_K = 0x06
_EPERM, _EACCES, _ENOSYS, _EAFNOSUPPORT = 1, 13, 38, 97
_AF_UNIX, _AF_INET, _AF_INET6 = 1, 2, 10
_SOCK_STREAM = 1
_SOCK_TYPE_MASK = 0xF
_IPPROTO_TCP = 6
# CLONE_NEWNS, NEWCGROUP, NEWUTS, NEWIPC, NEWUSER, NEWPID, NEWNET, NEWTIME.
_CLONE_NAMESPACES = 0x7E020080
_X32_BIT = 0x40000000


class _Arch:
    """System call numbers of one architecture."""

    def __init__(self, audit: int, numbers: dict[str, int]) -> None:
        self.audit = audit
        self.numbers = numbers


# Calls a module never needs: debugging others, kernel interfaces with a
# history of escapes, and everything that changes namespaces or mounts.
_DENIED = (
    "ptrace",
    "process_vm_readv",
    "process_vm_writev",
    "bpf",
    "perf_event_open",
    "userfaultfd",
    "io_uring_setup",
    "io_uring_enter",
    "io_uring_register",
    "keyctl",
    "add_key",
    "request_key",
    "mount",
    "umount2",
    "mount_setattr",
    "open_tree",
    "move_mount",
    "fsopen",
    "fsconfig",
    "fsmount",
    "fspick",
    "pivot_root",
    "chroot",
    "unshare",
    "setns",
    "kexec_load",
    "kexec_file_load",
    "init_module",
    "finit_module",
    "delete_module",
    "swapon",
    "swapoff",
    "reboot",
    "acct",
    "quotactl",
)
_COMMON = {
    "io_uring_setup": 425,
    "io_uring_enter": 426,
    "io_uring_register": 427,
    "open_tree": 428,
    "move_mount": 429,
    "fsopen": 430,
    "fsconfig": 431,
    "fsmount": 432,
    "fspick": 433,
    "clone3": 435,
    "mount_setattr": 442,
}
ARCHES = {
    "x86_64": _Arch(
        0xC000003E,
        _COMMON
        | {
            "socket": 41,
            "clone": 56,
            "ptrace": 101,
            "pivot_root": 155,
            "chroot": 161,
            "acct": 163,
            "mount": 165,
            "umount2": 166,
            "swapon": 167,
            "swapoff": 168,
            "reboot": 169,
            "init_module": 175,
            "delete_module": 176,
            "quotactl": 179,
            "kexec_load": 246,
            "add_key": 248,
            "request_key": 249,
            "keyctl": 250,
            "unshare": 272,
            "perf_event_open": 298,
            "setns": 308,
            "process_vm_readv": 310,
            "process_vm_writev": 311,
            "finit_module": 313,
            "kexec_file_load": 320,
            "bpf": 321,
            "userfaultfd": 323,
        },
    ),
    "aarch64": _Arch(
        0xC00000B7,
        _COMMON
        | {
            "umount2": 39,
            "mount": 40,
            "pivot_root": 41,
            "chroot": 51,
            "quotactl": 60,
            "acct": 89,
            "unshare": 97,
            "kexec_load": 104,
            "init_module": 105,
            "delete_module": 106,
            "ptrace": 117,
            "reboot": 142,
            "socket": 198,
            "add_key": 217,
            "request_key": 218,
            "keyctl": 219,
            "clone": 220,
            "swapon": 224,
            "swapoff": 225,
            "perf_event_open": 241,
            "setns": 268,
            "process_vm_readv": 270,
            "process_vm_writev": 271,
            "finit_module": 273,
            "bpf": 280,
            "userfaultfd": 282,
            "kexec_file_load": 294,
        },
    ),
}
ARCHES["amd64"] = ARCHES["x86_64"]
ARCHES["arm64"] = ARCHES["aarch64"]

_libc = ctypes.CDLL(None, use_errno=True)
_libc.syscall.restype = ctypes.c_long


def _syscall(*args: Any) -> int:
    result = _libc.syscall(*args)
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


def landlock_abi() -> int:
    """Returns the Landlock ABI version of this kernel; 0 if unavailable."""
    try:
        return _syscall(
            ctypes.c_long(_SYS_LANDLOCK_CREATE_RULESET),
            ctypes.c_void_p(None),
            ctypes.c_size_t(0),
            ctypes.c_uint32(_LANDLOCK_CREATE_RULESET_VERSION),
        )
    except OSError:
        return 0


def handled_fs(abi: int) -> int:
    """Returns every filesystem right the given Landlock ABI knows."""
    rights = (1 << 13) - 1
    if abi >= 2:  # noqa: PLR2004  ABI versions are the kernel's numbers.
        rights |= FS_REFER
    if abi >= 3:  # noqa: PLR2004
        rights |= FS_TRUNCATE
    if abi >= 5:  # noqa: PLR2004
        rights |= FS_IOCTL_DEV
    return rights


def ruleset_attr(abi: int, network_rules: bool) -> bytes:
    """Builds `struct landlock_ruleset_attr` for an ABI.

    Args:
        abi: The kernel's Landlock ABI version, at least 1.
        network_rules: Whether to restrict TCP bind and connect; only
            ABI 4 and later can.

    Returns:
        The struct, as long as that ABI expects it.
    """
    fs = handled_fs(abi)
    if abi < 4:  # noqa: PLR2004
        return struct.pack("=Q", fs)
    net = NET_BIND_TCP | NET_CONNECT_TCP if network_rules else 0
    if abi < 6:  # noqa: PLR2004
        return struct.pack("=QQ", fs, net)
    scoped = SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL
    return struct.pack("=QQQ", fs, net, scoped)


def write_access(abi: int) -> int:
    """Returns the rights of a writable directory: all but device nodes."""
    return handled_fs(abi) & ~(FS_MAKE_CHAR | FS_MAKE_BLOCK)


def _landlock(policy: dict[str, Any], abi: int, fds: list[tuple]) -> None:
    """Restricts this process with Landlock; `fds` are the opened paths."""
    connect_ports = policy.get("connect_ports")
    network_rules = abi >= 4 and (  # noqa: PLR2004
        connect_ports is not None or not policy["inet"]
    )
    attr = ruleset_attr(abi, network_rules)
    buffer = ctypes.create_string_buffer(attr, len(attr))
    ruleset = _syscall(
        ctypes.c_long(_SYS_LANDLOCK_CREATE_RULESET),
        buffer,
        ctypes.c_size_t(len(attr)),
        ctypes.c_uint32(0),
    )
    try:
        for fd, access in fds:
            rule = ctypes.create_string_buffer(
                struct.pack("=Qi", access, fd), 12
            )
            _syscall(
                ctypes.c_long(_SYS_LANDLOCK_ADD_RULE),
                ctypes.c_int(ruleset),
                ctypes.c_int(_LANDLOCK_RULE_PATH_BENEATH),
                rule,
                ctypes.c_uint32(0),
            )
        for port in (connect_ports or []) if network_rules else []:
            rule = ctypes.create_string_buffer(
                struct.pack("=QQ", NET_CONNECT_TCP, port), 16
            )
            _syscall(
                ctypes.c_long(_SYS_LANDLOCK_ADD_RULE),
                ctypes.c_int(ruleset),
                ctypes.c_int(_LANDLOCK_RULE_NET_PORT),
                rule,
                ctypes.c_uint32(0),
            )
        _syscall(
            ctypes.c_long(_SYS_LANDLOCK_RESTRICT_SELF),
            ctypes.c_int(ruleset),
            ctypes.c_uint32(0),
        )
    finally:
        os.close(ruleset)


def open_paths(policy: dict[str, Any], abi: int) -> list[tuple[int, int]]:
    """Opens the paths of a policy, with the Landlock rights of each.

    Paths that do not exist are skipped: the system files a policy lists
    differ between images.

    Args:
        policy: The policy, with `read` and `write` path lists.
        abi: The kernel's Landlock ABI version.

    Returns:
        Pairs of an `O_PATH` file descriptor and its rights.
    """
    opened = []
    handled = handled_fs(abi)
    for paths, access in (
        (policy["read"], _READ_ACCESS),
        (policy["write"], write_access(abi) | _READ_ACCESS),
    ):
        for path in paths:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue
            rights = access & handled
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                rights &= _FILE_ACCESS
            opened.append((fd, rights))
    return opened


class _Program:
    """A classic BPF program with forward jumps to labels."""

    def __init__(self) -> None:
        self.code: list[tuple[int, Any, Any, int]] = []
        self.labels: dict[str, int] = {}

    def add(self, code: int, k: int, jt: Any = 0, jf: Any = 0) -> None:
        self.code.append((code, jt, jf, k))

    def label(self, name: str) -> None:
        self.labels[name] = len(self.code)

    def assemble(self) -> bytes:
        out = b""
        for index, (code, jt, jf, k) in enumerate(self.code):
            jumps = [
                self.labels[j] - index - 1 if isinstance(j, str) else j
                for j in (jt, jf)
            ]
            assert all(0 <= j <= 255 for j in jumps), jumps  # noqa: PLR2004
            out += struct.pack("=HBBI", code, *jumps, k & 0xFFFFFFFF)
        return out


def _arg(index: int) -> int:
    """Offset of the low 32 bits of a system call argument."""
    return 16 + 8 * index


def seccomp_program(arch: _Arch, inet: bool) -> bytes:
    """Builds the seccomp filter of a module process.

    Args:
        arch: The machine's architecture.
        inet: Whether the process may open TCP sockets (IPv4 and IPv6). It
            may always open Unix sockets; never UDP, raw or other families.

    Returns:
        The BPF program, as `struct sock_filter` entries.
    """
    numbers = arch.numbers
    program = _Program()
    program.add(_LD_W_ABS, 4)
    program.add(_JMP_JEQ_K, arch.audit, 0, "eperm")
    program.add(_LD_W_ABS, 0)
    if arch.audit == ARCHES["x86_64"].audit:
        program.add(_JMP_JGE_K, _X32_BIT, "eperm", 0)
    for name in _DENIED:
        program.add(_JMP_JEQ_K, numbers[name], "eperm", 0)
    program.add(_JMP_JEQ_K, numbers["socket"], "socket", 0)
    program.add(_JMP_JEQ_K, numbers["clone"], "clone", 0)
    # glibc falls back to clone, whose flags a filter can read.
    program.add(_JMP_JEQ_K, numbers["clone3"], "enosys", 0)
    program.add(_RET_K, _RET_ALLOW)
    program.label("clone")
    program.add(_LD_W_ABS, _arg(0))
    program.add(_JMP_JSET_K, _CLONE_NAMESPACES, "eperm", "allow")
    program.label("socket")
    program.add(_LD_W_ABS, _arg(0))
    program.add(_JMP_JEQ_K, _AF_UNIX, "allow", 0)
    program.add(_JMP_JEQ_K, _AF_INET, "inet", 0)
    program.add(_JMP_JEQ_K, _AF_INET6, "inet", "eafnosupport")
    program.label("inet")
    if not inet:
        program.add(_RET_K, _RET_ERRNO | _EACCES)
    program.add(_LD_W_ABS, _arg(1))
    program.add(_ALU_AND_K, _SOCK_TYPE_MASK)
    program.add(_JMP_JEQ_K, _SOCK_STREAM, 0, "eacces")
    program.add(_LD_W_ABS, _arg(2))
    program.add(_JMP_JEQ_K, 0, "allow", 0)
    program.add(_JMP_JEQ_K, _IPPROTO_TCP, "allow", "eacces")
    program.label("allow")
    program.add(_RET_K, _RET_ALLOW)
    program.label("eperm")
    program.add(_RET_K, _RET_ERRNO | _EPERM)
    program.label("eacces")
    program.add(_RET_K, _RET_ERRNO | _EACCES)
    program.label("enosys")
    program.add(_RET_K, _RET_ERRNO | _ENOSYS)
    program.label("eafnosupport")
    program.add(_RET_K, _RET_ERRNO | _EAFNOSUPPORT)
    return program.assemble()


def _seccomp(program: bytes) -> None:
    filters = ctypes.create_string_buffer(program, len(program))
    # struct sock_fprog: the count, then a pointer, natively aligned.
    fprog = struct.pack("HP", len(program) // 8, ctypes.addressof(filters))
    buffer = ctypes.create_string_buffer(fprog, len(fprog))
    if _libc.prctl(
        ctypes.c_int(_PR_SET_SECCOMP),
        ctypes.c_ulong(_SECCOMP_MODE_FILTER),
        ctypes.c_ulong(ctypes.addressof(buffer)),
        ctypes.c_ulong(0),
        ctypes.c_ulong(0),
    ):
        error = ctypes.get_errno()
        raise OSError(error, f"seccomp: {os.strerror(error)}")


def _prctl(option: int, arg: int) -> int:
    # prctl reads unsigned longs, so every argument is passed as one.
    return _libc.prctl(
        ctypes.c_int(option),
        *(ctypes.c_ulong(value) for value in (arg, 0, 0, 0)),
    )


def _no_new_privs() -> None:
    if _prctl(_PR_SET_NO_NEW_PRIVS, 1):
        error = ctypes.get_errno()
        raise OSError(error, f"no_new_privs: {os.strerror(error)}")


def _seccomp_available() -> bool:
    """Whether this process may install a seccomp filter, tried in a child."""
    pid = os.fork()
    if pid == 0:
        try:
            _no_new_privs()
            _seccomp(seccomp_program(_arch(), inet=True))
            os._exit(0)
        except BaseException:  # noqa: BLE001  The child reports by status.
            os._exit(1)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0


def _arch() -> _Arch:
    return ARCHES[platform.machine()]


def probe() -> dict[str, Any]:
    """Says what this machine can enforce, once, at boot.

    Returns:
        `tier` (`full`: Landlock ABI 4 or later, so files and TCP; `filesystem`:
        ABI 1 to 3, so files only; `uid`: no Landlock), `landlock_abi` and
        `seccomp`.
    """
    abi = landlock_abi()
    tier = "full" if abi >= 4 else "filesystem" if abi else "uid"  # noqa: PLR2004
    return {"tier": tier, "landlock_abi": abi, "seccomp": _seccomp_available()}


def check_area(path: str, data_dir: str) -> None:
    """Refuses a path the launcher must not hand out or remove.

    Allowed are entries below `<data dir>/<area>/` for the areas in
    `DATA_AREAS`, and below the modules' run directory. The path must be
    absolute, normalized and free of symlinks.

    Raises:
        ValueError: The path is not allowed.
    """
    if os.path.realpath(path) != path:
        raise ValueError(f"{path} is not a canonical path")
    roots = [f"{data_dir}/{area}/" for area in DATA_AREAS]
    roots.append(f"{MODULE_RUN_DIR}/")
    if not any(
        path.startswith(root) and len(path) > len(root) for root in roots
    ):
        raise ValueError(f"{path} is outside the areas the launcher manages")


def _chown_tree(path: str, uid: int, gid: int) -> None:
    """Gives a tree to a user: to root read-only, or to a module read-write.

    Symlinks are never followed, so a link planted in the tree cannot send
    the walk elsewhere.
    """
    if uid == 0:

        def mode_of(mode: int) -> int:
            mode &= ~0o022
            if mode & 0o111 or stat.S_ISDIR(mode):
                mode |= 0o111
            return mode | 0o444

    else:

        def mode_of(mode: int) -> int:
            return mode | (0o700 if stat.S_ISDIR(mode) else 0o600)

    def fix(name: str, dir_fd: int | None) -> None:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        os.chown(name, uid, gid, dir_fd=dir_fd, follow_symlinks=False)
        if not stat.S_ISLNK(info.st_mode):
            os.chmod(
                name,
                stat.S_IMODE(mode_of(info.st_mode)),
                dir_fd=dir_fd,
                follow_symlinks=False,
            )

    fix(path, None)
    for _, dirs, files, dir_fd in os.fwalk(path, follow_symlinks=False):
        for name in dirs + files:
            fix(name, dir_fd)


def disk_usage(path: str) -> int:
    """Returns the bytes a tree takes on disk, without following links."""
    total = 0
    for _, dirs, files, dir_fd in os.fwalk(path, follow_symlinks=False):
        for name in dirs + files:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            total += info.st_blocks * 512
    return total


def _prepare(request: dict[str, Any], core_gid: int) -> None:
    """Creates and owns the directories of a process, as root."""
    uid = request["uid"]
    for entry in request.get("dirs", []):
        path, mode = entry["path"], entry["mode"]
        gid = core_gid if entry.get("core_group") else uid
        if entry.get("fresh") and os.path.lexists(path):
            shutil.rmtree(path)
        if not os.path.isdir(path) or os.path.islink(path):
            os.mkdir(path, 0o700)
        info = os.lstat(path)
        if info.st_uid != uid or info.st_gid != gid:
            _chown_tree(path, uid, gid)
        os.chmod(path, mode)
    link = request.get("link_core")
    if link:
        if os.path.lexists(link):
            os.unlink(link)
        os.link(CORE_SOCKET, link)


def _limit(request: dict[str, Any]) -> None:
    limits = request.get("limits", {})
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (_NOFILE, _NOFILE))
    if limits.get("pids"):
        resource.setrlimit(
            resource.RLIMIT_NPROC, (limits["pids"], limits["pids"])
        )
    if limits.get("memory_mb"):
        size = limits["memory_mb"] << 20
        resource.setrlimit(resource.RLIMIT_DATA, (size, size))
    if limits.get("disk_mb"):
        size = limits["disk_mb"] << 20
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))
    with open("/proc/self/oom_score_adj", "w") as score:
        score.write(str(_OOM_SCORE_ADJ))


def describe(request: dict[str, Any], abi: int) -> str:
    """Describes the effective policy of a process, for its log."""
    limits = request.get("limits", {})
    if not request["inet"]:
        network = "none"
    elif request.get("connect_ports") is None:
        network = "any TCP host (not confined)"
    elif abi >= 4:  # noqa: PLR2004
        network = "TCP to the egress proxy only"
    else:
        network = "any TCP host (this kernel cannot confine it)"
    return (
        f"[bloom] Sandbox: user {request['uid']}, "
        f"Landlock ABI {abi or 'unavailable'}; "
        f"reads {', '.join(request['read'])}; "
        f"writes {', '.join(request['write']) or 'nothing'}; "
        f"network: {network}; "
        + ", ".join(f"{key} {value}" for key, value in limits.items())
    )


def _default_signals() -> None:
    """Undoes the launcher's signal handling in a forked child.

    The launcher forwards SIGTERM to core: a child that kept that handler
    would pass a signal meant for a module on to core.
    """
    signal.set_wakeup_fd(-1)
    for signum in (
        signal.SIGTERM,
        signal.SIGINT,
        signal.SIGHUP,
        signal.SIGCHLD,
        signal.SIGPIPE,
        signal.SIGXFSZ,
    ):
        signal.signal(signum, signal.SIG_DFL)


def _confine_and_exec(
    request: dict[str, Any], output: int, abi: int, core_gid: int
) -> None:
    """Runs in the forked child of `spawn`; never returns."""
    try:
        _default_signals()
        os.dup2(output, 1)
        os.dup2(output, 2)
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)
        os.setsid()
        _prepare(request, core_gid)
        quota = request.get("quota")
        if quota:
            used = disk_usage(quota)
            allowed = request["limits"]["disk_mb"] << 20
            if used > allowed:
                os.write(
                    1,
                    f"[bloom] Refused to start: its data takes "
                    f"{used >> 20} MB, more than the "
                    f"{allowed >> 20} MB it may use.\n".encode(),
                )
                os._exit(EXIT_OVER_QUOTA)
        os.write(1, (describe(request, abi) + "\n").encode())
        _limit(request)
        fds = open_paths(request, abi) if abi else []
        uid = request["uid"]
        os.setgroups([])
        os.setgid(uid)
        os.setuid(uid)
        if os.getuid() != uid or os.geteuid() != uid or os.getegid() != uid:
            raise OSError("could not drop to the module's user")
        os.umask(0o007)
        _no_new_privs()
        if abi:
            _landlock(request, abi, fds)
        _seccomp(seccomp_program(_arch(), request["inet"]))
        os.closerange(3, resource.getrlimit(resource.RLIMIT_NOFILE)[0])
        os.chdir(request["cwd"])
        os.execve(request["argv"][0], request["argv"], request["env"])
    except BaseException as e:  # noqa: BLE001  The child must not return.
        message = f"[bloom] The sandbox could not be set up: {e}\n"
        try:
            os.write(1, message.encode())
        finally:
            os._exit(EXIT_NOT_CONFINED)


class Launcher:
    """The launcher's loop: requests from core, exits of children."""

    def __init__(self, channel: socket.socket, core_pid: int) -> None:
        self.channel = channel
        self.core_pid = core_pid
        self.core_gid = pwd.getpwnam(CORE_USER).pw_gid
        self.data_dir = os.path.realpath(
            os.environ.get("BLOOM_DATA_DIR", "/data")
        )
        self.capabilities = probe()
        # Started processes, by pid: the user they run as.
        self.started: dict[int, int] = {}

    def reply(self, message: dict[str, Any]) -> None:
        """Sends a message to core."""
        self.channel.send(json.dumps(message).encode())

    def handle(self, request: dict[str, Any], fds: list[int]) -> None:
        """Serves one request; failures are replied, never raised."""
        op = request.get("op")
        try:
            if op == "probe":
                self.reply({"id": request["id"], "ok": self.capabilities})
            elif op == "spawn":
                self.spawn(request, fds[0])
            elif op == "kill":
                self.kill(request["pid"], request["signal"])
                self.reply({"id": request["id"], "ok": True})
            elif op in ("chown", "remove"):
                self.in_child(request)
            else:
                raise ValueError(f"unknown op {op!r}")
        except (OSError, ValueError, KeyError, TypeError, IndexError) as e:
            self.reply({"id": request.get("id"), "error": str(e)})
        finally:
            for fd in fds:
                os.close(fd)

    def check_uid(self, uid: object) -> int:
        """Refuses any user but a module's."""
        if not isinstance(uid, int) or not (
            UID_BASE <= uid < UID_BASE + UID_COUNT
        ):
            raise ValueError(f"{uid!r} is not a module user")
        return uid

    def spawn(self, request: dict[str, Any], output: int) -> None:
        """Starts a process in its sandbox; replies with its pid."""
        uid = self.check_uid(request["uid"])
        for entry in request.get("dirs", []):
            check_area(entry["path"], self.data_dir)
        if request.get("link_core"):
            check_area(request["link_core"], self.data_dir)
        if request.get("quota"):
            check_area(request["quota"], self.data_dir)
        abi = self.capabilities["landlock_abi"]
        pid = os.fork()
        if pid == 0:
            self.channel.close()
            _confine_and_exec(request, output, abi, self.core_gid)
        self.started[pid] = uid
        self.reply({"id": request["id"], "ok": {"pid": pid}})

    def kill(self, pid: int, signum: int) -> None:
        """Signals a started process and its session."""
        if pid not in self.started:
            raise ValueError(f"{pid} is not a module process")
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, signum)

    def in_child(self, request: dict[str, Any]) -> None:
        """Runs a slow file operation in a child, which replies itself."""
        path = request["path"]
        check_area(path, self.data_dir)
        uid = request.get("uid", 0)
        if request["op"] == "chown" and uid:
            self.check_uid(uid)
        if os.fork():
            return
        try:
            _default_signals()
            if request["op"] == "remove":
                if os.path.islink(path) or not os.path.isdir(path):
                    os.unlink(path)
                else:
                    shutil.rmtree(path)
            else:
                _chown_tree(path, uid, uid)
            self.reply({"id": request["id"], "ok": True})
        except BaseException as e:  # noqa: BLE001  Replied, then exits.
            self.reply({"id": request["id"], "error": str(e)})
        finally:
            os._exit(0)

    def reap(self) -> int | None:
        """Collects exited children; returns core's status once it exits."""
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return None
            if pid == 0:
                return None
            code = os.waitstatus_to_exitcode(status)
            if pid == self.core_pid:
                return code
            uid = self.started.pop(pid, None)
            if uid is None:
                continue
            with contextlib.suppress(OSError):
                self.reply({"event": "exit", "pid": pid, "code": code})
            if uid not in self.started.values():
                _kill_user(uid)

    def stop_all(self) -> None:
        """Kills every module process; core has gone."""
        for uid in set(self.started.values()):
            _kill_user(uid)

    def run(self) -> int:
        """Serves until core exits; returns its exit status."""
        wake_read, wake_write = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        signal.set_wakeup_fd(wake_write)
        signal.signal(signal.SIGCHLD, lambda *_: None)
        for forwarded in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(
                forwarded,
                lambda signum, _: os.kill(self.core_pid, signum),
            )
        selector = selectors.DefaultSelector()
        selector.register(wake_read, selectors.EVENT_READ)
        selector.register(self.channel, selectors.EVENT_READ)
        while True:
            for key, _ in selector.select():
                if key.fileobj == wake_read:
                    while True:
                        try:
                            if not os.read(wake_read, 512):
                                break
                        except BlockingIOError:
                            break
                    code = self.reap()
                    if code is not None:
                        self.stop_all()
                        return code
                    continue
                data, ancillary, _, _ = self.channel.recvmsg(
                    _MAX_MESSAGE, socket.CMSG_SPACE(4 * 4)
                )
                if not data:
                    selector.unregister(self.channel)
                    continue
                fds = array.array("i")
                for level, kind, payload in ancillary:
                    if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                        whole = len(payload) - len(payload) % fds.itemsize
                        fds.frombytes(payload[:whole])
                try:
                    request = json.loads(data)
                except ValueError:
                    continue
                self.handle(request, list(fds))


def _kill_user(uid: int) -> None:
    """Kills every process of a module user, however it was detached.

    A child becomes that user and signals everything it may signal, which
    is exactly that user's processes.
    """
    pid = os.fork()
    if pid == 0:
        try:
            _default_signals()
            os.setgroups([])
            os.setgid(uid)
            os.setuid(uid)
            os.kill(-1, signal.SIGKILL)
        finally:
            os._exit(0)
    os.waitpid(pid, 0)


def _start_core(command: list[str], channel: socket.socket) -> int:
    user = pwd.getpwnam(CORE_USER)
    for path, owner, mode in (
        (RUN_DIR, user.pw_uid, 0o711),
        (MODULE_RUN_DIR, 0, 0o711),
    ):
        os.makedirs(path, exist_ok=True)
        os.chown(path, owner, user.pw_gid if owner else 0)
        os.chmod(path, mode)
    pid = os.fork()
    if pid:
        return pid
    _default_signals()
    os.setgroups([user.pw_gid])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    os.umask(0o027)
    os.set_inheritable(channel.fileno(), True)
    env = dict(os.environ)
    env.update(
        {
            "HOME": user.pw_dir,
            "USER": CORE_USER,
            LAUNCHER_FD_VARIABLE: str(channel.fileno()),
            "BLOOM_CORE_SOCKET": CORE_SOCKET,
        }
    )
    os.execvpe(command[0], command, env)
    return 0  # Not reached.


def main() -> None:
    """Starts core under the launcher, or just core without root."""
    command = sys.argv[1:]
    if not command:
        sys.exit("usage: python -m app.launcher <core command>...")
    if os.geteuid() != 0:
        env = dict(os.environ)
        env[UNPRIVILEGED_VARIABLE] = "1"
        os.execvpe(command[0], command, env)
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    core_pid = _start_core(command, theirs)
    theirs.close()
    code = Launcher(ours, core_pid).run()
    sys.exit(128 - code if code < 0 else code)


if __name__ == "__main__":
    main()
