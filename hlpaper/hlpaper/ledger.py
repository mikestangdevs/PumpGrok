"""SQLite ledger. Every table carries config_version."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  coin TEXT NOT NULL,
  trend TEXT NOT NULL,
  entry_bias TEXT NOT NULL,
  quiet INTEGER NOT NULL,
  crowded TEXT NOT NULL,
  extended TEXT NOT NULL,
  liq_freeze INTEGER NOT NULL,
  funding TEXT NOT NULL,
  open_interest TEXT NOT NULL,
  mark TEXT NOT NULL,
  atr TEXT NOT NULL,
  range_pos TEXT NOT NULL,
  reasons TEXT NOT NULL,
  event_tag TEXT NOT NULL,
  trend_1h TEXT NOT NULL,
  trend_4h TEXT NOT NULL,
  agree_4h INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS variant_actions (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  variant INTEGER NOT NULL,
  coin TEXT NOT NULL,
  action TEXT NOT NULL,
  reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  variant INTEGER NOT NULL,
  coin TEXT NOT NULL,
  side TEXT NOT NULL,
  action TEXT NOT NULL,
  qty TEXT NOT NULL,
  price TEXT NOT NULL,
  fee TEXT NOT NULL,
  notional TEXT NOT NULL,
  reason TEXT NOT NULL,
  realized_pnl TEXT NOT NULL,
  liquidity TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY,
  variant INTEGER NOT NULL,
  coin TEXT NOT NULL,
  side TEXT NOT NULL,
  qty TEXT NOT NULL,
  entry_px TEXT NOT NULL,
  stop_px TEXT NOT NULL,
  liq_px TEXT NOT NULL,
  leverage INTEGER NOT NULL,
  isolated_margin TEXT NOT NULL,
  initial_margin TEXT NOT NULL,
  fees TEXT NOT NULL,
  funding TEXT NOT NULL,
  opened_ts TEXT NOT NULL,
  opened_ms INTEGER NOT NULL,
  closed_ts TEXT NOT NULL,
  status TEXT NOT NULL,
  close_reason TEXT NOT NULL,
  realized_pnl TEXT NOT NULL,
  last_funding_hour INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS funding_payments (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  variant INTEGER NOT NULL,
  coin TEXT NOT NULL,
  rate TEXT NOT NULL,
  payment TEXT NOT NULL,
  position_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS equity_snapshots (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  variant INTEGER NOT NULL,
  equity TEXT NOT NULL,
  cash TEXT NOT NULL,
  realized TEXT NOT NULL,
  unrealized TEXT NOT NULL,
  halt_reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS variant_state (
  variant INTEGER PRIMARY KEY,
  cash TEXT NOT NULL,
  realized TEXT NOT NULL,
  day_key TEXT NOT NULL,
  day_start_equity TEXT NOT NULL,
  halt_reason TEXT NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS whale_snapshots (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  coin TEXT NOT NULL,
  net_notional TEXT NOT NULL,
  net_change TEXT NOT NULL,
  cluster_px TEXT NOT NULL,
  cluster_notional TEXT NOT NULL,
  n_accounts INTEGER NOT NULL,
  mark TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS price_ticks (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  coin TEXT NOT NULL,
  mark TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trade_paths (
  id INTEGER PRIMARY KEY,
  variant INTEGER NOT NULL,
  coin TEXT NOT NULL,
  side TEXT NOT NULL,
  opened_ms INTEGER NOT NULL,
  closed_ms INTEGER NOT NULL,
  intended_hold_s INTEGER NOT NULL,
  actual_hold_s INTEGER NOT NULL,
  mae_atr TEXT NOT NULL,
  mfe_atr TEXT NOT NULL,
  status TEXT NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  levels_version TEXT NOT NULL,
  UNIQUE (variant, coin, opened_ms)
);
CREATE TABLE IF NOT EXISTS tape_candles (
  coin TEXT NOT NULL,
  interval TEXT NOT NULL,
  t INTEGER NOT NULL,
  o TEXT NOT NULL,
  h TEXT NOT NULL,
  l TEXT NOT NULL,
  c TEXT NOT NULL,
  v TEXT NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  PRIMARY KEY (coin, interval, t)
);
CREATE TABLE IF NOT EXISTS tape_books (
  id INTEGER PRIMARY KEY,
  ts_ms INTEGER NOT NULL,
  coin TEXT NOT NULL,
  bids TEXT NOT NULL,
  asks TEXT NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tape_market (
  coin TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  funding TEXT NOT NULL,
  open_interest TEXT NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  PRIMARY KEY (coin, ts_ms)
);
CREATE TABLE IF NOT EXISTS tape_liquidations (
  id INTEGER PRIMARY KEY,
  ts_ms INTEGER NOT NULL,
  family TEXT NOT NULL,
  notional TEXT NOT NULL,
  prints INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS marks (
  coin TEXT PRIMARY KEY,
  mark TEXT NOT NULL,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS level_features (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  levels_version TEXT NOT NULL,
  coin TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  hold_class TEXT NOT NULL,
  weight TEXT NOT NULL,
  ema9 TEXT NOT NULL,
  ema20 TEXT NOT NULL,
  ema200 TEXT NOT NULL,
  dist9_pct TEXT NOT NULL,
  dist20_pct TEXT NOT NULL,
  dist200_pct TEXT NOT NULL,
  dist9_atr TEXT NOT NULL,
  dist20_atr TEXT NOT NULL,
  dist200_atr TEXT NOT NULL,
  stack TEXT NOT NULL,
  slope9 TEXT NOT NULL,
  slope20 TEXT NOT NULL,
  slope200 TEXT NOT NULL,
  atr TEXT NOT NULL,
  ema200_side TEXT NOT NULL,
  dist50_atr TEXT NOT NULL,
  dist100_atr TEXT NOT NULL,
  touches50 TEXT NOT NULL,
  touches100 TEXT NOT NULL,
  control_px TEXT NOT NULL,
  control_dist_atr TEXT NOT NULL,
  htf_conf_n TEXT NOT NULL,
  htf_conf_pct TEXT NOT NULL,
  fee_to_atr TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS level_events (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  levels_version TEXT NOT NULL,
  coin TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  level_type TEXT NOT NULL,
  level_px TEXT NOT NULL,
  kind TEXT NOT NULL,
  side TEXT NOT NULL,
  close_px TEXT NOT NULL,
  event_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS level_outcomes (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL,
  levels_version TEXT NOT NULL,
  coin TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  level_type TEXT NOT NULL,
  level_px TEXT NOT NULL,
  side TEXT NOT NULL,
  outcome TEXT NOT NULL,
  lookahead_bars INTEGER NOT NULL,
  event_key TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS resting_orders (
  id INTEGER PRIMARY KEY,
  variant INTEGER NOT NULL,
  coin TEXT NOT NULL,
  side TEXT NOT NULL,
  limit_px TEXT NOT NULL,
  qty TEXT NOT NULL,
  stop_px TEXT NOT NULL,
  liq_px TEXT NOT NULL,
  margin TEXT NOT NULL,
  fee TEXT NOT NULL,
  notional TEXT NOT NULL,
  placed_ts TEXT NOT NULL,
  placed_ms INTEGER NOT NULL,
  cycles_waited INTEGER NOT NULL,
  status TEXT NOT NULL,
  config_version TEXT NOT NULL,
  config_hash TEXT NOT NULL
);
"""


_LEVEL_FEATURE_ADDS = (
    "ema200_side",
    "dist50_atr",
    "dist100_atr",
    "touches50",
    "touches100",
    "control_px",
    "control_dist_atr",
    "htf_conf_n",
    "htf_conf_pct",
    "fee_to_atr",
)


_DECISION_ADDS = (
    ("event_tag", "TEXT NOT NULL DEFAULT ''"),
    ("trend_1h", "TEXT NOT NULL DEFAULT ''"),
    ("trend_4h", "TEXT NOT NULL DEFAULT ''"),
    ("agree_4h", "INTEGER NOT NULL DEFAULT 0"),
)


def _migrate_trades(conn: sqlite3.Connection) -> None:
    """Old ledgers recorded fills before maker and taker were distinguished."""
    have = {str(row[1]) for row in conn.execute("PRAGMA table_info(trades)")}
    if "liquidity" not in have:
        conn.execute("ALTER TABLE trades ADD COLUMN liquidity TEXT NOT NULL DEFAULT ''")


def _migrate_decisions(conn: sqlite3.Connection) -> None:
    """Old ledgers predate event_tag and the 1h/4h regime columns."""
    have = {str(row[1]) for row in conn.execute("PRAGMA table_info(decisions)")}
    for name, decl in _DECISION_ADDS:
        if name not in have:
            conn.execute(f"ALTER TABLE decisions ADD COLUMN {name} {decl}")


def _migrate_level_features(conn: sqlite3.Connection) -> None:
    """Old ledgers created the feature table before the context columns existed."""
    have = {str(row[1]) for row in conn.execute("PRAGMA table_info(level_features)")}
    for column in _LEVEL_FEATURE_ADDS:
        if column not in have:
            conn.execute(f"ALTER TABLE level_features ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")


class Ledger:
    def __init__(self, path: Path, version: str, config_hash: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.version = version
        self.config_hash = config_hash
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        _migrate_level_features(self.conn)
        _migrate_decisions(self.conn)
        _migrate_trades(self.conn)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    def _stamp(self) -> tuple[str, str]:
        return self.version, self.config_hash

    def meta_get(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        return str(row["value"])

    def meta_set(self, key: str, value: str) -> None:
        version, config_hash = self._stamp()
        self.conn.execute(
            """
            INSERT INTO meta (key, value, config_version, config_hash)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
              value = excluded.value,
              config_version = excluded.config_version,
              config_hash = excluded.config_hash
            """,
            (key, value, version, config_hash),
        )

    def insert_decision(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO decisions (
              ts, ts_ms, config_version, config_hash, coin, trend, entry_bias,
              quiet, crowded, extended, liq_freeze, funding, open_interest,
              mark, atr, range_pos, reasons, event_tag, trend_1h, trend_4h, agree_4h
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def insert_action(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO variant_actions (
              ts, ts_ms, config_version, config_hash, variant, coin, action, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def insert_trade(self, values: tuple[object, ...], liquidity: str = "") -> None:
        self.conn.execute(
            """
            INSERT INTO trades (
              ts, ts_ms, config_version, config_hash, variant, coin, side, action,
              qty, price, fee, notional, reason, realized_pnl, liquidity
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*values, liquidity),
        )

    def insert_position(self, values: tuple[object, ...]) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO positions (
              variant, coin, side, qty, entry_px, stop_px, liq_px, leverage,
              isolated_margin, initial_margin, fees, funding, opened_ts, opened_ms,
              closed_ts, status, close_reason, realized_pnl, last_funding_hour,
              config_version, config_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        return int(cur.lastrowid)

    def update_position_risk(
        self,
        row_id: int,
        isolated: str,
        funding: str,
        liq: str,
        hour: int,
        stop: str,
    ) -> None:
        self.conn.execute(
            """
            UPDATE positions
            SET isolated_margin = ?, funding = ?, liq_px = ?, last_funding_hour = ?,
                stop_px = ?
            WHERE id = ?
            """,
            (isolated, funding, liq, hour, stop, row_id),
        )

    def close_position_row(
        self,
        row_id: int,
        ts: str,
        reason: str,
        realized: str,
        isolated: str,
        funding: str,
        liq: str,
    ) -> None:
        self.conn.execute(
            """
            UPDATE positions
            SET status = 'closed', closed_ts = ?, close_reason = ?, realized_pnl = ?,
                isolated_margin = ?, funding = ?, liq_px = ?
            WHERE id = ?
            """,
            (ts, reason, realized, isolated, funding, liq, row_id),
        )

    def insert_funding(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO funding_payments (
              ts, ts_ms, config_version, config_hash, variant, coin, rate, payment, position_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def insert_equity(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO equity_snapshots (
              ts, ts_ms, config_version, config_hash, variant, equity, cash,
              realized, unrealized, halt_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def save_variant(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO variant_state (
              variant, cash, realized, day_key, day_start_equity, halt_reason,
              config_version, config_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(variant) DO UPDATE SET
              cash = excluded.cash,
              realized = excluded.realized,
              day_key = excluded.day_key,
              day_start_equity = excluded.day_start_equity,
              halt_reason = excluded.halt_reason,
              config_version = excluded.config_version,
              config_hash = excluded.config_hash
            """,
            values,
        )

    def insert_whale(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO whale_snapshots (
              ts, ts_ms, config_version, config_hash, coin, net_notional, net_change,
              cluster_px, cluster_notional, n_accounts, mark
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def insert_level_feature(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO level_features (
              ts, ts_ms, config_version, config_hash, levels_version, coin, timeframe,
              hold_class, weight, ema9, ema20, ema200, dist9_pct, dist20_pct, dist200_pct,
              dist9_atr, dist20_atr, dist200_atr, stack, slope9, slope20, slope200, atr,
              ema200_side, dist50_atr, dist100_atr, touches50, touches100,
              control_px, control_dist_atr, htf_conf_n, htf_conf_pct, fee_to_atr
            ) VALUES (
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            values,
        )

    def insert_level_event(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO level_events (
              ts, ts_ms, config_version, config_hash, levels_version, coin, timeframe,
              level_type, level_px, kind, side, close_px, event_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def insert_level_outcome(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO level_outcomes (
              ts, ts_ms, config_version, config_hash, levels_version, coin, timeframe,
              level_type, level_px, side, outcome, lookahead_bars, event_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def upsert_trade_path(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO trade_paths (
              variant, coin, side, opened_ms, closed_ms, intended_hold_s, actual_hold_s,
              mae_atr, mfe_atr, status, config_version, config_hash, levels_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(variant, coin, opened_ms) DO UPDATE SET
              closed_ms = excluded.closed_ms,
              actual_hold_s = excluded.actual_hold_s,
              mae_atr = excluded.mae_atr,
              mfe_atr = excluded.mfe_atr,
              status = excluded.status
            """,
            values,
        )

    def insert_tick(self, values: tuple[object, ...]) -> None:
        self.conn.execute(
            """
            INSERT INTO price_ticks (
              ts, ts_ms, config_version, config_hash, coin, mark
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            values,
        )

    def upsert_mark(self, coin: str, mark: str, ts: str, ts_ms: int) -> None:
        version, config_hash = self._stamp()
        self.conn.execute(
            """
            INSERT INTO marks (coin, mark, ts, ts_ms, config_version, config_hash)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(coin) DO UPDATE SET
              mark = excluded.mark,
              ts = excluded.ts,
              ts_ms = excluded.ts_ms,
              config_version = excluded.config_version,
              config_hash = excluded.config_hash
            """,
            (coin, mark, ts, ts_ms, version, config_hash),
        )

    def query(self, sql: str, args: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, args))

    def variant_row(self, variant: int | str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM variant_state WHERE variant = ?",
            (variant,),
        ).fetchone()

    def insert_resting(self, values: tuple[object, ...]) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO resting_orders (
              variant, coin, side, limit_px, qty, stop_px, liq_px, margin, fee, notional,
              placed_ts, placed_ms, cycles_waited, status, config_version, config_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        return int(cur.lastrowid)

    def update_resting(self, row_id: int, cycles: int, status: str) -> None:
        self.conn.execute(
            """
            UPDATE resting_orders
            SET cycles_waited = ?, status = ?
            WHERE id = ?
            """,
            (cycles, status, row_id),
        )

    def open_position_rows(self, variant: int | str) -> list[sqlite3.Row]:
        return self.query(
            "SELECT * FROM positions WHERE variant = ? AND status = 'open'",
            (variant,),
        )
