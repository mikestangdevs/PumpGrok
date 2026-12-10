"""Regime, quiet, crowding, and range filters. Whale state is not an input."""

from __future__ import annotations

from decimal import Decimal

from .config import Settings
from .indicators import atr, closed_candles, is_quiet, range_position, trend_bias
from .models import Assessment, Candle


def crowded_side(
    funding: Decimal,
    open_interest: Decimal,
    previous_oi: Decimal | None,
    extreme: Decimal,
    oi_rise: Decimal,
) -> str:
    """Return the side that is crowded, or an empty string.

    A side is crowded when hourly funding is past `extreme` and open interest
    is building. With no prior open interest, extreme funding alone blocks
    that side. Falling open interest does not block.
    """
    building = previous_oi is None or (
        previous_oi > 0 and (open_interest - previous_oi) / previous_oi >= oi_rise
    )
    if not building:
        return ""
    if funding >= extreme:
        return "long"
    if funding <= -extreme:
        return "short"
    return ""


def _extended(trend: str, range_pos: Decimal | None, block: Decimal) -> str:
    if range_pos is None:
        return ""
    if trend == "long" and range_pos > Decimal(1) - block:
        return "long"
    if trend == "short" and range_pos < block:
        return "short"
    return ""


def assess(
    candles: list[Candle],
    funding: Decimal,
    open_interest: Decimal,
    previous_oi: Decimal | None,
    freeze: bool,
    cfg: Settings,
    *,
    now_ms: int | None = None,
    bar_ms: int = 3_600_000,
) -> Assessment:
    # Trend uses closed bars only. The forming bar's close is the live price
    # and flips EMA crosses minute to minute. ATR, range, and quiet still see
    # the live bar; they do not force a regime exit.
    trend_rows = candles if now_ms is None else closed_candles(candles, now_ms, bar_ms)
    closes = [candle.close for candle in trend_rows]
    trend = trend_bias(closes, cfg.ema_fast, cfg.ema_slow)
    atr_value = atr(candles, cfg.atr_period)
    bars = cfg.range_days * 24
    range_pos = range_position(candles, bars)
    extended = _extended(trend, range_pos, cfg.range_block_fraction)
    quiet = is_quiet(candles, cfg.quiet_volume_ratio)
    crowded = crowded_side(
        funding,
        open_interest,
        previous_oi,
        cfg.funding_extreme_hourly,
        cfg.oi_rise_fraction,
    )
    reasons: list[str] = []
    if trend == "unready" or len(candles) < bars:
        reasons.append("unready")
    if atr_value is None:
        reasons.append("atr_unready")
    if quiet:
        reasons.append("quiet")
    if crowded:
        reasons.append("crowded_" + crowded)
    if extended:
        reasons.append("range_" + ("high" if extended == "long" else "low"))
    if freeze:
        reasons.append("liq_freeze")
    blocked = (
        trend not in ("long", "short")
        or len(candles) < bars
        or atr_value is None
        or quiet
        or crowded == trend
        or extended == trend
        or freeze
    )
    entry = "flat" if blocked else trend
    return Assessment(
        trend=trend if len(candles) >= bars or trend == "unready" else "unready",
        entry=entry,
        quiet=quiet,
        crowded=crowded,
        extended=extended,
        atr=atr_value,
        range_pos=range_pos,
        reasons=tuple(reasons),
    )
