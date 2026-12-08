"""Distances, the 25-mod-50 control, and higher-timeframe EMA confluence.

A 2026-12-05 candle study found no bounce edge in EMA taps or in 50/100
round levels versus these controls. The numbers are logged so a later test
can be compared with the same baseline. They are not entry signals.
"""

from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal

from ..models import Candle
from .math import ema_snapshot

# Higher timeframe used for the 0.3% confluence check, matching the study.
HIGHER = {
    "1m": ("15m", "1h"),
    "5m": ("1h", "4h"),
    "15m": ("4h", "1d"),
    "30m": ("4h", "1d"),
    "1h": ("4h", "1d"),
    "4h": ("1d", "1w"),
    "1d": ("1w",),
    "1w": (),
}
CONFLUENCE_PCT = Decimal("0.003")


def magnitude(price: Decimal) -> Decimal:
    if price <= 0:
        raise ValueError("price")
    exponent = int(price.log10().to_integral_value(rounding=ROUND_FLOOR))
    return Decimal(10) ** exponent


def nearest_grid(price: Decimal, step: Decimal, offset: Decimal) -> Decimal:
    """Closest price on `offset + k * step`."""
    if step <= 0:
        raise ValueError("step")
    base = ((price - offset) / step).to_integral_value(rounding=ROUND_FLOOR)
    low = offset + base * step
    high = low + step
    if abs(price - low) <= abs(price - high):
        return low
    return high


def round_anchors(price: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """Nearest 50-grid, 100-grid, and 25-mod-50 control.

    With M = 10^floor(log10 price), the 100s are multiples of M/10, the 50s
    are multiples of M/20, and the control sits on the M/40 offset (class 1
    in the study: 25 mod 50 when the decade is 1000).
    """
    span = magnitude(price)
    hundred = span / Decimal(10)
    fifty = span / Decimal(20)
    control_offset = span / Decimal(40)
    return (
        nearest_grid(price, fifty, Decimal(0)),
        nearest_grid(price, hundred, Decimal(0)),
        nearest_grid(price, hundred, control_offset),
    )


def atr_distance(price: Decimal, level: Decimal, atr_value: Decimal | None) -> Decimal | None:
    if atr_value is None or atr_value <= 0:
        return None
    return abs(price - level) / atr_value


def prior_touch_count(candles: list[Candle], level: Decimal, lookback: int) -> int:
    """Bars before the last one whose range reached `level`."""
    if lookback < 1 or len(candles) < 2:
        return 0
    window = candles[max(0, len(candles) - 1 - lookback) : -1]
    return sum(1 for candle in window if candle.low <= level <= candle.high)


def ema200_side(price: Decimal, ema200: Decimal | None) -> str:
    if ema200 is None:
        return "unset"
    if price > ema200:
        return "above"
    if price < ema200:
        return "below"
    return "on"


def fee_over_atr(price: Decimal, atr_value: Decimal | None, taker_rate: Decimal) -> Decimal | None:
    """Round-trip taker fee divided by one ATR, as a fraction of that move."""
    if atr_value is None or atr_value <= 0 or price <= 0:
        return None
    return (taker_rate * 2) * price / atr_value


def higher_ema_confluence(
    level: Decimal,
    emas: tuple[Decimal, ...],
    band: Decimal = CONFLUENCE_PCT,
) -> tuple[int, Decimal | None]:
    """How many higher-timeframe EMAs sit within `band` of `level`, and the closest distance."""
    if level == 0:
        return 0, None
    closest: Decimal | None = None
    count = 0
    for value in emas:
        distance = abs(value - level) / abs(level)
        if closest is None or distance < closest:
            closest = distance
        if distance <= band:
            count += 1
    return count, closest


def emas_for(candles: list[Candle], slope_bars: int) -> tuple[Decimal, ...]:
    snapshot = ema_snapshot(candles, "", None, slope_bars)
    if snapshot is None:
        return ()
    values = (snapshot.ema9, snapshot.ema20, snapshot.ema200)
    return tuple(value for value in values if value is not None)


def into_level(
    *,
    enabled: bool,
    side: int,
    entry: Decimal,
    atr_value: Decimal | None,
    levels: tuple[Decimal, ...],
    max_atr: Decimal,
) -> bool:
    """True when a long is about to buy into a level just above, or a short into one just below.

    This is a skip, not an entry. It stays off unless `block_into_level` is set.
    """
    if not enabled or atr_value is None or atr_value <= 0 or max_atr <= 0:
        return False
    band = atr_value * max_atr
    for level in levels:
        if side == 1 and entry < level <= entry + band:
            return True
        if side == -1 and entry - band <= level < entry:
            return True
    return False
