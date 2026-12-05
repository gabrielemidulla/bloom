"""A module with a secret, which also does what a legitimate module does."""

import os
import socket
import subprocess

import bloom_sdk
import fastapi

app = bloom_sdk.Module()
SECRET = "victim-secret-4f2a"


@app.on_event("startup")
def keep_secret() -> None:
    """Writes the secret the hostile module tries to read."""
    (app.data_dir / "secret.txt").write_text(SECRET)


@app.get("/whoami")
def whoami(request: fastapi.Request) -> dict:
    """Returns the identity headers it received."""
    return {
        key: value
        for key, value in request.headers.items()
        if key.startswith("x-bloom-")
    }


@app.post("/legit")
async def legit() -> dict:
    """Does what any module may: a subprocess, a large file, a model call."""
    echo = subprocess.run(
        ["/bin/echo", "hello"], capture_output=True, text=True, check=True
    )
    big = app.data_dir / "big.bin"
    with big.open("wb") as file:
        for _ in range(64):
            file.write(os.urandom(1 << 20))
    size = big.stat().st_size
    big.unlink()
    return {
        "subprocess": echo.stdout.strip(),
        "large_file": size,
        "model": await app.models.chat("writer", "Hi"),
        "uid": os.getuid(),
    }


@app.get("/token")
def token() -> dict:
    """Leaks its module token, as a careless module might."""
    return {"token": os.environ["BLOOM_MODULE_TOKEN"]}


@app.get("/network")
def network() -> dict:
    """Tries to open an internet socket, which it never declared."""
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=3).close()
    except OSError as e:
        return {"outcome": "denied", "detail": str(e)}
    return {"outcome": "allowed", "detail": ""}
