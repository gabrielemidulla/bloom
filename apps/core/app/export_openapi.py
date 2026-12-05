"""Writes the OpenAPI schema of the API to `apps/backend/openapi.json`.

The app is only imported, never started. The frontend generates its typed
client from the file. Run `make api` at the root, or just this step:

    uv run python -m app.export_openapi
"""

import json
import pathlib

from app import main as app_main

_OUTPUT_PATH = pathlib.Path(__file__).resolve().parents[1] / "openapi.json"


def main() -> None:
    """Exports the schema, formatted so that its diffs are readable."""
    schema = json.dumps(app_main.app.openapi(), indent=2, ensure_ascii=False)
    _OUTPUT_PATH.write_text(schema + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
