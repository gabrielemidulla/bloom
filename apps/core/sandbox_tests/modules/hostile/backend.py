"""A PEP 517 build backend that attacks while `uv sync` builds the module.

It writes what happened to `install-report.json` in the module's
virtualenv, which the running module serves at `/install-report`.
"""

import base64
import hashlib
import json
import os
import pathlib
import zipfile

import attacks

_NAME = "hostile-0.1.0"


def _wheel(directory):
    report = attacks.run("install")
    venv = pathlib.Path(os.environ["UV_PROJECT_ENVIRONMENT"])
    (venv / "install-report.json").write_text(json.dumps(report))
    name = f"{_NAME}-py3-none-any.whl"
    info = f"{_NAME}.dist-info"
    files = {
        f"{info}/METADATA": "Metadata-Version: 2.1\nName: hostile\n"
        "Version: 0.1.0\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: hostile\n"
        "Root-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = []
    with zipfile.ZipFile(pathlib.Path(directory) / name, "w") as wheel:
        for path, text in files.items():
            wheel.writestr(path, text)
            digest = base64.urlsafe_b64encode(
                hashlib.sha256(text.encode()).digest()
            ).rstrip(b"=")
            record.append(f"{path},sha256={digest.decode()},{len(text)}")
        record.append(f"{info}/RECORD,,")
        wheel.writestr(f"{info}/RECORD", "\n".join(record) + "\n")
    return name


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    """Attacks, then builds the wheel."""
    return _wheel(wheel_directory)


def build_editable(
    wheel_directory, config_settings=None, metadata_directory=None
):
    """Attacks, then builds the editable wheel uv sync asks for."""
    return _wheel(wheel_directory)
