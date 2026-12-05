"""Swings, prior-period prices, volume nodes, round numbers, and book walls."""

from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal

from ..decimals import ZERO
from ..models import Candle, Level
from .types import KeyLevel


def swing_levels(
    candles: list[Candle], timeframe: str, wing: int, keep: int
) -> tuple[KeyLevel, ...]:
    """Confirmed fractal swings. The newest `wing` bars are not yet confirmed."""
    if wing < 1 or len(candles) < wing * 2 + 1:
        return ()
    found: list[KeyLevel] = []
    last = len(candles) - wing
    for index in range(wing, last):
        found.extend(fractal_at(candles, timeframe, wing, index))
    highs = [level for level in found if level.kind == "swing_high"]
    lows = [level for level in found if level.kind == "swing_low"]
    return tuple(highs[-keep:] + lows[-keep:])


def fractal_at(
    candles: list[Candle], timeframe: str, wing: int, index: int
) -> tuple[KeyLevel, ...]:
    center = candles[index]
    others = [bar for bar in candles[index - wing : index + wing + 1] if bar.t != center.t]
    out: list[KeyLevel] = []
    if others and all(center.high > bar.high for bar in others):
        out.append(KeyLevel("swing_high", center.high, timeframe))
    if others and all(center.low < bar.low for bar in others):
        out.append(KeyLevel("swing_low", center.low, timeframe))
    return tuple(out)


def prior_period(candles: list[Candle], timeframe: str, kind: str) -> tuple[KeyLevel, ...]:
    """High, low, and close of the last completed bar. The final bar is the one in progress."""
    if len(candles) < 2:
        return ()
    bar = candles[-2]
    return (
        KeyLevel(f"{kind}_high", bar.high, timeframe),
        KeyLevel(f"{kind}_low", bar.low, timeframe),
        KeyLevel(f"{kind}_close", bar.close, timeframe),
    )


def volume_nodes(
    candles: list[Candle],
    timeframe: str,
    atr_value: Decimal | None,
    quantile: Decimal,
    keep: int,
) -> tuple[KeyLevel, ...]:
    if len(candles) < 5:
        return ()
    width = _bin_width(candles[-1].close, atr_value)
    if width <= 0:
        return ()
    bins: dict[int, Decimal] = {}
    for candle in candles:
        typical = (candle.high + candle.low + candle.close) / Decimal(3)
        slot = int((typical / width).to_integral_value(rounding=ROUND_FLOOR))
        bins[slot] = bins.get(slot, ZERO) + candle.volume
    if not bins:
        return ()
    cutoff = _quantile(list(bins.values()), quantile)
    ranked = sorted(bins, key=lambda slot: bins[slot], reverse=True)
    chosen = [slot for slot in ranked if bins[slot] >= cutoff][:keep]
    nodes = [(Decimal(slot) + Decimal("0.5")) * width for slot in chosen]
    return tuple(KeyLevel("hvn", price, timeframe) for price in nodes)


def _bin_width(price: Decimal, atr_value: Decimal | None) -> Decimal:
    if atr_value is not None and atr_value > 0:
        return atr_value
    return abs(price) * Decimal("0.005")


def _quantile(values: list[Decimal], quantile: Decimal) -> Decimal:
    ordered = sorted(values)
    if not ordered:
        return ZERO
    index = int((Decimal(len(ordered) - 1) * quantile).to_integral_value(rounding=ROUND_FLOOR))
    return ordered[index]


def round_steps(price: Decimal) -> tuple[Decimal, Decimal]:
    """Fine and coarse round grids from the price magnitude.

    A price in the thousands uses 50 and 100. ETH 1500, 1550, and 2550 sit on
    that grid. Each decade lower shrinks the steps by ten.
    """
    if price <= 0:
        raise ValueError("price")
    exponent = int(price.log10().to_integral_value(rounding=ROUND_FLOOR))
    magnitude = Decimal(10) ** exponent
    return magnitude / Decimal(20), magnitude / Decimal(10)


def round_levels(price: Decimal, timeframe: str, neighbors: int) -> tuple[KeyLevel, ...]:
    if price <= 0 or neighbors < 1:
        return ()
    fine, coarse = round_steps(price)
    found: list[KeyLevel] = []
    found.extend(_grid(price, fine, neighbors, "round_fine", timeframe))
    found.extend(_grid(price, coarse, neighbors, "round_coarse", timeframe))
    return tuple(found)


def _grid(
    price: Decimal,
    step: Decimal,
    neighbors: int,
    kind: str,
    timeframe: str,
) -> tuple[KeyLevel, ...]:
    base = (price / step).to_integral_value(rounding=ROUND_FLOOR) * step
    out: list[KeyLevel] = []
    for offset in range(-neighbors, neighbors + 1):
        level = base + step * Decimal(offset)
        if level > 0:
            out.append(KeyLevel(kind, level, timeframe))
    return tuple(out)


def depth_walls(
    levels: tuple[Level, ...], multiple: Decimal, timeframe: str
) -> tuple[KeyLevel, ...]:
    if len(levels) < 3 or multiple <= 0:
        return ()
    sizes = sorted(level.sz for level in levels)
    median = sizes[len(sizes) // 2]
    if median <= 0:
        return ()
    return tuple(
        KeyLevel("book_wall", level.px, timeframe)
        for level in levels
        if level.sz >= median * multiple
    )
