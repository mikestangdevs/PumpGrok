"""Hourly funding carry. A positive rate means longs pay shorts."""

from __future__ import annotations

from decimal import Decimal

from .decimals import d


def funding_payment(side: int, qty: Decimal, oracle: Decimal, rate: Decimal) -> Decimal:
    """Positive when the position pays. `side` is +1 long and -1 short."""
    return Decimal(side) * qty * oracle * rate


def rates_by_hour(rows: list[dict[str, object]]) -> dict[int, Decimal]:
    out: dict[int, Decimal] = {}
    for row in rows:
        raw_time = row.get("time")
        raw_rate = row.get("fundingRate")
        if raw_time is None or raw_rate is None:
            continue
        out[int(str(raw_time)) // 3_600_000] = d(raw_rate)
    return out


def hours_due(last_hour: int, now_hour: int) -> list[int]:
    """Hour buckets whose settlement has arrived since the position was last charged."""
    if now_hour <= last_hour:
        return []
    start = last_hour + 1
    if now_hour - start > 48:
        start = now_hour - 48
    return list(range(start, now_hour + 1))
