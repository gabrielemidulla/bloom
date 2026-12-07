"""Tests of the ledger: what a placement holds for a grant."""

from app import ledger


def test_below_its_want_ram_falls_on_a_line_from_the_least() -> None:
    gpu = ledger.Placement("cuda:0", ledger.Need(10_000, 2560, 2560, 8040))

    assert ledger.needs(gpu, 10_000) == {"cuda:0": 10_000, "cpu": 2560}
    # Not 1 MiB of RAM freed per MiB granted: measured, it frees less.
    assert ledger.needs(gpu, 6280) == {"cuda:0": 6280, "cpu": 5300}
    assert ledger.needs(gpu, 2560) == {"cuda:0": 2560, "cpu": 8040}


def test_without_a_measured_least_what_the_grant_leaves_out_is_in_ram() -> (
    None
):
    gpu = ledger.Placement("cuda:0", ledger.Need(10_000, 4000, 1000))

    assert ledger.needs(gpu, 10_000) == {"cuda:0": 10_000, "cpu": 1000}
    assert ledger.needs(gpu, 7000) == {"cuda:0": 7000, "cpu": 4000}
