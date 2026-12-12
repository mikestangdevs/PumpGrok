"""Build one row per directional decision from the paper ledger.

Features use only rows at or before the decision time. The triple barrier uses
later 1h bars, so those bars never enter the feature vector. Optional candle
CSV rows fill gaps the ledger does not already have. The ledger is not rewritten.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from ..decimals import ZERO, d
from ..ledger import Ledger
from .labels import HOUR_MS, BarrierSpec, barrier_outcome

FEATURE_NAMES = (
    "funding_rate",
    "oi_change",
    "obi",
    "atr_ratio",
    "agree_4h",
    "btc_regime",
    "side",
)


@dataclass(frozen=True)
class Bar:
    t: int
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True)
class Sample:
    ts: int
    label_end_ts: int
    features: tuple[float, ...]
    label: int
    net_return: Decimal
    coin: str
    barrier: str


def build_samples(
    ledger: Ledger,
    spec: BarrierSpec,
    candles_csv: Path | None = None,
) -> list[Sample]:
    candles = _candles(ledger)
    if candles_csv is not None:
        _merge_csv(candles, candles_csv)
    markets = _markets(ledger)
    books = _books(ledger)
    decisions = _decisions(ledger)
    samples: list[Sample] = []
    for row in decisions:
        sample = _one(row, candles, markets, books, decisions, spec)
        if sample is not None:
            samples.append(sample)
    return samples


def _one(
    row: dict[str, object],
    candles: dict[str, list[Bar]],
    markets: dict[str, list[tuple[int, Decimal, Decimal]]],
    books: dict[str, list[tuple[int, Decimal, Decimal]]],
    decisions: list[dict[str, object]],
    spec: BarrierSpec,
) -> Sample | None:
    side_name = str(row["entry_bias"])
    if side_name not in ("long", "short"):
        return None
    side = 1 if side_name == "long" else -1
    ts = int(row["ts_ms"])
    coin = str(row["coin"])
    atr = _num(row["atr"])
    mark = _num(row["mark"])
    if atr is None or mark is None or mark <= 0 or atr <= 0:
        return None
    entry = _entry_bar(candles.get(coin, []), ts)
    if entry is None:
        return None
    later = tuple(bar for bar in candles.get(coin, []) if bar.t > entry.t)
    future = tuple((bar.high, bar.low, bar.close) for bar in later)
    outcome = barrier_outcome(side, entry.close, atr, future, (), spec)
    if outcome is None:
        return None
    rates = _funding_path(markets.get(coin, []), entry.t, outcome.held)
    priced = barrier_outcome(side, entry.close, atr, future, rates, spec)
    if priced is None:
        return None
    features = _features(row, ts, coin, side, mark, atr, markets, books, decisions)
    return Sample(
        ts=ts,
        label_end_ts=entry.t + priced.held * HOUR_MS,
        features=features,
        label=priced.label,
        net_return=priced.net_return,
        coin=coin,
        barrier=priced.barrier,
    )


def _features(
    row: dict[str, object],
    ts: int,
    coin: str,
    side: int,
    mark: Decimal,
    atr: Decimal,
    markets: dict[str, list[tuple[int, Decimal, Decimal]]],
    books: dict[str, list[tuple[int, Decimal, Decimal]]],
    decisions: list[dict[str, object]],
) -> tuple[float, ...]:
    funding, oi_change = _market_features(markets.get(coin, []), ts)
    imbalance = _obi(books.get(coin, []), ts)
    agree = float(int(row["agree_4h"]))
    return (
        float(funding),
        float(oi_change),
        float(imbalance),
        float(atr / mark),
        agree,
        _btc_regime(decisions, ts),
        float(side),
    )


def _market_features(
    rows: list[tuple[int, Decimal, Decimal]],
    ts: int,
) -> tuple[Decimal, Decimal]:
    prior = [row for row in rows if row[0] <= ts]
    if not prior:
        return ZERO, ZERO
    funding = prior[-1][1]
    if len(prior) < 2 or prior[-2][2] <= 0:
        return funding, ZERO
    change = (prior[-1][2] - prior[-2][2]) / prior[-2][2]
    return funding, change


def _obi(rows: list[tuple[int, Decimal, Decimal]], ts: int) -> Decimal:
    prior = [row for row in rows if row[0] <= ts]
    if not prior:
        return ZERO
    bid, ask = prior[-1][1], prior[-1][2]
    total = bid + ask
    if total <= 0:
        return ZERO
    return (bid - ask) / total


def _btc_regime(decisions: list[dict[str, object]], ts: int) -> float:
    latest = ""
    for row in decisions:
        if str(row["coin"]) == "BTC" and int(row["ts_ms"]) <= ts:
            latest = str(row["trend"])
    if latest == "long":
        return 1.0
    if latest == "short":
        return -1.0
    return 0.0


def _entry_bar(bars: list[Bar], ts: int) -> Bar | None:
    found: Bar | None = None
    for bar in bars:
        if bar.t + HOUR_MS <= ts:
            found = bar
        else:
            break
    return found


def _funding_path(
    rows: list[tuple[int, Decimal, Decimal]],
    entry_t: int,
    held: int,
) -> tuple[Decimal, ...]:
    rates: list[Decimal] = []
    for step in range(held):
        start = entry_t + step * HOUR_MS
        end = start + HOUR_MS
        chosen = ZERO
        for ts, funding, _oi in rows:
            if start < ts <= end:
                chosen = funding
        rates.append(chosen)
    return tuple(rates)


def _candles(ledger: Ledger) -> dict[str, list[Bar]]:
    rows = ledger.query(
        """
        SELECT coin, t, h, l, c FROM tape_candles
        WHERE interval = '1h' ORDER BY t
        """
    )
    out: dict[str, list[Bar]] = {}
    for row in rows:
        bar = _bar(int(row["t"]), str(row["h"]), str(row["l"]), str(row["c"]))
        if bar is not None:
            out.setdefault(str(row["coin"]), []).append(bar)
    return out


def _merge_csv(candles: dict[str, list[Bar]], path: Path) -> None:
    seen = {(coin, bar.t) for coin, bars in candles.items() for bar in bars}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if str(row.get("interval", "1h")) != "1h":
                continue
            coin = str(row.get("coin", ""))
            bar = _bar(int(str(row["t"])), str(row["h"]), str(row["l"]), str(row["c"]))
            if not coin or bar is None or (coin, bar.t) in seen:
                continue
            candles.setdefault(coin, []).append(bar)
            seen.add((coin, bar.t))
    for bars in candles.values():
        bars.sort(key=lambda bar: bar.t)


def _markets(ledger: Ledger) -> dict[str, list[tuple[int, Decimal, Decimal]]]:
    rows = ledger.query(
        "SELECT coin, ts_ms, funding, open_interest FROM tape_market ORDER BY ts_ms"
    )
    out: dict[str, list[tuple[int, Decimal, Decimal]]] = {}
    for row in rows:
        funding = _num(row["funding"])
        oi = _num(row["open_interest"])
        if funding is None or oi is None:
            continue
        out.setdefault(str(row["coin"]), []).append((int(row["ts_ms"]), funding, oi))
    return out


def _books(ledger: Ledger) -> dict[str, list[tuple[int, Decimal, Decimal]]]:
    rows = ledger.query("SELECT coin, ts_ms, bids, asks FROM tape_books ORDER BY ts_ms")
    out: dict[str, list[tuple[int, Decimal, Decimal]]] = {}
    for row in rows:
        out.setdefault(str(row["coin"]), []).append(
            (int(row["ts_ms"]), _size(str(row["bids"])), _size(str(row["asks"])))
        )
    return out


def _decisions(ledger: Ledger) -> list[dict[str, object]]:
    rows = ledger.query(
        """
        SELECT ts_ms, coin, trend, entry_bias, mark, atr, agree_4h
        FROM decisions ORDER BY ts_ms, id
        """
    )
    return [dict(row) for row in rows]


def _bar(t: int, high: str, low: str, close: str) -> Bar | None:
    parsed = (_num(high), _num(low), _num(close))
    if any(item is None for item in parsed):
        return None
    return Bar(t, parsed[0], parsed[1], parsed[2])


def _size(text: str) -> Decimal:
    total = ZERO
    for part in text.split(","):
        if ":" not in part:
            continue
        size = _num(part.split(":", 1)[1])
        if size is not None:
            total += size
    return total


def _num(value: object) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip()
    if text in ("", "na", "n/a"):
        return None
    try:
        return d(text)
    except (TypeError, ValueError, ArithmeticError):
        return None
