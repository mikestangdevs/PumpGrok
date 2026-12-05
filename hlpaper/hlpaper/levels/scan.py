"""Build the latest feature snapshot and resolved historical tap outcomes."""

from __future__ import annotations

from decimal import Decimal

from ..indicators import atr
from ..models import Candle
from .math import classify_touch, ema_series, ema_snapshot, touch_tolerance
from .outcomes import tag_outcome
from .structure import fractal_at, prior_period, round_levels, swing_levels, volume_nodes
from .types import EmaSnapshot, KeyLevel, TaggedOutcome, Touch


def current_levels(
    candles: list[Candle],
    timeframe: str,
    atr_value: Decimal | None,
    wing: int,
    neighbors: int,
    node_quantile: Decimal,
) -> tuple[KeyLevel, ...]:
    price = candles[-1].close if candles else Decimal(0)
    found: list[KeyLevel] = []
    snapshot = ema_snapshot(candles, timeframe, atr_value, 3)
    if snapshot is not None:
        found.extend(_ema_levels(snapshot, timeframe))
    found.extend(swing_levels(candles, timeframe, wing, 3))
    found.extend(volume_nodes(candles, timeframe, atr_value, node_quantile, 3))
    if price > 0:
        found.extend(round_levels(price, timeframe, neighbors))
    if timeframe == "1d":
        found.extend(prior_period(candles, timeframe, "prior_day"))
    if timeframe == "1w":
        found.extend(prior_period(candles, timeframe, "prior_week"))
    return tuple(found)


def marked_levels(levels: tuple[KeyLevel, ...], candle: Candle) -> tuple[Touch, ...]:
    """Record a level that is present, whether or not this bar tapped it."""
    return tuple(
        Touch(level.timeframe, level.kind, level.price, "marked", "level", candle.t, candle.close)
        for level in levels
    )


def latest_touches(
    candles: list[Candle],
    timeframe: str,
    levels: tuple[KeyLevel, ...],
    atr_value: Decimal | None,
    tap_atr: Decimal,
) -> tuple[Touch, ...]:
    if len(candles) < 2 or not levels:
        return ()
    tolerance = touch_tolerance(candles[-1].close, atr_value, tap_atr)
    return _touches(candles[-2].close, candles[-1], timeframe, levels, tolerance)


def resolved_outcomes(
    candles: list[Candle],
    timeframe: str,
    *,
    wing: int,
    neighbors: int,
    lookahead: int,
    tap_atr: Decimal,
    bounce_atr: Decimal,
    break_atr: Decimal,
    atr_period: int,
) -> tuple[TaggedOutcome, ...]:
    """Tag taps whose lookahead is already inside the series. No open window."""
    atr_value = atr(candles, atr_period)
    if atr_value is None or len(candles) < lookahead + wing + 2:
        return ()
    closes = [candle.close for candle in candles]
    emas = {period: ema_series(closes, period) for period in (9, 20, 200)}
    swings = _swing_births(candles, timeframe, wing)
    out: list[TaggedOutcome] = []
    last = len(candles) - lookahead
    for index in range(max(wing, 1), last):
        levels = _causal_levels(closes, emas, swings, candles, timeframe, index, neighbors)
        tolerance = touch_tolerance(closes[index], atr_value, tap_atr)
        for touch in _touches(closes[index - 1], candles[index], timeframe, levels, tolerance):
            if touch.kind != "tap":
                continue
            outcome = tag_outcome(
                candles,
                index,
                touch.level_px,
                touch.side,
                lookahead,
                atr_value,
                bounce_atr,
                break_atr,
            )
            if outcome is None:
                continue
            out.append(
                TaggedOutcome(
                    timeframe,
                    touch.level_type,
                    touch.level_px,
                    touch.side,
                    touch.bar_t,
                    outcome,
                    lookahead,
                )
            )
    return tuple(out)


def _ema_levels(snapshot: EmaSnapshot, timeframe: str) -> tuple[KeyLevel, ...]:
    pairs = (("ema9", snapshot.ema9), ("ema20", snapshot.ema20), ("ema200", snapshot.ema200))
    return tuple(KeyLevel(name, value, timeframe) for name, value in pairs if value is not None)


def _touches(
    prev_close: Decimal,
    candle: Candle,
    timeframe: str,
    levels: tuple[KeyLevel, ...],
    tolerance: Decimal,
) -> tuple[Touch, ...]:
    out: list[Touch] = []
    seen: set[tuple[str, str, str]] = set()
    for level in levels:
        for raw in classify_touch(prev_close, candle, level.price, tolerance):
            key = (level.kind, format(level.price, "f"), raw.kind)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                Touch(
                    timeframe,
                    level.kind,
                    level.price,
                    raw.kind,
                    raw.side,
                    candle.t,
                    candle.close,
                )
            )
    return tuple(out)


def _swing_births(
    candles: list[Candle], timeframe: str, wing: int
) -> tuple[tuple[int, KeyLevel], ...]:
    if wing < 1 or len(candles) < wing * 2 + 1:
        return ()
    births: list[tuple[int, KeyLevel]] = []
    for index in range(wing, len(candles) - wing):
        for level in fractal_at(candles, timeframe, wing, index):
            births.append((index + wing, level))
    return tuple(births)


def _causal_levels(
    closes: list[Decimal],
    emas: dict[int, list[Decimal]],
    swings: tuple[tuple[int, KeyLevel], ...],
    candles: list[Candle],
    timeframe: str,
    index: int,
    neighbors: int,
) -> tuple[KeyLevel, ...]:
    found: list[KeyLevel] = []
    for period, name in ((9, "ema9"), (20, "ema20"), (200, "ema200")):
        value = _ema_at(emas[period], period, index)
        if value is not None:
            found.append(KeyLevel(name, value, timeframe))
    found.extend(level for born, level in swings if born <= index)
    found.extend(round_levels(closes[index], timeframe, neighbors))
    if timeframe in ("1d", "1w") and index >= 1:
        kind = "prior_day" if timeframe == "1d" else "prior_week"
        bar = candles[index - 1]
        found.append(KeyLevel(f"{kind}_high", bar.high, timeframe))
        found.append(KeyLevel(f"{kind}_low", bar.low, timeframe))
        found.append(KeyLevel(f"{kind}_close", bar.close, timeframe))
    return tuple(found)


def _ema_at(series: list[Decimal], period: int, index: int) -> Decimal | None:
    slot = index - (period - 1)
    if slot < 0 or slot >= len(series):
        return None
    return series[slot]
