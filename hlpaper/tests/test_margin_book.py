"""Maintenance margin, liquidation price, and book-walk fills."""

from __future__ import annotations

from decimal import Decimal

from hlpaper.book import walk_book
from hlpaper.margin import deductions, liquidation_price, maintenance_rate
from hlpaper.models import Level, Tier

ZERO = Decimal(0)


def test_tier0_rate_matches_half_of_max_initial_margin() -> None:
    assert maintenance_rate(40) == Decimal(1) / Decimal(80)
    assert maintenance_rate(20) == Decimal("0.025")
    assert maintenance_rate(3) == Decimal(1) / Decimal(6)


def test_deduction_is_continuous_at_the_boundary() -> None:
    tiers = (Tier(ZERO, 40), Tier(Decimal("150000000"), 20))
    ded = deductions(tiers)
    assert ded[0] == ZERO
    bound = Decimal("150000000")
    assert ded[1] == bound * (Decimal("0.025") - Decimal("0.0125"))
    low = bound * Decimal("0.0125") - ded[0]
    high = bound * Decimal("0.025") - ded[1]
    assert low == high


def test_isolated_liq_price_matches_the_closed_form() -> None:
    tiers = (Tier(ZERO, 40),)
    price = Decimal("100")
    qty = Decimal(1)
    margin = Decimal(10)
    rate = Decimal(1) / Decimal(80)
    long_px = liquidation_price(1, price, qty, margin, tiers)
    short_px = liquidation_price(-1, price, qty, margin, tiers)
    assert long_px == price * (1 - Decimal(1) / 10) / (1 - rate)
    assert short_px == price * (1 + Decimal(1) / 10) / (1 + rate)


def test_kbonk_10x_liq_is_about_0_00177_from_entry() -> None:
    """10x on a 10x tier. Entry 0.001868 -> liq = entry * 18/19, about 0.00177."""
    tiers = (Tier(ZERO, 10), Tier(Decimal("20000000"), 5))
    entry = Decimal("0.001868")
    qty = Decimal("100000")
    margin = entry * qty / Decimal(10)
    liq = liquidation_price(1, entry, qty, margin, tiers)
    assert abs(liq - Decimal("0.00177")) < Decimal("0.00001")
    # Liq distance / 2.1 is the stop distance the example compares against.
    assert (entry - liq) / Decimal("2.1") > 0
    drifted = liquidation_price(1, entry * Decimal("1.2"), qty, margin, tiers)
    assert drifted != liq


def test_walk_is_vwap_of_the_book() -> None:
    asks = (
        Level(Decimal("100"), Decimal(1)),
        Level(Decimal("102"), Decimal(1)),
    )
    walked = walk_book(
        asks,
        Decimal(2),
        Decimal("100"),
        Decimal(300),
        Decimal(1),
        force=False,
    )
    assert walked is not None
    assert walked.vwap == Decimal(101)
    assert walked.vwap != Decimal(99)


def test_walk_rejects_a_thin_book_inside_the_slip_cap() -> None:
    asks = (Level(Decimal("100"), Decimal(1)),)
    walked = walk_book(asks, Decimal(2), Decimal("100"), Decimal(10), Decimal("0.8"), force=False)
    assert walked is None


def test_force_prices_the_remainder_at_the_worst_shown_level() -> None:
    asks = (Level(Decimal("100"), Decimal(1)),)
    walked = walk_book(asks, Decimal(2), Decimal("100"), Decimal(10), Decimal(1), force=True)
    assert walked is not None
    assert walked.qty == Decimal(2)
    assert walked.vwap == Decimal(100)
    assert walked.remainder == Decimal(1)
