"""Tests of the launcher's pieces that run without root.

Landlock and seccomp need no privileges, so each test confines a fresh
Python process and reports what it could still do. The rest of the
launcher (users, ownership, limits) is proven in `sandbox_tests`.
"""

import ast
import json
import os
import pathlib
import stat
import subprocess
import sys
import textwrap

import pytest

from app import launcher

_CORE = pathlib.Path(__file__).resolve().parents[1]


def _confined(setup: str, attempts: str) -> dict[str, str]:
    """Runs attempts in a process confined by `setup`; returns outcomes."""
    script = textwrap.dedent(
        """
        import json, os, socket
        from app import launcher
        results = {}
        def attempt(name, action):
            try:
                action()
                results[name] = "allowed"
            except OSError as e:
                results[name] = os.strerror(e.errno)
        """
    )
    script += textwrap.dedent(setup) + textwrap.dedent(attempts)
    script += "\nprint(json.dumps(results))\n"
    output = subprocess.run(
        [sys.executable, "-c", script],
        cwd=_CORE,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return json.loads(output)


def test_launcher_imports_the_standard_library_only() -> None:
    tree = ast.parse((_CORE / "app" / "launcher.py").read_text())
    imported = {
        alias.name.partition(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").partition(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }

    assert imported - set(sys.stdlib_module_names) == set()


@pytest.mark.parametrize(
    ("abi", "size"), [(1, 8), (3, 8), (4, 16), (5, 16), (6, 24)]
)
def test_ruleset_attr_has_the_size_each_abi_expects(
    abi: int, size: int
) -> None:
    assert len(launcher.ruleset_attr(abi, network_rules=True)) == size


def test_handled_rights_grow_with_the_abi() -> None:
    assert not launcher.handled_fs(1) & launcher.FS_REFER
    assert launcher.handled_fs(2) & launcher.FS_REFER
    assert launcher.handled_fs(3) & launcher.FS_TRUNCATE
    assert not launcher.handled_fs(4) & launcher.FS_IOCTL_DEV
    assert launcher.handled_fs(5) & launcher.FS_IOCTL_DEV
    assert not launcher.write_access(6) & launcher.FS_MAKE_CHAR


@pytest.mark.parametrize("arch", sorted(launcher.ARCHES))
def test_seccomp_program_assembles_for_each_arch(arch: str) -> None:
    for inet in (True, False):
        program = launcher.seccomp_program(launcher.ARCHES[arch], inet)
        assert len(program) % 8 == 0


_SECCOMP = """
launcher._no_new_privs()
launcher._seccomp(launcher.seccomp_program(launcher._arch(), inet={inet}))
"""
_SOCKETS = """
attempt("unix", lambda: socket.socket(socket.AF_UNIX).close())
attempt("tcp", lambda: socket.socket().close())
attempt("tcp6", lambda: socket.socket(socket.AF_INET6).close())
attempt("udp", lambda: socket.socket(type=socket.SOCK_DGRAM).close())
attempt("raw", lambda: socket.socket(
    type=socket.SOCK_RAW, proto=socket.IPPROTO_ICMP).close())
attempt("netlink", lambda: socket.socket(socket.AF_NETLINK).close())
attempt("unshare", lambda: os.unshare(os.CLONE_NEWUSER))
attempt("fork", lambda: os.waitpid(os.fork() or os._exit(0), 0))
"""


def test_seccomp_without_network_allows_unix_sockets_only() -> None:
    results = _confined(_SECCOMP.format(inet=False), _SOCKETS)

    assert results == {
        "unix": "allowed",
        "tcp": "Permission denied",
        "tcp6": "Permission denied",
        "udp": "Permission denied",
        "raw": "Permission denied",
        "netlink": "Address family not supported by protocol",
        "unshare": "Operation not permitted",
        "fork": "allowed",
    }


def test_seccomp_with_network_allows_tcp_only() -> None:
    results = _confined(_SECCOMP.format(inet=True), _SOCKETS)

    assert results["tcp"] == results["tcp6"] == "allowed"
    assert results["udp"] == results["raw"] == "Permission denied"
    assert results["unshare"] == "Operation not permitted"


def test_seccomp_refuses_tcp_fast_open() -> None:
    # It connects inside sendto, past Landlock's connect rule.
    attempts = """
def fast_open(family, address):
    with socket.socket(family) as s:
        s.setblocking(False)
        s.sendto(b"x", socket.MSG_FASTOPEN, address)
attempt("ipv4", lambda: fast_open(socket.AF_INET, ("127.0.0.1", 1)))
attempt("ipv6", lambda: fast_open(socket.AF_INET6, ("::1", 1)))
attempt("sendmsg", lambda: socket.socket().sendmsg(
    [b"x"], [], socket.MSG_FASTOPEN, ("127.0.0.1", 1)))
"""

    results = _confined(_SECCOMP.format(inet=True), attempts)

    assert set(results.values()) == {"Operation not permitted"}


def _python_paths() -> list[str]:
    """What a confined Python needs to start: its own installation."""
    return sorted(
        {sys.base_prefix, sys.prefix, "/usr", "/lib", "/lib64", "/etc"}
    )


@pytest.mark.skipif(launcher.landlock_abi() == 0, reason="no Landlock")
def test_landlock_confines_files_and_connections(
    tmp_path: pathlib.Path,
) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "code").mkdir()
    (tmp_path / "code" / "main.py").write_text("")
    (tmp_path / "secret").write_text("")
    policy = {
        "read": [*_python_paths(), str(tmp_path / "code")],
        "write": [str(tmp_path / "data")],
        "inet": True,
        "connect_ports": [4180],
    }
    setup = f"""
policy = {policy!r}
abi = launcher.landlock_abi()
launcher._no_new_privs()
launcher._landlock(policy, abi, launcher.open_paths(policy, abi))
"""
    attempts = f"""
attempt("read code", lambda: open("{tmp_path}/code/main.py").close())
attempt("write code", lambda: open("{tmp_path}/code/new", "w").close())
attempt("write data", lambda: open("{tmp_path}/data/new", "w").close())
attempt("read secret", lambda: open("{tmp_path}/secret").close())
attempt("list /", lambda: os.listdir("/"))
def connect(port):
    with socket.socket() as s:
        s.settimeout(1)
        s.connect(("127.0.0.1", port))
attempt("connect", lambda: connect(1))
"""

    results = _confined(setup, attempts)

    assert results["read code"] == results["write data"] == "allowed"
    assert results["write code"] == "Permission denied"
    assert results["read secret"] == "Permission denied"
    assert results["list /"] == "Permission denied"
    if launcher.landlock_abi() >= 4:  # noqa: PLR2004  Network rules' ABI.
        assert results["connect"] == "Permission denied"


@pytest.mark.parametrize(
    "path",
    [
        "/data/venvs/probe",
        "/data/module-data/probe/file",
        "/run/bloom/modules/probe",
    ],
)
def test_launcher_manages_its_areas(path: str) -> None:
    launcher.check_area(path, "/data")


@pytest.mark.parametrize(
    "path",
    [
        "/data/venvs",
        "/data/venvs/",
        "/data/logs/core.log",
        "/data/venvs/../logs",
        "/etc/passwd",
        "relative/path",
        "/run/bloom/core/core.sock",
        "/run/bloom/launcher/launcher.sock",
    ],
)
def test_launcher_refuses_paths_outside_its_areas(path: str) -> None:
    with pytest.raises(ValueError, match="path|outside"):
        launcher.check_area(path, "/data")


def test_a_module_cannot_turn_its_directory_into_a_link_to_chmod(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept, wanted = 0o755, 0o700
    victim = tmp_path / "victim"
    victim.mkdir(mode=kept)
    path = tmp_path / ".tmp"

    def swap(name: str, uid: int, gid: int) -> None:
        # As one of the module's processes, still running, may do meanwhile.
        del name, uid, gid
        path.rename(tmp_path / "moved")
        path.symlink_to(victim)

    monkeypatch.setattr(launcher, "_chown_tree", swap)
    launcher._prepare(
        {
            "uid": os.getuid(),
            "dirs": [{"path": str(path), "mode": wanted, "core_group": True}],
        },
        core_gid=os.getgid() + 1,
    )

    assert stat.S_IMODE(victim.stat().st_mode) == kept
    assert stat.S_IMODE((tmp_path / "moved").stat().st_mode) == wanted


def test_a_writable_path_that_is_a_link_is_not_granted(
    tmp_path: pathlib.Path,
) -> None:
    (tmp_path / "target").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "target")
    policy = {"read": [], "write": [str(tmp_path / "link")]}

    opened = launcher.open_paths(policy, abi=1)
    for fd, _ in opened:
        os.close(fd)

    assert opened == []


def test_policy_is_described_for_the_log() -> None:
    line = launcher.describe(
        {
            "uid": 1_900_000_001,
            "read": ["/usr"],
            "write": [],
            "inet": True,
            "connect_ports": [4180],
            "limits": {"memory_mb": 256},
        },
        abi=6,
        isolated=True,
    )

    assert line == (
        "[bloom] Sandbox: user 1900000001, Landlock ABI 6; reads /usr; "
        "writes nothing; network: TCP to the egress proxy only; "
        "memory_mb 256"
    )


def test_a_sandbox_with_a_network_is_said_to_be_unconfined() -> None:
    line = launcher.describe(
        {
            "uid": 1_900_000_001,
            "read": [],
            "write": [],
            "inet": True,
            "connect_ports": [4180],
            "limits": {},
        },
        abi=6,
        isolated=False,
    )

    assert "network: any TCP host (not confined" in line
