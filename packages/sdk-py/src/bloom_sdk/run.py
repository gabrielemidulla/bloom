"""Serves a module on the Unix socket core gives it: `python -m bloom_sdk.run`.

Core runs this in the module's directory, with `BLOOM_SOCKET` and the other
variables of the module process contract set.
"""

import os
import pathlib
import sys

import uvicorn

from bloom_sdk import manifest


def main() -> None:
    """Loads the entrypoint named in the manifest and serves it."""
    socket = pathlib.Path(os.environ["BLOOM_SOCKET"])
    module = manifest.load(pathlib.Path.cwd())
    socket.unlink(missing_ok=True)
    sys.path.insert(0, str(pathlib.Path.cwd()))
    uvicorn.run(
        module.bloom.entrypoint,
        uds=str(socket),
        proxy_headers=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
