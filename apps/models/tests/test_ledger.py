"""Tests of the ledger: what a placement holds for a grant."""

from app import ledger


def test_below_its_want_it_holds_the_larger_of_two_in_ram() -> None:
    gpu = ledger.Placement("cuda:0", ledger.Need(10_000, 2560, 2560, 600))

    assert ledger.needs(gpu, 10_000) == {"cuda:0": 10_000, "cpu": 2560}
    assert ledger.needs(gpu, 9000) == {"cuda:0": 9000, "cpu": 2560}
    assert ledger.needs(gpu, 2560) == {"cuda:0": 2560, "cpu": 8040}


def test_ram_follows_the_share_of_the_shortfall_its_engine_copies() -> None:
    def ram(spill: float) -> int:
        need = ledger.Need(10_000, 2560, 2560, 600, spill=spill)
        return ledger.needs(ledger.Placement("cuda:0", need), 2560)["cpu"]

    # 7,440 MiB of its want is left out of the grant.
    assert ram(1.0) == 600 + 7440
    assert ram(0.5) == 600 + 3720
    assert ram(0.0) == 2560
