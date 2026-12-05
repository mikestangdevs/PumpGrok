"""OKX public liquidation prints, used only as a stand-down cross-check."""

from __future__ import annotations

from decimal import Decimal

from .decimals import ZERO, d
from .endpoints import OKX_LIQUIDATION_URL


def okx_url(family: str) -> str:
    if not family.replace("-", "").isalnum():
        raise ValueError("liquidation family")
    query = f"?instType=SWAP&instFamily={family}&state=filled"
    return OKX_LIQUIDATION_URL + query


def liquidation_notional(payload: object, now_ms: int, window_ms: int) -> tuple[Decimal, int]:
    """Notional and print count inside the window. Both are zero when the payload is empty."""
    if not isinstance(payload, dict):
        return ZERO, 0
    data = payload.get("data")
    if not isinstance(data, list):
        return ZERO, 0
    total = ZERO
    count = 0
    for item in data:
        if not isinstance(item, dict):
            continue
        details = item.get("details")
        if not isinstance(details, list):
            continue
        part, part_n = _details(details, now_ms, window_ms)
        total += part
        count += part_n
    return total, count


def _details(details: list[object], now_ms: int, window_ms: int) -> tuple[Decimal, int]:
    total = ZERO
    count = 0
    for detail in details:
        if not isinstance(detail, dict):
            continue
        raw_ts = detail.get("ts", detail.get("time"))
        if raw_ts is None:
            continue
        ts = int(str(raw_ts))
        if ts > now_ms + 60_000 or now_ms - ts > window_ms:
            continue
        total += abs(d(detail["bkPx"]) * d(detail["sz"]))
        count += 1
    return total, count
