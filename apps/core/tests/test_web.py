"""Tests of serving the dashboard and the module UI SDK."""

import httpx
import pytest

from tests import conftest


@pytest.fixture
def built() -> None:
    """Writes a tiny built dashboard and SDK where core expects them."""
    web = conftest.DATA_DIR / "web"
    (web / "assets").mkdir(parents=True, exist_ok=True)
    (web / "index.html").write_text("<!doctype html><title>Bloom</title>")
    (web / "assets" / "app.js").write_text("console.log('bloom');")
    sdk = conftest.DATA_DIR / "sdk-js"
    sdk.mkdir(exist_ok=True)
    (sdk / "bloom.js").write_text("export function connect() {}")


@pytest.mark.usefixtures("built")
def test_dashboard_files_and_client_routes(client: httpx.Client) -> None:
    asset = client.get("/assets/app.js")
    route = client.get("/m/images/somewhere")
    escape = client.get("/..%2F..%2Fetc%2Fpasswd")

    assert asset.text == "console.log('bloom');"
    assert route.text.startswith("<!doctype html>")
    assert escape.text.startswith("<!doctype html>")


@pytest.mark.usefixtures("built")
def test_api_paths_never_get_the_dashboard(client: httpx.Client) -> None:
    response = client.get("/api/v2/whatever")

    assert response.status_code == httpx.codes.NOT_FOUND
    assert response.json()["code"] == "not_found"


@pytest.mark.usefixtures("built")
def test_sdk_is_served_to_sandboxed_pages(client: httpx.Client) -> None:
    script = client.get("/sdk/v1/bloom.js")
    missing = client.get("/sdk/v1/nope.js")

    assert script.text.startswith("export function connect")
    assert script.headers["access-control-allow-origin"] == "*"
    assert missing.status_code == httpx.codes.NOT_FOUND


def test_healthz(client: httpx.Client) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
