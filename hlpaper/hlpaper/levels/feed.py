"""Candle cache for the eight level timeframes. Higher timeframes refresh rarely."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..models import Candle

TIMEFRAMES = ("1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w")

INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
}

# 1m tracks the clock. 4h, 1d, and 1w stay cached between their own bars.
REFRESH_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 21_600_000,
    "1w": 86_400_000,
}


@dataclass
class LevelCache:
    candles: dict[tuple[str, str], list[Candle]] = field(default_factory=dict)
    fetched_ms: dict[tuple[str, str], int] = field(default_factory=dict)
    backfilled: set[tuple[str, str]] = field(default_factory=set)
    latest_levels: dict[str, tuple[object, ...]] = field(default_factory=dict)


def due_fetches(
    cache: LevelCache,
    coins: tuple[str, ...],
    now_ms: int,
    budget: int,
) -> tuple[tuple[str, str], ...]:
    """Never-fetched series first, longest timeframe first, then the most overdue."""
    if budget < 1:
        return ()
    ranked: list[tuple[tuple[int, int, str], tuple[str, str]]] = []
    for coin in coins:
        for timeframe in TIMEFRAMES:
            rank = _rank(cache, coin, timeframe, now_ms)
            if rank is not None:
                ranked.append((rank, (coin, timeframe)))
    ranked.sort(key=lambda item: item[0])
    return tuple(pair for _rank_key, pair in ranked[:budget])


def _rank(
    cache: LevelCache,
    coin: str,
    timeframe: str,
    now_ms: int,
) -> tuple[int, int, str] | None:
    last = cache.fetched_ms.get((coin, timeframe))
    if last is None:
        return (0, -INTERVAL_MS[timeframe], coin)
    overdue = now_ms - last - REFRESH_MS[timeframe]
    if overdue < 0:
        return None
    return (1, -overdue, coin)


def merge_candles(existing: list[Candle], fresh: list[Candle], keep: int) -> list[Candle]:
    by_t = {candle.t: candle for candle in existing}
    for candle in fresh:
        by_t[candle.t] = candle
    ordered = [by_t[key] for key in sorted(by_t)]
    if keep > 0:
        return ordered[-keep:]
    return ordered


def note_series(
    cache: LevelCache,
    coin: str,
    timeframe: str,
    candles: list[Candle],
    now_ms: int,
) -> None:
    cache.candles[(coin, timeframe)] = candles
    cache.fetched_ms[(coin, timeframe)] = now_ms
