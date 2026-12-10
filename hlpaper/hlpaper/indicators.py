"""EMA, ATR, range location, and the quiet-volume check on 1h candles."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from .decimals import ZERO
from .models import Candle


def ema(values: list[Decimal], period: int) -> Decimal | None:
    if period < 1 or len(values) < period:
        return None
    seed = sum(values[:period], ZERO) / Decimal(period)
    alpha = Decimal(2) / Decimal(period + 1)
    decay = Decimal(1) - alpha
    acc = seed
    for value in values[period:]:
        acc = value * alpha + acc * decay
    return acc


def closed_candles(candles: list[Candle], now_ms: int, interval_ms: int) -> list[Candle]:
    """Drop the bar that has not closed yet.

    Venue snapshots include the forming bar. Its close is the live price, so an
    EMA cross flips minute to minute until the bar completes. `t` is the open
    time; the bar closes at `t + interval_ms`.
    """
    if interval_ms <= 0 or not candles:
        return candles
    if now_ms < candles[-1].t + interval_ms:
        return candles[:-1]
    return candles


def trends_agree(trend_a: str, trend_b: str) -> int:
    """1 when both clocks are the same directional trend, else 0."""
    if trend_a in ("long", "short") and trend_a == trend_b:
        return 1
    return 0


def trend_bias(closes: list[Decimal], fast: int, slow: int) -> str:
    fast_ema = ema(closes, fast)
    slow_ema = ema(closes, slow)
    if fast_ema is None or slow_ema is None or not closes:
        return "unready"
    last = closes[-1]
    if fast_ema > slow_ema and last > fast_ema:
        return "long"
    if fast_ema < slow_ema and last < fast_ema:
        return "short"
    return "flat"


def atr(candles: list[Candle], period: int) -> Decimal | None:
    """Wilder ATR on candle highs, lows, and previous closes."""
    if period < 1 or len(candles) < period + 1:
        return None
    true_ranges: list[Decimal] = []
    for index in range(1, len(candles)):
        high = candles[index].high
        low = candles[index].low
        prev = candles[index - 1].close
        span = high - low
        up = abs(high - prev)
        down = abs(low - prev)
        true_ranges.append(max(span, up, down))
    acc = sum(true_ranges[:period], ZERO) / Decimal(period)
    for true_range in true_ranges[period:]:
        acc = (acc * Decimal(period - 1) + true_range) / Decimal(period)
    return acc


def range_position(candles: list[Candle], bars: int) -> Decimal | None:
    if bars < 1 or len(candles) < bars:
        return None
    window = candles[-bars:]
    low = min(candle.low for candle in window)
    high = max(candle.high for candle in window)
    if high == low:
        return Decimal("0.5")
    return (window[-1].close - low) / (high - low)


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    count = len(ordered)
    mid = count // 2
    if count % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / Decimal(2)


def _day(candle: Candle) -> str:
    return datetime.fromtimestamp(candle.t / 1000, tz=UTC).strftime("%Y-%m-%d")


def is_quiet(candles: list[Candle], ratio: Decimal) -> bool:
    """True when the last 24h base volume is below `ratio` times the median prior day."""
    if len(candles) < 24 * 4 or ratio <= 0:
        return False
    last_24 = sum((candle.volume for candle in candles[-24:]), ZERO)
    buckets: dict[str, Decimal] = {}
    order: list[str] = []
    for candle in candles[:-24]:
        day = _day(candle)
        if day not in buckets:
            order.append(day)
            buckets[day] = ZERO
        buckets[day] += candle.volume
    if len(order) < 3:
        return False
    baseline = _median([buckets[day] for day in order])
    if baseline <= 0:
        return False
    return last_24 < ratio * baseline
