"""Tests of the ledger: what a placement holds for a grant."""

from app import ledger


def test_below_its_want_it_holds_the_larger_of_two_in_ram() -> None:
    gpu = ledger.Placement("cuda:0", ledger.Need(10_000, 2560, 2560, 600))

    assert ledger.needs(gpu, 10_000) == {"cuda:0": 10_000, "cpu": 2560}
    assert ledger.needs(gpu, 9000) == {"cuda:0": 9000, "cpu": 2560}
    assert ledger.needs(gpu, 2560) == {"cuda:0": 2560, "cpu": 8040}
