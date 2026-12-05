"""Tag a tap as pump (bounce) or dump (break) after a fixed bar lookahead."""

from __future__ import annotations

from decimal import Decimal

from ..models import Candle


def tag_outcome(
    candles: list[Candle],
    tap_index: int,
    level: Decimal,
    side: str,
    lookahead: int,
    atr_value: Decimal,
    bounce_atr: Decimal,
    break_atr: Decimal,
) -> str | None:
    """Return pump, dump, chop, or None when the lookahead window is still open.

    Support: pump is a move up by `bounce_atr` before a close breaks below.
    Resistance is the mirror. The first event in the window wins.
    """
    if lookahead < 1 or atr_value <= 0 or tap_index < 0:
        return None
    end = tap_index + 1 + lookahead
    if end > len(candles):
        return None
    bounce = atr_value * bounce_atr
    breach = atr_value * break_atr
    for candle in candles[tap_index + 1 : end]:
        hit = _first(candle, level, side, bounce, breach)
        if hit is not None:
            return hit
    return "chop"


def _first(
    candle: Candle,
    level: Decimal,
    side: str,
    bounce: Decimal,
    breach: Decimal,
) -> str | None:
    if side == "support":
        if candle.close <= level - breach:
            return "dump"
        if candle.high >= level + bounce:
            return "pump"
        return None
    if candle.close >= level + breach:
        return "dump"
    if candle.low <= level - bounce:
        return "pump"
    return None
