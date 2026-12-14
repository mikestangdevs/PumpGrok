"""Entry, exit, funding, and adverse-excursion math for hypothetical shorts.

Entry is the open of the next 15-minute candle after the alert. A timestamp
that lands on a boundary still uses the following candle, so the fill cannot
see the candle that was already in progress.
"""

from __future__ import annotations

from datetime import UTC, datetime

Q_MS = 900_000
HOUR_MS = 3_600_000
HOLD_BARS: dict[str, int] = {"4h": 16, "24h": 96}


def parse_ms(ts: str) -> int:
    stamp = datetime.fromisoformat(ts)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return int(stamp.timestamp() * 1000)


def utc_day(ts: str) -> str:
    stamp = datetime.fromisoformat(ts)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC).date().isoformat()


def entry_open_ms(alert_ms: int) -> int:
    """Open time of the first 15m candle strictly after the alert."""
    return (alert_ms // Q_MS + 1) * Q_MS


def exit_open_ms(entry_ms: int, hold: str) -> int:
    bars = HOLD_BARS[hold]
    return entry_ms + bars * Q_MS


def short_gross_bps(entry: float, exit_px: float) -> float:
    """Price return of a short. Positive when price falls."""
    return (entry - exit_px) / entry * 10_000.0


def funding_hour_ids(entry_ms: int, exit_ms: int) -> list[int]:
    """Hour buckets settled while the short is open.

    Hyperliquid stamps funding a few milliseconds after the hour. The id is
    ``time_ms // 1h``. Boundaries in ``(entry, exit]`` are included, which is
    four prints for a 4h hold and twenty-four for a 24h hold.
    """
    first = (entry_ms // HOUR_MS + 1) * HOUR_MS
    last = (exit_ms // HOUR_MS) * HOUR_MS
    if first > last:
        return []
    return list(range(first // HOUR_MS, last // HOUR_MS + 1))


def funding_credit_bps(rates: list[float]) -> float:
    """Sum of hourly rates in bps. A positive rate is a credit to the short."""
    return sum(rates) * 10_000.0


def round_trip_fee_bps(taker_rate: float) -> float:
    return 2.0 * taker_rate * 10_000.0


def net_funding_bps(gross: float, funding: float) -> float:
    return gross + funding


def net_bps(gross: float, funding: float, fee: float) -> float:
    return gross + funding - fee


def paper_pnl_usd(notional: float, net: float) -> float:
    return notional * net / 10_000.0


def short_mae_bps(entry: float, highs: list[float]) -> float:
    """Max adverse excursion of a short, from 15m highs, floored at zero."""
    if entry <= 0 or not highs:
        return 0.0
    worst = max(highs)
    return max(0.0, (worst - entry) / entry * 10_000.0)


def highs_in_hold(highs: dict[int, float], entry_ms: int, exit_ms: int) -> list[float]:
    """Highs of candles opened in ``[entry, exit)``. The exit candle is excluded."""
    return [price for ts, price in highs.items() if entry_ms <= ts < exit_ms]
