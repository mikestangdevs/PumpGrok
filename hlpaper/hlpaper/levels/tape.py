"""Compact market tape so a levels study can be rerun after the API window rolls off.

Hyperliquid's candleSnapshot only returns about the latest 5000 bars, which is
roughly 3.5 days of 1m. Rows here are what this process actually observed.

Retention, checked once an hour:
- 1m candles: 120 days
- 5m candles: 365 days
- top-of-book snapshots: 14 days
- funding and open interest: 120 days
- liquidation notionals: 120 days
"""

from __future__ import annotations

import logging
from decimal import Decimal

from ..decimals import s
from ..errors import DataError
from ..ledger import Ledger
from ..models import Candle, Level
from ..parse import parse_candles

log = logging.getLogger("hlpaper")

KEEP_1M_MS = 120 * 86_400_000
KEEP_5M_MS = 365 * 86_400_000
KEEP_BOOK_MS = 14 * 86_400_000
KEEP_MARKET_MS = 120 * 86_400_000
_BACKFILL_1M_MS = 6 * 86_400_000
_BACKFILL_5M_MS = 21 * 86_400_000
_ROTATE_EVERY_MS = 3_600_000


def upsert_candles(
    ledger: Ledger,
    coin: str,
    interval: str,
    rows: list[tuple[int, str, str, str, str, str]],
    version: str,
    config_hash: str,
) -> None:
    ledger.conn.executemany(
        """
        INSERT INTO tape_candles (
          coin, interval, t, o, h, l, c, v, config_version, config_hash
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(coin, interval, t) DO UPDATE SET
          o = excluded.o, h = excluded.h, l = excluded.l, c = excluded.c, v = excluded.v,
          config_version = excluded.config_version, config_hash = excluded.config_hash
        """,
        [(coin, interval, t, o, h, low, c, v, version, config_hash) for t, o, h, low, c, v in rows],
    )


def candle_count(ledger: Ledger, coin: str, interval: str) -> int:
    row = ledger.conn.execute(
        "SELECT COUNT(*) AS n FROM tape_candles WHERE coin = ? AND interval = ?",
        (coin, interval),
    ).fetchone()
    return int(row["n"]) if row is not None else 0


def store_book(
    ledger: Ledger,
    coin: str,
    ts_ms: int,
    bids: tuple[Level, ...],
    asks: tuple[Level, ...],
    version: str,
    config_hash: str,
) -> None:
    ledger.conn.execute(
        """
        INSERT INTO tape_books (
          ts_ms, coin, bids, asks, config_version, config_hash
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ts_ms, coin, _side(bids), _side(asks), version, config_hash),
    )


def store_market(
    ledger: Ledger,
    coin: str,
    ts_ms: int,
    funding: Decimal,
    open_interest: Decimal,
    version: str,
    config_hash: str,
) -> None:
    ledger.conn.execute(
        """
        INSERT OR IGNORE INTO tape_market (
          coin, ts_ms, funding, open_interest, config_version, config_hash
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (coin, ts_ms, s(funding), s(open_interest), version, config_hash),
    )


def store_liquidation(
    ledger: Ledger,
    ts_ms: int,
    family: str,
    notional: Decimal,
    prints: int,
    version: str,
    config_hash: str,
) -> None:
    ledger.conn.execute(
        """
        INSERT INTO tape_liquidations (
          ts_ms, family, notional, prints, config_version, config_hash
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ts_ms, family, s(notional), prints, version, config_hash),
    )


def rotate(ledger: Ledger, now_ms: int) -> None:
    ledger.conn.execute(
        "DELETE FROM tape_candles WHERE interval = '1m' AND t < ?",
        (now_ms - KEEP_1M_MS,),
    )
    ledger.conn.execute(
        "DELETE FROM tape_candles WHERE interval = '5m' AND t < ?",
        (now_ms - KEEP_5M_MS,),
    )
    ledger.conn.execute("DELETE FROM tape_books WHERE ts_ms < ?", (now_ms - KEEP_BOOK_MS,))
    ledger.conn.execute("DELETE FROM tape_market WHERE ts_ms < ?", (now_ms - KEEP_MARKET_MS,))
    ledger.conn.execute(
        "DELETE FROM tape_liquidations WHERE ts_ms < ?",
        (now_ms - KEEP_MARKET_MS,),
    )


def maybe_rotate(ledger: Ledger, now_ms: int) -> None:
    stamp = ledger.meta_get("tape_rotated_ms")
    if stamp is not None and now_ms - int(stamp) < _ROTATE_EVERY_MS:
        return
    rotate(ledger, now_ms)
    ledger.meta_set("tape_rotated_ms", str(now_ms))


def backfill_one(
    source: object,
    ledger: Ledger,
    coins: tuple[str, ...],
    now_ms: int,
    version: str,
    config_hash: str,
) -> None:
    """One long 1m or 5m pull per cycle. The API will not return more than about 5000 bars."""
    for interval, window, goal in (("1m", _BACKFILL_1M_MS, 1000), ("5m", _BACKFILL_5M_MS, 1000)):
        for coin in coins:
            if candle_count(ledger, coin, interval) >= goal:
                continue
            _pull_range(
                source, ledger, coin, interval, now_ms - window, now_ms, version, config_hash
            )
            return


def _pull_range(
    source: object,
    ledger: Ledger,
    coin: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    version: str,
    config_hash: str,
) -> None:
    try:
        payload = source.info(  # type: ignore[attr-defined]
            {
                "type": "candleSnapshot",
                "req": {
                    "coin": coin,
                    "interval": interval,
                    "startTime": start_ms,
                    "endTime": end_ms,
                },
            }
        )
        candles = parse_candles(payload)
    except DataError:
        log.warning("tape candles failed coin=%s tf=%s", coin, interval)
        return
    upsert_candles(
        ledger, coin, interval, [_row(candle) for candle in candles], version, config_hash
    )
    log.info("tape_backfill coin=%s tf=%s bars=%s", coin, interval, len(candles))


def _row(candle: Candle) -> tuple[int, str, str, str, str, str]:
    return (
        candle.t,
        s(candle.open),
        s(candle.high),
        s(candle.low),
        s(candle.close),
        s(candle.volume),
    )


def _side(levels: tuple[Level, ...]) -> str:
    parts = [f"{s(level.px)}:{s(level.sz)}" for level in levels[:5]]
    return ",".join(parts)
