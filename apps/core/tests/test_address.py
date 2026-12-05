"""Tests of `python -m app.address`, which `./bloom up` prints."""

import httpx
import pytest

from app import address
from tests import conftest


def test_before_setup_the_address_is_the_setup_page(
    capsys: pytest.CaptureFixture[str],
) -> None:
    status = address.main(["address", "http://192.168.1.20:4100/"])

    out = capsys.readouterr().out
    assert status == 0
    assert out.endswith("Open Bloom: http://192.168.1.20:4100/setup\n")
    assert "█" in out


def test_after_setup_the_address_is_the_dashboard(
    client: httpx.Client, capsys: pytest.CaptureFixture[str]
) -> None:
    conftest.sign_up_admin(client)

    address.main(["address", "https://bloom.example.com"])

    assert capsys.readouterr().out.endswith(
        "Open Bloom: https://bloom.example.com\n"
    )
