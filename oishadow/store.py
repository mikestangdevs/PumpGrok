"""SQLite book for alerts, hypothetical shorts, candles, and funding."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from oishadow.buckets import classify
from oishadow.config import Settings
from oishadow.parse import ALERT_FIELDS
from oishadow.sizing import CapSlot, allocate_cap, tier_usd
from oishadow.timing import entry_open_ms, exit_open_ms, paper_pnl_usd, parse_ms, utc_day

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
    msg_id INTEGER PRIMARY KEY,
    ts_utc TEXT,
    fetched_utc TEXT,
    kind TEXT,
    direction TEXT,
    symbol TEXT,
    ticker TEXT,
    price_usd REAL,
    stars INTEGER,
    timeframe TEXT,
    alert_count INTEGER,
    fires INTEGER,
    oi_5m REAL,
    oi_15m REAL,
    oi_1h REAL,
    oi_24h REAL,
    px_5m REAL,
    px_15m REAL,
    px_1h REAL,
    px_24h REAL,
    funding_pct REAL,
    rsi_15m REAL,
    rsi_1h REAL,
    rsi_4h REAL,
    rsi_24h REAL,
    ls_5m REAL,
    ls_15m REAL,
    ls_1h REAL,
    ls_24h REAL,
    vol_24h_pct REAL,
    views TEXT,
    raw_text TEXT,
    hl_coin TEXT,
    bucket TEXT,
    bucket_reason TEXT,
    config_version TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts_utc);
CREATE INDEX IF NOT EXISTS idx_alerts_symbol ON alerts(symbol);
CREATE TABLE IF NOT EXISTS trades (
    msg_id INTEGER NOT NULL,
    hold TEXT NOT NULL,
    bucket TEXT NOT NULL,
    bucket_reason TEXT NOT NULL,
    hl_coin TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    side TEXT NOT NULL,
    alert_ts TEXT NOT NULL,
    alert_day TEXT NOT NULL,
    alert_count INTEGER,
    stars INTEGER,
    entry_ms INTEGER NOT NULL,
    exit_ms INTEGER NOT NULL,
    entry_px REAL,
    exit_px REAL,
    gross_bps REAL,
    funding_bps REAL,
    fee_bps REAL,
    net_funding_bps REAL,
    net_bps REAL,
    mae_bps REAL,
    funding_complete INTEGER NOT NULL DEFAULT 0,
    tier_notional REAL NOT NULL DEFAULT 0,
    tier_pnl REAL,
    flat_notional REAL NOT NULL DEFAULT 0,
    flat_pnl REAL,
    skip_reason TEXT,
    first_per_coin_day INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    config_version TEXT NOT NULL,
    PRIMARY KEY (msg_id, hold)
);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
CREATE TABLE IF NOT EXISTS candles (
    coin TEXT NOT NULL,
    t_ms INTEGER NOT NULL,
    o REAL NOT NULL,
    h REAL NOT NULL,
    PRIMARY KEY (coin, t_ms)
);
CREATE TABLE IF NOT EXISTS funding (
    coin TEXT NOT NULL,
    hour_id INTEGER NOT NULL,
    rate REAL NOT NULL,
    PRIMARY KEY (coin, hour_id)
);
"""

_INSERT_ALERT = (
    "INSERT OR IGNORE INTO alerts ("
    + ",".join((*ALERT_FIELDS, "config_version"))
    + ") VALUES ("
    + ",".join("?" for _ in range(len(ALERT_FIELDS) + 1))
    + ")"
)


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    def max_msg_id(self) -> int:
        row = self.conn.execute("SELECT MAX(msg_id) FROM alerts").fetchone()
        if row is None or row[0] is None:
            return 0
        return int(row[0])

    def insert_alerts(self, rows: list[dict[str, object]], version: str) -> int:
        before = self.conn.total_changes
        payload = [tuple(row[name] for name in ALERT_FIELDS) + (version,) for row in rows]
        self.conn.executemany(_INSERT_ALERT, payload)
        self.conn.commit()
        return self.conn.total_changes - before

    def classify_all(self, listed: set[str], version: str) -> None:
        rows = self.conn.execute(
            "SELECT msg_id, kind, direction, alert_count, stars, symbol FROM alerts"
        ).fetchall()
        for row in rows:
            hl_coin, bucket, reason = classify(
                str(row["kind"]),
                _opt_str(row["direction"]),
                _opt_int(row["alert_count"]),
                _opt_int(row["stars"]),
                _opt_str(row["symbol"]),
                listed,
            )
            self.conn.execute(
                """
                UPDATE alerts
                SET hl_coin=?, bucket=?, bucket_reason=?, config_version=?
                WHERE msg_id=?
                """,
                (hl_coin, bucket, reason, version, int(row["msg_id"])),
            )
        self.conn.commit()

    def ensure_trades(self, cfg: Settings) -> int:
        rows = self.conn.execute(
            """
            SELECT msg_id, ts_utc, symbol, hl_coin, bucket, bucket_reason,
                   direction, alert_count, stars
            FROM alerts
            WHERE bucket IS NOT NULL AND ts_utc IS NOT NULL AND hl_coin IS NOT NULL
            """
        ).fetchall()
        inserted = 0
        for row in rows:
            alert_ts = str(row["ts_utc"])
            entry = entry_open_ms(parse_ms(alert_ts))
            day = utc_day(alert_ts)
            for hold in cfg.holds:
                cursor = self.conn.execute(
                    """
                    INSERT OR IGNORE INTO trades (
                        msg_id, hold, bucket, bucket_reason, hl_coin, symbol, direction,
                        side, alert_ts, alert_day, alert_count, stars, entry_ms, exit_ms,
                        tier_notional, flat_notional, first_per_coin_day, status,
                        config_version
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        int(row["msg_id"]),
                        hold,
                        str(row["bucket"]),
                        str(row["bucket_reason"]),
                        str(row["hl_coin"]),
                        str(row["symbol"]),
                        str(row["direction"]),
                        "short",
                        alert_ts,
                        day,
                        _opt_int(row["alert_count"]),
                        _opt_int(row["stars"]),
                        entry,
                        exit_open_ms(entry, hold),
                        0.0,
                        cfg.flat_notional_usd,
                        0,
                        "pending",
                        cfg.config_version,
                    ),
                )
                inserted += cursor.rowcount
        self._apply_caps(cfg)
        self.refresh_first_flags()
        self.conn.commit()
        return inserted

    def _apply_caps(self, cfg: Settings) -> None:
        rows = self.conn.execute(
            """
            SELECT msg_id, hold, bucket, alert_count, stars, entry_ms, exit_ms, alert_ts, net_bps
            FROM trades
            """
        ).fetchall()
        by_hold: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_hold.setdefault(str(row["hold"]), []).append(row)
        for hold, group in by_hold.items():
            slots = [
                CapSlot(
                    int(row["msg_id"]),
                    int(row["entry_ms"]),
                    int(row["exit_ms"]),
                    str(row["alert_ts"]),
                    tier_usd(
                        str(row["bucket"]),
                        _opt_int(row["alert_count"]),
                        _opt_int(row["stars"]),
                        both_usd=cfg.tier_fade_green_both_usd,
                        single_usd=cfg.tier_fade_green_single_usd,
                        red_usd=cfg.tier_cont_red_usd,
                    ),
                )
                for row in group
            ]
            sized = {item.msg_id: item for item in allocate_cap(slots, cfg.open_notional_cap_usd)}
            for row in group:
                decision = sized[int(row["msg_id"])]
                net = None if row["net_bps"] is None else float(row["net_bps"])
                tier_pnl = (
                    0.0
                    if decision.skip_reason == "cap"
                    else None
                    if net is None
                    else paper_pnl_usd(decision.tier_notional, net)
                )
                flat_pnl = None if net is None else paper_pnl_usd(cfg.flat_notional_usd, net)
                self.conn.execute(
                    """
                    UPDATE trades
                    SET tier_notional=?, tier_pnl=?, flat_notional=?, flat_pnl=?, skip_reason=?
                    WHERE msg_id=? AND hold=?
                    """,
                    (
                        decision.tier_notional,
                        tier_pnl,
                        cfg.flat_notional_usd,
                        flat_pnl,
                        decision.skip_reason,
                        int(row["msg_id"]),
                        hold,
                    ),
                )

    def refresh_first_flags(self) -> None:
        rows = self.conn.execute(
            "SELECT msg_id, hl_coin, alert_day, alert_ts FROM trades"
        ).fetchall()
        best: dict[tuple[str, str], tuple[str, int]] = {}
        for row in rows:
            key = (str(row["hl_coin"]), str(row["alert_day"]))
            rank = (str(row["alert_ts"]), int(row["msg_id"]))
            current = best.get(key)
            if current is None or rank < current:
                best[key] = rank
        self.conn.execute("UPDATE trades SET first_per_coin_day=0")
        first_ids = {msg for _, (_, msg) in best.items()}
        self.conn.executemany(
            "UPDATE trades SET first_per_coin_day=1 WHERE msg_id=?",
            [(msg,) for msg in sorted(first_ids)],
        )

    def unfinished(self) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM trades WHERE status IN ('pending', 'open') ORDER BY msg_id, hold"
            )
        )

    def upsert_candles(self, coin: str, rows: list[tuple[int, float, float]]) -> None:
        self.conn.executemany(
            """
            INSERT INTO candles (coin, t_ms, o, h) VALUES (?,?,?,?)
            ON CONFLICT(coin, t_ms) DO UPDATE SET o=excluded.o, h=excluded.h
            """,
            [(coin, ts, open_px, high) for ts, open_px, high in rows],
        )

    def upsert_funding(self, coin: str, rows: list[tuple[int, float]]) -> None:
        self.conn.executemany(
            """
            INSERT INTO funding (coin, hour_id, rate) VALUES (?,?,?)
            ON CONFLICT(coin, hour_id) DO UPDATE SET rate=excluded.rate
            """,
            [(coin, hour, rate) for hour, rate in rows],
        )

    def candle_bounds(self, coin: str) -> tuple[int, int] | None:
        row = self.conn.execute(
            "SELECT MIN(t_ms), MAX(t_ms) FROM candles WHERE coin=?", (coin,)
        ).fetchone()
        if row is None or row[0] is None:
            return None
        return int(row[0]), int(row[1])

    def stored_hours(self, coin: str, hour_ids: list[int]) -> dict[int, float]:
        if not hour_ids:
            return {}
        lo, hi = min(hour_ids), max(hour_ids)
        found = self.conn.execute(
            "SELECT hour_id, rate FROM funding WHERE coin=? AND hour_id>=? AND hour_id<=?",
            (coin, lo, hi),
        ).fetchall()
        return {int(row["hour_id"]): float(row["rate"]) for row in found}

    def opens_and_highs(
        self, coin: str, start_ms: int, end_ms: int
    ) -> tuple[dict[int, float], dict[int, float]]:
        rows = self.conn.execute(
            "SELECT t_ms, o, h FROM candles WHERE coin=? AND t_ms>=? AND t_ms<=?",
            (coin, start_ms, end_ms),
        ).fetchall()
        opens: dict[int, float] = {}
        highs: dict[int, float] = {}
        for row in rows:
            ts = int(row["t_ms"])
            opens[ts] = float(row["o"])
            highs[ts] = float(row["h"])
        return opens, highs

    def update_trade(
        self,
        msg_id: int,
        hold: str,
        *,
        status: str,
        entry_px: float | None,
        exit_px: float | None,
        gross_bps: float | None,
        funding_bps: float | None,
        fee_bps: float | None,
        net_funding_bps: float | None,
        net_bps: float | None,
        mae_bps: float | None,
        funding_complete: int,
        tier_pnl: float | None,
        flat_pnl: float | None,
    ) -> None:
        self.conn.execute(
            """
            UPDATE trades SET
                status=?, entry_px=?, exit_px=?, gross_bps=?, funding_bps=?, fee_bps=?,
                net_funding_bps=?, net_bps=?, mae_bps=?, funding_complete=?,
                tier_pnl=?, flat_pnl=?
            WHERE msg_id=? AND hold=?
            """,
            (
                status,
                entry_px,
                exit_px,
                gross_bps,
                funding_bps,
                fee_bps,
                net_funding_bps,
                net_bps,
                mae_bps,
                funding_complete,
                tier_pnl,
                flat_pnl,
                msg_id,
                hold,
            ),
        )

    def trade_snapshot(self) -> list[tuple[object, ...]]:
        rows = self.conn.execute(
            """
            SELECT msg_id, hold, bucket, hl_coin, side, entry_ms, exit_ms, entry_px, exit_px,
                   gross_bps, funding_bps, fee_bps, net_funding_bps, net_bps, mae_bps,
                   funding_complete, tier_notional, tier_pnl, flat_notional, flat_pnl,
                   skip_reason, first_per_coin_day, status
            FROM trades ORDER BY msg_id, hold
            """
        ).fetchall()
        return [tuple(row) for row in rows]


def _opt_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return int(str(value))


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)
