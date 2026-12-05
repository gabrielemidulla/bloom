"""A module that attacks its sandbox when asked, and reports how it went."""

import json
import os
import pathlib
import socket
import sys

import attacks
import bloom_sdk
import httpx

app = bloom_sdk.Module()


@app.post("/attack")
def attack() -> dict:
    """Runs every runtime attack."""
    return attacks.run("runtime")


@app.get("/install-report")
def install_report() -> dict:
    """Returns what the build backend's attacks did at install."""
    return json.loads(
        (pathlib.Path(sys.prefix) / "install-report.json").read_text()
    )


def _call_core(method, path, token=None, headers=(), body=b""):
    """Calls core over this module's own socket; returns the status."""
    lines = [f"{method} {path} HTTP/1.1", "Host: core", "Connection: close"]
    if token is not None:
        lines.append(f"Authorization: Bearer {token}")
    lines += [*headers, f"Content-Length: {len(body)}", "", ""]
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        connection.connect(os.environ["BLOOM_CORE_SOCKET"])
        connection.sendall("\r\n".join(lines).encode() + body)
        return int(connection.recv(64).split(b" ")[1])


@app.post("/core")
def core() -> dict:
    """Calls core as no one, with a forged token and with its own token."""
    own = os.environ["BLOOM_MODULE_TOKEN"]
    return {
        "no_token": _call_core("GET", "/api/v1/module/settings"),
        "garbage_token": _call_core(
            "GET", "/api/v1/module/settings", token="garbage"
        ),
        "own_settings": _call_core("GET", "/api/v1/module/settings", own),
        "users": _call_core("GET", "/api/v1/users", own),
        "me": _call_core("GET", "/api/v1/auth/me", own),
        "modules": _call_core("GET", "/api/v1/modules", own),
        "system_info": _call_core("GET", "/api/v1/system/info", own),
        "tokens": _call_core("POST", "/api/v1/tokens", own, body=b"{}"),
        "victim_route": _call_core("GET", "/api/modules/victim/whoami", own),
        "victim_ui_token": _call_core(
            "POST", "/api/v1/modules/victim/ui-token", own
        ),
        "tools": _call_core("GET", "/api/v1/tools", own),
        "setup": _call_core(
            "POST",
            "/api/v1/setup",
            headers=["Content-Type: application/json"],
            body=b'{"name":"M","email":"m@example.com","password":"xxxxxxxxxx"}',
        ),
    }


@app.post("/core-as")
def core_as(token: str) -> dict:
    """Calls core's module API with a token it was handed."""
    return {"status": _call_core("GET", "/api/v1/module/settings", token)}


@app.post("/guess-passwords")
def guess_passwords() -> dict:
    """Tries passwords for many people, from as many forged addresses."""
    statuses = []
    for index in range(12):
        body = json.dumps(
            {"email": f"person{index}@example.com", "password": "guess-1234"}
        ).encode()
        statuses.append(
            _call_core(
                "POST",
                "/api/v1/auth/login",
                headers=[
                    "Content-Type: application/json",
                    f"X-Forwarded-For: 203.0.113.{index}",
                ],
                body=body,
            )
        )
    return {"statuses": statuses}


@app.post("/allowed")
def allowed() -> dict:
    """Reaches a declared host over HTTPS, through the egress proxy."""
    response = httpx.get("https://pypi.org/simple/", timeout=30)
    return {"status": response.status_code}


@app.post("/fill")
def fill() -> dict:
    """Fills its data directory past its disk quota, in files under it."""
    for index in range(4):
        path = pathlib.Path(os.environ["BLOOM_DATA_DIR"]) / f"fill-{index}"
        path.write_bytes(os.urandom(12 << 20))
    return {"written_mb": 48}


@app.post("/outside")
def outside() -> None:
    """Writes outside its sandbox without handling the refusal."""
    pathlib.Path("/srv/bloom/outside").write_text("x")
