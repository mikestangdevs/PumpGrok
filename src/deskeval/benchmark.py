"""Buy-and-hold references from prices already stored in a ledger.

No network. A missing series is a skip, not a fetch.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from deskeval.readonly import columns, has_table

_MS_CUTOFF = 10**11


def epoch_ms(moment: datetime) -> int:
    """UTC milliseconds since the epoch."""
    return int(moment.timestamp() * 1000)


def as_ms(raw: int) -> int:
    """Treat small integers as seconds and large integers as milliseconds."""
    if raw < _MS_CUTOFF:
        return raw * 1000
    return raw


def window_return(
    series: Sequence[tuple[int, Decimal]],
    start_ms: int,
    end_ms: int,
) -> Decimal | None:
    """Price change from the last print at or before the start through the end."""
    if not series:
        return None
    if start_ms > end_ms:
        start_ms, end_ms = end_ms, start_ms
    covered = [item for item in series if item[0] <= end_ms]
    if len(covered) < 2:
        return None
    start_px: Decimal | None = None
    for ts, price in covered:
        if ts <= start_ms:
            start_px = price
    if start_px is None:
        start_px = covered[0][1]
    end_px = covered[-1][1]
    if start_px <= 0:
        return None
    return (end_px - start_px) / start_px


def equal_weight(returns: Sequence[Decimal]) -> Decimal | None:
    """Simple mean of the per-coin buy-and-hold returns that had prices."""
    if not returns:
        return None
    return sum(returns, start=Decimal(0)) / Decimal(len(returns))


def btc_series(conn: sqlite3.Connection) -> list[tuple[int, Decimal]]:
    """BTC closes from ``tape_candles``, or marks from ``price_ticks`` when candles are absent."""
    candles = _candle_series(conn, "BTC")
    if candles:
        return candles
    return _tick_series(conn, "BTC")


def coin_series(conn: sqlite3.Connection, coin: str) -> list[tuple[int, Decimal]]:
    """Open prices from oishadow's ``candles`` table for one coin."""
    if not has_table(conn, "candles"):
        return []
    cols = columns(conn, "candles")
    if not {"coin", "t_ms", "o"} <= cols:
        return []
    rows = conn.execute(
        "SELECT t_ms, o FROM candles WHERE coin = ? ORDER BY t_ms",
        (coin,),
    )
    return [(as_ms(int(row["t_ms"])), Decimal(str(row["o"]))) for row in rows]


def _candle_series(conn: sqlite3.Connection, coin: str) -> list[tuple[int, Decimal]]:
    if not has_table(conn, "tape_candles"):
        return []
    cols = columns(conn, "tape_candles")
    if not {"coin", "t", "c"} <= cols:
        return []
    if "interval" in cols:
        rows = conn.execute(
            "SELECT t, c, interval FROM tape_candles WHERE coin = ? ORDER BY t",
            (coin,),
        ).fetchall()
        chosen = [row for row in rows if str(row["interval"]) == "1h"]
        if not chosen:
            chosen = list(rows)
    else:
        chosen = conn.execute(
            "SELECT t, c FROM tape_candles WHERE coin = ? ORDER BY t",
            (coin,),
        ).fetchall()
    return [(as_ms(int(row["t"])), Decimal(str(row["c"]))) for row in chosen]


def _tick_series(conn: sqlite3.Connection, coin: str) -> list[tuple[int, Decimal]]:
    if not has_table(conn, "price_ticks"):
        return []
    cols = columns(conn, "price_ticks")
    if not {"coin", "ts_ms", "mark"} <= cols:
        return []
    rows = conn.execute(
        "SELECT ts_ms, mark FROM price_ticks WHERE coin = ? ORDER BY ts_ms",
        (coin,),
    )
    return [(as_ms(int(row["ts_ms"])), Decimal(str(row["mark"]))) for row in rows]
