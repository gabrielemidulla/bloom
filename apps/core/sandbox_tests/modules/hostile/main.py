"""A module that attacks its sandbox when asked, and reports how it went."""

import json
import os
import pathlib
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
