"""Slot turnover: stale holds, flat replacement, and the per-side cap."""

from __future__ import annotations

from decimal import Decimal

from hlpaper.models import Position
from hlpaper.portfolio import choose_release, is_stale, slot_block_reason, trail_armed

HOLD = 48 * 3_600_000


def _pos(coin: str, side: int, opened_ms: int, entry: str = "100") -> Position:
    return Position(
        coin=coin,
        side=side,
        qty=Decimal(1),
        entry=Decimal(entry),
        stop=Decimal(90) if side == 1 else Decimal(110),
        liq=Decimal(80) if side == 1 else Decimal(130),
        leverage=3,
        isolated_margin=Decimal(10),
        initial_margin=Decimal(10),
        fees=Decimal(0),
        funding=Decimal(0),
        opened_ts="",
        opened_ms=opened_ms,
        last_funding_hour=0,
        config_version="v",
        config_hash="h",
    )


def test_stale_is_flat_or_underwater_after_the_hold() -> None:
    pos = _pos("BTC", 1, 0)
    assert is_stale(pos, "flat", Decimal(110), HOLD - 1, HOLD) is False
    assert is_stale(pos, "flat", Decimal(110), HOLD, HOLD) is True
    assert is_stale(pos, "long", Decimal(90), HOLD, HOLD) is True
    assert is_stale(pos, "long", Decimal(110), HOLD, HOLD) is False
    assert is_stale(pos, "long", Decimal(90), HOLD, 0) is False


def test_side_cap_blocks_a_second_long_and_leaves_the_short_slot() -> None:
    positions = {"XRP": _pos("XRP", 1, 0)}
    assert slot_block_reason(positions, 1, 2, 1) == "side_cap"
    assert slot_block_reason(positions, -1, 2, 1) == ""
    assert slot_block_reason(positions, 1, 2, 0) == ""


def test_flat_replacement_beats_rotating_a_winner() -> None:
    positions = {"XRP": _pos("XRP", 1, 0), "HYPE": _pos("HYPE", 1, 5_000)}
    trends = {"XRP": "flat", "HYPE": "long"}
    chosen = choose_release(
        positions,
        trends,
        HOLD + 5_000,
        -1,
        max_open=2,
        max_per_side=1,
        max_hold_ms=HOLD,
        replace_flat=True,
    )
    assert chosen == ("XRP", "replace")


def test_same_side_replace_can_be_blocked() -> None:
    positions = {"XRP": _pos("XRP", -1, 0), "HYPE": _pos("HYPE", -1, 5_000)}
    trends = {"XRP": "flat", "HYPE": "flat"}
    kwargs = {
        "max_open": 2,
        "max_per_side": 1,
        "max_hold_ms": HOLD,
        "replace_flat": True,
    }
    assert choose_release(positions, trends, HOLD, -1, **kwargs) == ("XRP", "replace")
    blocked = choose_release(positions, trends, HOLD, -1, allow_same_side_replace=False, **kwargs)
    assert blocked is None
    flipped = choose_release(positions, trends, HOLD, 1, allow_same_side_replace=False, **kwargs)
    assert flipped == ("XRP", "replace")


def test_rotate_frees_the_oldest_same_side_book_after_max_hold() -> None:
    positions = {"XRP": _pos("XRP", 1, 0), "HYPE": _pos("HYPE", 1, 5_000)}
    trends = {"XRP": "long", "HYPE": "long"}
    kwargs = {
        "max_open": 2,
        "max_per_side": 1,
        "max_hold_ms": HOLD,
        "replace_flat": True,
    }
    assert choose_release(positions, trends, HOLD, -1, **kwargs) == ("XRP", "rotate")
    assert choose_release(positions, trends, HOLD - 1, -1, **kwargs) is None
    assert slot_block_reason(positions, -1, 2, 1) == "max_positions"


def test_trail_waits_for_the_arm_and_then_only_tightens() -> None:
    pos = _pos("FARTCOIN", -1, 0, "100")
    assert trail_armed(pos, Decimal(99), Decimal(2), Decimal(1)) is False
    assert trail_armed(pos, Decimal(97), Decimal(2), Decimal(1)) is True
    assert trail_armed(pos, Decimal(100), Decimal(2), Decimal(0)) is True
