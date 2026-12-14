"""Public Hyperliquid info reads: meta, candleSnapshot, fundingHistory."""

from __future__ import annotations

import time
from dataclasses import dataclass

from oishadow.http import INFO_TYPES, INFO_URL, DataError, Pacer, Refused, read_json
from oishadow.timing import HOUR_MS, Q_MS


@dataclass(frozen=True)
class Candle:
    t_ms: int
    open: float
    high: float


@dataclass(frozen=True)
class FundingPrint:
    hour_id: int
    rate: float
    time_ms: int


class PublicInfo:
    """Keyless client. It posts only meta, candleSnapshot, and fundingHistory."""

    def __init__(self, timeout: float, gap_seconds: float) -> None:
        self.timeout = timeout
        self._pace = Pacer(gap_seconds)

    def listed_perps(self) -> set[str]:
        payload = self._post({"type": "meta"})
        if not isinstance(payload, dict):
            raise DataError("meta was not an object")
        universe = payload.get("universe")
        if not isinstance(universe, list):
            raise DataError("meta universe missing")
        names: set[str] = set()
        for item in universe:
            if not isinstance(item, dict) or item.get("isDelisted"):
                continue
            name = item.get("name")
            if isinstance(name, str) and name:
                names.add(name)
        return names

    def candles(self, coin: str, start_ms: int, end_ms: int) -> list[Candle]:
        cursor = start_ms
        found: dict[int, Candle] = {}
        previous = -1
        for _ in range(8):
            payload = self._post(
                {
                    "type": "candleSnapshot",
                    "req": {
                        "coin": coin,
                        "interval": "15m",
                        "startTime": cursor,
                        "endTime": end_ms,
                    },
                }
            )
            batch = _candles(payload)
            if not batch:
                break
            for candle in batch:
                found[candle.t_ms] = candle
            last = max(candle.t_ms for candle in batch)
            if last <= previous or last >= end_ms:
                break
            previous = last
            cursor = last + 1
        return list(found.values())

    def funding(self, coin: str, start_ms: int, end_ms: int) -> list[FundingPrint]:
        cursor = start_ms
        found: dict[int, FundingPrint] = {}
        previous = -1
        for _ in range(8):
            payload = self._post(
                {"type": "fundingHistory", "coin": coin, "startTime": cursor, "endTime": end_ms}
            )
            batch = _funding(payload)
            if not batch:
                break
            for item in batch:
                found[item.hour_id] = item
            last_time = max(item.time_ms for item in batch)
            if last_time <= previous or last_time >= end_ms:
                break
            previous = last_time
            cursor = last_time + 1
        return list(found.values())

    def _post(self, payload: dict[str, object]) -> object:
        kind = payload.get("type")
        if kind not in INFO_TYPES:
            raise Refused(f"info type refused: {kind}")
        delay = 1.0
        last: Exception | None = None
        for _ in range(4):
            try:
                self._pace.wait()
                parsed = read_json(INFO_URL, payload, self.timeout)
            except DataError as exc:
                last = exc
                time.sleep(delay)
                delay *= 2
                continue
            if kind != "meta" and isinstance(parsed, dict):
                message = parsed.get("error", "info error")
                raise DataError(str(message)[:160])
            return parsed
        raise last if last is not None else DataError("info failed")


def _candles(payload: object) -> list[Candle]:
    if not isinstance(payload, list):
        raise DataError("candles were not a list")
    rows: list[Candle] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_t = item.get("t")
        raw_o = item.get("o")
        raw_h = item.get("h")
        if raw_t is None or raw_o is None or raw_h is None:
            continue
        rows.append(Candle(int(str(raw_t)), float(str(raw_o)), float(str(raw_h))))
    return rows


def _funding(payload: object) -> list[FundingPrint]:
    if not isinstance(payload, list):
        raise DataError("funding was not a list")
    rows: list[FundingPrint] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_time = item.get("time")
        raw_rate = item.get("fundingRate")
        if raw_time is None or raw_rate is None:
            continue
        stamp = int(str(raw_time))
        rows.append(FundingPrint(stamp // HOUR_MS, float(str(raw_rate)), stamp))
    return rows


def candle_fetch_end(end_ms: int) -> int:
    """Ask for one extra bar so the candle that opens at end_ms is included."""
    return end_ms + Q_MS
