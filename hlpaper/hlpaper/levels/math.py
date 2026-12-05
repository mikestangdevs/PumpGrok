"""EMA distances, stack, slope, and tap / reclaim / reject labels."""

from __future__ import annotations

from decimal import Decimal

from ..decimals import ZERO
from ..models import Candle
from .types import EmaSnapshot, Touch

EMA_PERIODS = (9, 20, 200)


def ema_series(values: list[Decimal], period: int) -> list[Decimal]:
    """EMA aligned to the end of `values`. Empty when there is no seed."""
    if period < 1 or len(values) < period:
        return []
    seed = sum(values[:period], ZERO) / Decimal(period)
    alpha = Decimal(2) / Decimal(period + 1)
    decay = Decimal(1) - alpha
    acc = seed
    out = [seed]
    for value in values[period:]:
        acc = value * alpha + acc * decay
        out.append(acc)
    return out


def _slope(series: list[Decimal], lag: int) -> Decimal | None:
    if lag < 1 or len(series) <= lag:
        return None
    base = series[-1 - lag]
    if base == 0:
        return None
    return (series[-1] - base) / base


def _dist_pct(price: Decimal, level: Decimal | None) -> Decimal | None:
    if level is None or level == 0:
        return None
    return (price - level) / level * Decimal(100)


def _dist_atr(price: Decimal, level: Decimal | None, atr_value: Decimal | None) -> Decimal | None:
    if level is None or atr_value is None or atr_value <= 0:
        return None
    return (price - level) / atr_value


def stack_order(ema9: Decimal | None, ema20: Decimal | None, ema200: Decimal | None) -> str:
    if ema9 is None or ema20 is None or ema200 is None:
        return "unready"
    if ema9 > ema20 > ema200:
        return "bull"
    if ema9 < ema20 < ema200:
        return "bear"
    return "mixed"


def ema_snapshot(
    candles: list[Candle],
    timeframe: str,
    atr_value: Decimal | None,
    slope_bars: int,
) -> EmaSnapshot | None:
    if not candles:
        return None
    closes = [candle.close for candle in candles]
    price = closes[-1]
    series = {period: ema_series(closes, period) for period in EMA_PERIODS}
    ema9 = series[9][-1] if series[9] else None
    ema20 = series[20][-1] if series[20] else None
    ema200 = series[200][-1] if series[200] else None
    return EmaSnapshot(
        timeframe=timeframe,
        price=price,
        atr=atr_value,
        ema9=ema9,
        ema20=ema20,
        ema200=ema200,
        dist9_pct=_dist_pct(price, ema9),
        dist20_pct=_dist_pct(price, ema20),
        dist200_pct=_dist_pct(price, ema200),
        dist9_atr=_dist_atr(price, ema9, atr_value),
        dist20_atr=_dist_atr(price, ema20, atr_value),
        dist200_atr=_dist_atr(price, ema200, atr_value),
        stack=stack_order(ema9, ema20, ema200),
        slope9=_slope(series[9], slope_bars),
        slope20=_slope(series[20], slope_bars),
        slope200=_slope(series[200], slope_bars),
    )


def touch_tolerance(price: Decimal, atr_value: Decimal | None, tap_atr: Decimal) -> Decimal:
    if atr_value is not None and atr_value > 0:
        return atr_value * tap_atr
    return abs(price) * Decimal("0.001")


def _side(prev_close: Decimal, level: Decimal) -> str:
    if prev_close >= level:
        return "support"
    return "resistance"


def classify_touch(
    prev_close: Decimal,
    candle: Candle,
    level: Decimal,
    tolerance: Decimal,
) -> tuple[Touch, ...]:
    """Tap, reclaim, and reject labels for one bar against one price."""
    if candle.low > level + tolerance or candle.high < level - tolerance:
        return ()
    labels: list[tuple[str, str]] = [("tap", _side(prev_close, level))]
    crossed_up = prev_close < level and candle.close > level
    crossed_down = prev_close > level and candle.close < level
    if crossed_up:
        labels.append(("reclaim", "support"))
    elif crossed_down:
        labels.append(("reclaim", "resistance"))
    elif prev_close >= level and candle.low <= level + tolerance and candle.close > level:
        labels.append(("reject", "support"))
    elif prev_close <= level and candle.high >= level - tolerance and candle.close < level:
        labels.append(("reject", "resistance"))
    return tuple(Touch("", "", level, kind, side, candle.t, candle.close) for kind, side in labels)
