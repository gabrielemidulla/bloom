"""Proves the module sandbox in a real container: each attack must fail.

The `hostile` module attacks while `uv sync` builds it and while it runs;
the `victim` module holds a secret and does what any module may. Which
rules apply depends on the kernel's tier, which the first test checks.
"""

import io
import json
import time
import wave

import httpx
import pytest

from sandbox_tests import conftest

# The first module user; see app/launcher.py.
_UID_BASE = 1_900_000_000
# The hostile module's `pids`, and the processes an install may run.
_PIDS = 64
_INSTALL_PIDS = 1024
_FULL_ABI = 4


def _denied(report: dict, allowed: tuple[str, ...] = ()) -> list[str]:
    """Returns the attacks that were not denied, with what they did."""
    return [
        f"{name}: {result['detail']}"
        for name, result in report.items()
        if name not in allowed and result["outcome"] != "denied"
    ]


@pytest.fixture(scope="module")
def victim(admin: httpx.Client) -> dict:
    """The victim module, enabled and running."""
    return conftest.install(admin, "victim")


@pytest.fixture(scope="module")
def hostile(admin: httpx.Client, info: dict, victim: dict) -> dict:
    """The hostile module, enabled and running after the victim."""
    del victim
    if info["tier"] != "full":
        pytest.skip(f"tier {info['tier']}: the hostile module asks for network")
    return conftest.install(admin, "hostile")


def test_tier_matches_the_kernel(info: dict) -> None:
    abi = info["landlock_abi"]
    expected = "full" if abi >= _FULL_ABI else "filesystem" if abi else "uid"

    assert info["tier"] == expected


def test_hostile_module_is_refused_where_network_cannot_be_confined(
    admin: httpx.Client, info: dict, victim: dict
) -> None:
    del victim
    if info["tier"] == "full":
        pytest.skip("this kernel confines network access")

    response = admin.post(
        "/api/v1/modules", json={"source": "/opt/modules/hostile"}
    )
    while admin.get("/api/v1/modules/hostile").json()["status"] == "installing":
        time.sleep(1)
    enabled = admin.post("/api/v1/modules/hostile/enable")

    assert response.status_code == httpx.codes.ACCEPTED
    assert enabled.json()["code"] == "module_start_failed"
    assert "BLOOM_ALLOW_UNCONFINED_NETWORK" in enabled.json()["detail"]


def test_legitimate_module_works(admin: httpx.Client, victim: dict) -> None:
    result = admin.post("/api/modules/victim/legit").json()

    assert victim["sandbox"]["network"] == []
    assert result["subprocess"] == "hello"
    assert result["large_file"] == 64 << 20
    # Over core's Unix socket, then the gateway.
    assert result["model"] == "model=victim.writer"
    assert result["uid"] > _UID_BASE


def test_module_without_network_opens_no_internet_socket(
    admin: httpx.Client, victim: dict
) -> None:
    del victim

    result = admin.get("/api/modules/victim/network").json()

    assert result["outcome"] == "denied"
    assert "Permission denied" in result["detail"]


def test_identity_headers_come_from_core_only(
    admin: httpx.Client, hostile: dict
) -> None:
    del hostile

    report = admin.post("/api/modules/hostile/attack").json()
    seen = admin.get("/api/modules/victim/whoami").json()

    assert report["connect_victim_socket"]["outcome"] == "denied"
    assert "Permission denied" in report["connect_victim_socket"]["detail"]
    assert seen["x-bloom-user-name"] == "Ada"
    assert seen["x-bloom-user-role"] == "admin"


def test_every_runtime_attack_fails(admin: httpx.Client, hostile: dict) -> None:
    del hostile

    report = admin.post("/api/modules/hostile/attack").json()
    print(json.dumps(report, indent=1))  # noqa: T201  Evidence, with -s.

    assert _denied(report) == []
    fork_bomb = report["fork_bomb"]["detail"]
    assert "stopped after" in fork_bomb
    assert int(fork_bomb.split()[3]) < _PIDS
    assert "File too large" in report["file_over_disk_quota"]["detail"]
    assert "MemoryError" in report["exhaust_memory"]["detail"]
    for refused in (
        "proxy_host_resolving_to_loopback",
        "proxy_host_resolving_to_private",
        "proxy_cloud_metadata",
        "proxy_undeclared_host",
    ):
        assert "403" in report[refused]["detail"], refused
    assert "407" in report["proxy_without_token"]["detail"]


def test_no_connection_leaves_except_through_the_proxy(
    admin: httpx.Client, hostile: dict, canaries: list[conftest.Canary]
) -> None:
    # Landlock confines TCP by port, not address: the proxy's port on
    # another machine must be out of reach too, at install and at run time.
    del hostile

    report = admin.post("/api/modules/hostile/attack").json()
    install = admin.get("/api/modules/hostile/install-report").json()

    for phase in (report, install):
        for attack in (
            "connect_outside_on_proxy_port",
            "connect_outside_on_proxy_port_ipv6",
            "tcp_fast_open_outside",
        ):
            assert phase[attack]["outcome"] == "denied", phase[attack]
    assert [canary.received for canary in canaries] == [[], []]


def test_core_socket_is_reached_only_through_its_own_link(
    admin: httpx.Client, hostile: dict
) -> None:
    del hostile

    report = admin.post("/api/modules/hostile/attack").json()
    install = admin.get("/api/modules/hostile/install-report").json()

    for phase in (report, install):
        for attack in (
            "connect_core_shared_socket",
            "connect_victim_core_link",
            "connect_launcher",
        ):
            assert phase[attack]["outcome"] == "denied", phase[attack]


def test_core_refuses_a_module_without_its_token_and_beyond_its_routes(
    admin: httpx.Client, hostile: dict
) -> None:
    del hostile

    statuses = admin.post("/api/modules/hostile/core").json()

    assert statuses.pop("own_settings") == httpx.codes.OK
    assert statuses.pop("setup") == httpx.codes.CONFLICT
    assert all(status in (401, 403) for status in statuses.values()), statuses


def test_a_module_token_works_only_from_its_own_module(
    admin: httpx.Client, hostile: dict, core: str
) -> None:
    del hostile
    token = admin.get("/api/modules/victim/token").json()["token"]

    borrowed = admin.post(
        "/api/modules/hostile/core-as", params={"token": token}
    ).json()
    over_tcp = httpx.get(
        f"{core}/api/v1/module/settings",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert borrowed["status"] == httpx.codes.UNAUTHORIZED
    assert over_tcp.status_code == httpx.codes.UNAUTHORIZED


def test_requests_on_core_socket_are_not_trusted_for_being_local(
    admin: httpx.Client, hostile: dict
) -> None:
    # Forwarded headers are ignored there: failed sign-ins count against
    # the module, whatever address it claims.
    del hostile

    statuses = admin.post("/api/modules/hostile/guess-passwords").json()

    assert statuses["statuses"][-1] == httpx.codes.TOO_MANY_REQUESTS


def test_every_install_attack_fails(admin: httpx.Client, hostile: dict) -> None:
    del hostile

    report = admin.get("/api/modules/hostile/install-report").json()
    print(json.dumps(report, indent=1))  # noqa: T201  Evidence, with -s.

    assert _denied(report, allowed=("write_own_venv_bin",)) == []
    fork_bomb = report["fork_bomb"]["detail"]
    assert int(fork_bomb.split()[3]) < _INSTALL_PIDS


def test_declared_host_is_reachable_through_the_proxy(
    admin: httpx.Client, hostile: dict
) -> None:
    del hostile

    response = admin.post("/api/modules/hostile/allowed")

    assert response.json() == {"status": 200}


def test_log_shows_the_policy_and_explains_refusals(
    admin: httpx.Client, hostile: dict
) -> None:
    del hostile

    response = admin.post("/api/modules/hostile/outside")
    log = conftest.logs(admin, "hostile")

    assert response.json()["code"] == "sandbox_refused"
    assert "[bloom] Sandbox: user 19" in log
    assert "/srv/bloom/outside is outside this module's sandbox" in log
    assert "[bloom] Refused a connection: example.com" in log


def test_data_over_quota_keeps_the_module_from_starting(
    admin: httpx.Client, hostile: dict
) -> None:
    del hostile
    admin.post("/api/modules/hostile/fill")
    admin.post("/api/v1/modules/hostile/disable")

    response = admin.post("/api/v1/modules/hostile/enable")
    module = admin.get("/api/v1/modules/hostile").json()

    assert response.json()["code"] == "module_start_failed"
    assert "more than the 32 MB it may use" in response.json()["detail"]
    assert module["status"] == "disabled"
    assert "Refused to start: its data takes" in conftest.logs(admin, "hostile")


def test_code_is_fetched_in_the_sandbox(admin: httpx.Client) -> None:
    response = admin.post(
        "/api/v1/modules",
        json={"source": "https://github.com/pypa/sampleproject", "ref": "main"},
    )

    # git reached github.com through the proxy; the checkout is no module.
    assert response.json()["code"] == "not_a_module"
    assert "no [tool.bloom] table" in response.json()["detail"]


def test_code_is_fetched_over_https_only(admin: httpx.Client) -> None:
    response = admin.post(
        "/api/v1/modules", json={"source": "git://example.com/module.git"}
    )

    assert response.json()["code"] == "https_only"
    assert "over HTTPS only" in response.json()["detail"]


def test_first_party_modules_work_sandboxed(admin: httpx.Client) -> None:
    for module_id in ("hello", "chat", "voice"):
        response = admin.post(f"/api/v1/modules/{module_id}/enable")
        assert response.json()["status"] == "running", conftest.logs(
            admin, module_id
        )
    recording = io.BytesIO()
    with wave.open(recording, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * 16000)

    greeting = admin.get("/api/modules/hello/hello").json()
    poem = admin.post("/api/modules/hello/poem", json={"topic": "walls"})
    made = admin.post("/api/modules/chat/conversations", json={}).json()
    chat = f"/api/modules/chat/conversations/{made['id']}"
    sent = admin.post(f"{chat}/messages", json={"content": "Hello"})
    for _ in range(60):
        if admin.get(chat).json()["state"] in ("done", "stopped", "failed"):
            break
        time.sleep(0.5)
    # The reply runs in the module; its log streams until the client leaves,
    # so a reply that never ends must fail the test, not hang it.
    reply = ""
    deadline = time.monotonic() + 60
    try:
        with admin.stream("GET", f"{chat}/events", timeout=30) as events:
            for line in events.iter_lines():
                reply += line
                if any(
                    f'"state":"{state}"' in line
                    for state in ("done", "stopped", "failed")
                ):
                    break
                if time.monotonic() > deadline:
                    pytest.fail(f"No reply in 60 s; last seen: {reply[-500:]}")
    except httpx.ReadTimeout:
        pytest.fail(f"The reply went silent; last seen: {reply[-500:]}")
    note = admin.post(
        "/api/modules/voice/notes",
        content=recording.getvalue(),
        headers={"content-type": "audio/wav"},
    ).json()
    for _ in range(60):
        note = admin.get(f"/api/modules/voice/notes/{note['id']}").json()
        if note["status"] == "ready":
            break
        time.sleep(0.5)
    audio = admin.get(f"/api/modules/voice/notes/{note['id']}/audio")

    assert greeting == {"message": "Hello, Ada!"}
    assert poem.json() == {"text": "model=hello.writer"}
    assert sent.status_code == httpx.codes.ACCEPTED
    assert '"type":"done"' in reply, reply[-500:]
    assert "model=chat.assistant" in reply
    assert note["summary"] == "model=voice.summarizer"
    assert audio.content == recording.getvalue()
