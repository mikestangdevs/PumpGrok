"""SQLite blotter for paper fills, gate decisions, and observed rate limits.

This file is separate from the hash-chained desk ledger. Amounts are decimal text.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

from pumpgrok.funnel.models import Position, TokenFacts, Trade
from pumpgrok.replay.clock import format_ts_utc

__all__ = ["Ledger"]

_FORWARD_TABLES = ("signal_calls", "smart_wallet_hits", "creator_seen")

_SELECT = {
    "signal_calls": (
        "SELECT id, price_at_call, max_price, min_price FROM signal_calls WHERE mint = ?"
    ),
    "smart_wallet_hits": (
        "SELECT id, price_at_call, max_price, min_price FROM smart_wallet_hits WHERE mint = ?"
    ),
    "creator_seen": (
        "SELECT id, price_at_call, max_price, min_price FROM creator_seen WHERE mint = ?"
    ),
}

_UPDATE = {
    "signal_calls": """
        UPDATE signal_calls SET
          price_at_call=?, last_price=?, last_price_ts=?, last_mark_ms=?,
          max_price=?, min_price=?, return_from_call=?, peak_return=?, trough_return=?
        WHERE id=?
    """,
    "smart_wallet_hits": """
        UPDATE smart_wallet_hits SET
          price_at_call=?, last_price=?, last_price_ts=?, last_mark_ms=?,
          max_price=?, min_price=?, return_from_call=?, peak_return=?, trough_return=?
        WHERE id=?
    """,
    "creator_seen": """
        UPDATE creator_seen SET
          price_at_call=?, last_price=?, last_price_ts=?, last_mark_ms=?,
          max_price=?, min_price=?, return_from_call=?, peak_return=?, trough_return=?
        WHERE id=?
    """,
}

_DUE = {
    "signal_calls": """
        SELECT mint FROM (
          SELECT mint, MIN(last_mark_ms) AS mark_ms FROM signal_calls GROUP BY mint
        ) WHERE mark_ms = 0 OR mark_ms <= ? ORDER BY mark_ms, mint
    """,
    "smart_wallet_hits": """
        SELECT mint FROM (
          SELECT mint, MIN(last_mark_ms) AS mark_ms FROM smart_wallet_hits GROUP BY mint
        ) WHERE mark_ms = 0 OR mark_ms <= ? ORDER BY mark_ms, mint
    """,
    "creator_seen": """
        SELECT mint FROM (
          SELECT mint, MIN(last_mark_ms) AS mark_ms FROM creator_seen GROUP BY mint
        ) WHERE mark_ms = 0 OR mark_ms <= ? ORDER BY mark_ms, mint
    """,
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (
  position_id TEXT PRIMARY KEY,
  mint TEXT NOT NULL,
  symbol TEXT NOT NULL,
  status TEXT NOT NULL,
  opened_ts TEXT NOT NULL,
  opened_ms INTEGER NOT NULL,
  closed_ts TEXT NOT NULL,
  tokens_original TEXT NOT NULL,
  tokens_remaining TEXT NOT NULL,
  cost_usd_original TEXT NOT NULL,
  cost_usd_remaining TEXT NOT NULL,
  entry_price TEXT NOT NULL,
  entry_liquidity_usd TEXT NOT NULL,
  last_price TEXT NOT NULL,
  peak_price TEXT NOT NULL,
  creator TEXT NOT NULL,
  creator_pct_entry TEXT NOT NULL,
  creator_pct_now TEXT NOT NULL,
  creator_checked_ms INTEGER NOT NULL,
  realized_pnl_usd TEXT NOT NULL,
  last_reason TEXT NOT NULL,
  stages_done INTEGER NOT NULL DEFAULT 1,
  entry_top_holder_pct TEXT NOT NULL DEFAULT '0',
  entry_lp_locked_pct TEXT NOT NULL DEFAULT '0',
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY,
  position_id TEXT NOT NULL,
  mint TEXT NOT NULL,
  symbol TEXT NOT NULL,
  side TEXT NOT NULL,
  ts TEXT NOT NULL,
  epoch_ms INTEGER NOT NULL,
  size_usd TEXT NOT NULL,
  fill_price TEXT NOT NULL,
  token_amount TEXT NOT NULL,
  fee_usd TEXT NOT NULL,
  slippage_usd TEXT NOT NULL,
  pnl_usd TEXT NOT NULL,
  reason TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS evaluations (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  epoch_ms INTEGER NOT NULL,
  mint TEXT NOT NULL,
  symbol TEXT NOT NULL,
  passed INTEGER NOT NULL,
  reasons TEXT NOT NULL,
  signal_weight TEXT NOT NULL,
  price_usd TEXT NOT NULL,
  volume_m5_usd TEXT NOT NULL,
  lp_locked_pct TEXT NOT NULL,
  top10_holder_pct TEXT NOT NULL,
  sniper_bundle_pct TEXT NOT NULL,
  insider_network_pct TEXT NOT NULL DEFAULT '',
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS rate_limits (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  host TEXT NOT NULL,
  status INTEGER NOT NULL,
  limit_header TEXT NOT NULL,
  remaining_header TEXT NOT NULL,
  retry_after TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  note TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS signal_calls (
  id INTEGER PRIMARY KEY,
  caller TEXT NOT NULL,
  mint TEXT NOT NULL,
  called_ts TEXT NOT NULL,
  called_ms INTEGER NOT NULL,
  configured_weight TEXT NOT NULL,
  price_at_call TEXT NOT NULL,
  last_price TEXT NOT NULL,
  last_price_ts TEXT NOT NULL,
  last_mark_ms INTEGER NOT NULL,
  max_price TEXT NOT NULL,
  min_price TEXT NOT NULL,
  return_from_call TEXT NOT NULL,
  peak_return TEXT NOT NULL,
  trough_return TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS smart_wallet_hits (
  id INTEGER PRIMARY KEY,
  wallet TEXT NOT NULL,
  mint TEXT NOT NULL,
  called_ts TEXT NOT NULL,
  called_ms INTEGER NOT NULL,
  selling INTEGER NOT NULL,
  price_at_call TEXT NOT NULL,
  last_price TEXT NOT NULL,
  last_price_ts TEXT NOT NULL,
  last_mark_ms INTEGER NOT NULL,
  max_price TEXT NOT NULL,
  min_price TEXT NOT NULL,
  return_from_call TEXT NOT NULL,
  peak_return TEXT NOT NULL,
  trough_return TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS creator_seen (
  id INTEGER PRIMARY KEY,
  creator TEXT NOT NULL,
  mint TEXT NOT NULL,
  called_ts TEXT NOT NULL,
  called_ms INTEGER NOT NULL,
  rugged INTEGER NOT NULL,
  price_at_call TEXT NOT NULL,
  last_price TEXT NOT NULL,
  last_price_ts TEXT NOT NULL,
  last_mark_ms INTEGER NOT NULL,
  max_price TEXT NOT NULL,
  min_price TEXT NOT NULL,
  return_from_call TEXT NOT NULL,
  peak_return TEXT NOT NULL,
  trough_return TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS judge_notes (
  id INTEGER PRIMARY KEY,
  mint TEXT NOT NULL,
  called_ts TEXT NOT NULL,
  called_ms INTEGER NOT NULL,
  organic TEXT NOT NULL,
  late TEXT NOT NULL,
  exit_risk TEXT NOT NULL,
  take TEXT NOT NULL,
  realized_take TEXT NOT NULL,
  realized_exit_risk TEXT NOT NULL,
  realized_late TEXT NOT NULL,
  realized_organic TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS lab_observations (
  id INTEGER PRIMARY KEY,
  mint TEXT NOT NULL,
  symbol TEXT NOT NULL,
  ts TEXT NOT NULL,
  epoch_ms INTEGER NOT NULL,
  passed INTEGER NOT NULL,
  reasons TEXT NOT NULL,
  price_usd TEXT NOT NULL,
  total_holders TEXT NOT NULL,
  holders_growth TEXT NOT NULL,
  largest_holder_pct TEXT NOT NULL,
  insider_group_size TEXT NOT NULL,
  insider_network_pct TEXT NOT NULL,
  creator_token_count TEXT NOT NULL,
  token_flags TEXT NOT NULL,
  clone_name INTEGER NOT NULL,
  btc_1h TEXT NOT NULL,
  sol_1h TEXT NOT NULL,
  graduations_per_hour TEXT NOT NULL,
  eval_slot TEXT NOT NULL,
  runup_pct TEXT NOT NULL,
  normalized_name TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT '',
  insider_state TEXT NOT NULL DEFAULT '',
  graph_insiders TEXT NOT NULL DEFAULT '',
  deepest_pool_usd TEXT NOT NULL DEFAULT '',
  onchain_quote_sol TEXT NOT NULL DEFAULT '',
  top10_with_pool TEXT NOT NULL DEFAULT '',
  top10_without_pool TEXT NOT NULL DEFAULT '',
  onchain_lp_burned TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS forward_marks (
  id INTEGER PRIMARY KEY,
  mint TEXT NOT NULL,
  eval_ms INTEGER NOT NULL,
  horizon_s INTEGER NOT NULL,
  due_ms INTEGER NOT NULL,
  price_usd TEXT NOT NULL,
  ts TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS holder_samples (
  id INTEGER PRIMARY KEY,
  mint TEXT NOT NULL,
  address TEXT NOT NULL,
  pct TEXT NOT NULL,
  epoch_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS position_marks (
  id INTEGER PRIMARY KEY,
  position_id TEXT NOT NULL,
  mint TEXT NOT NULL,
  poll_ts TEXT NOT NULL,
  poll_ms INTEGER NOT NULL,
  price_usd TEXT,
  latency_ms INTEGER,
  pair_created_at INTEGER,
  price_change TEXT,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS position_marks_position
  ON position_marks(position_id, poll_ms);
CREATE TABLE IF NOT EXISTS ws_gaps (
  id INTEGER PRIMARY KEY,
  disconnected_at TEXT NOT NULL,
  disconnected_ms INTEGER NOT NULL,
  reconnected_at TEXT NOT NULL,
  reconnected_ms INTEGER NOT NULL,
  duration_ms INTEGER NOT NULL,
  reason TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS missed_migrations (
  id INTEGER PRIMARY KEY,
  mint TEXT NOT NULL,
  migrated_at TEXT NOT NULL,
  migrated_ms INTEGER NOT NULL,
  source TEXT NOT NULL,
  gap_id INTEGER NOT NULL DEFAULT 0,
  config_version TEXT NOT NULL DEFAULT '',
  UNIQUE (mint, migrated_ms, source)
);
CREATE TABLE IF NOT EXISTS shadow_exits (
  id INTEGER PRIMARY KEY,
  position_id TEXT NOT NULL,
  mint TEXT NOT NULL,
  epoch_ms INTEGER NOT NULL,
  reason TEXT NOT NULL,
  flat_fill_price TEXT NOT NULL,
  flat_slippage_bps INTEGER NOT NULL,
  flat_proceeds_usd TEXT NOT NULL,
  token_amount TEXT NOT NULL,
  quote_status TEXT,
  quote_out_amount TEXT,
  quote_implied_price TEXT,
  quote_impact_bps TEXT,
  delta_price TEXT,
  delta_proceeds_usd TEXT,
  delta_bps TEXT,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pullback_watches (
  id INTEGER PRIMARY KEY,
  mint TEXT NOT NULL,
  config_version TEXT NOT NULL,
  status TEXT NOT NULL,
  started_ms INTEGER NOT NULL,
  high_price TEXT NOT NULL,
  liquidity_at_high TEXT NOT NULL,
  last_price TEXT NOT NULL,
  last_liquidity TEXT NOT NULL,
  snapshot_json TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  updated_ms INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS pullback_one_watch
  ON pullback_watches(mint, config_version) WHERE status = 'watching';
CREATE TABLE IF NOT EXISTS ct_features (
  id INTEGER PRIMARY KEY,
  mint TEXT NOT NULL,
  ts TEXT NOT NULL,
  epoch_ms INTEGER NOT NULL,
  config_version TEXT NOT NULL DEFAULT '',
  caller_hits TEXT NOT NULL DEFAULT '',
  social_text TEXT NOT NULL DEFAULT '',
  judge_take TEXT NOT NULL DEFAULT '',
  judge_organic TEXT NOT NULL DEFAULT '',
  judge_late TEXT NOT NULL DEFAULT '',
  judge_exit_risk TEXT NOT NULL DEFAULT '',
  narrative_text TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sleeve_books (
  config_version TEXT PRIMARY KEY,
  sleeve_id TEXT NOT NULL,
  paper_equity_usd TEXT NOT NULL,
  realized_pnl_usd TEXT NOT NULL,
  day TEXT NOT NULL,
  day_pnl_usd TEXT NOT NULL,
  halted INTEGER NOT NULL DEFAULT 0
);
"""


class Ledger:
    """Append-only trades and evaluations, with one row per open or closed position."""

    def __init__(
        self,
        path: Path,
        *,
        config_version: str = "",
        count_versions: tuple[str, ...] = (),
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.config_version = config_version
        self.count_versions = count_versions
        self._db: sqlite3.Connection | None = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        self._migrate()
        self._db.commit()

    def _migrate(self) -> None:
        cols = {str(row[1]) for row in self._conn().execute("PRAGMA table_info(positions)")}
        if "stages_done" not in cols:
            self._conn().execute(
                "ALTER TABLE positions ADD COLUMN stages_done INTEGER NOT NULL DEFAULT 1"
            )
        if "entry_top_holder_pct" not in cols:
            self._conn().execute(
                "ALTER TABLE positions ADD COLUMN entry_top_holder_pct TEXT NOT NULL DEFAULT '0'"
            )
        if "entry_lp_locked_pct" not in cols:
            self._conn().execute(
                "ALTER TABLE positions ADD COLUMN entry_lp_locked_pct TEXT NOT NULL DEFAULT '0'"
            )
        for table in (
            "positions",
            "trades",
            "evaluations",
            "rate_limits",
            "notes",
            "signal_calls",
            "smart_wallet_hits",
            "creator_seen",
            "judge_notes",
        ):
            self._add_text(table, "config_version")
        self._add_text("evaluations", "insider_network_pct")
        cols = {str(row[1]) for row in self._conn().execute("PRAGMA table_info(positions)")}
        if "empty_pair_streak" not in cols:
            self._conn().execute(
                "ALTER TABLE positions ADD COLUMN empty_pair_streak INTEGER NOT NULL DEFAULT 0"
            )
        self._add_text("positions", "entry_quote_reserve_sol")
        self._add_text("positions", "last_liquidity_usd")
        self._add_text("positions", "last_quote_reserve_sol")
        cols = {str(row[1]) for row in self._conn().execute("PRAGMA table_info(positions)")}
        if "sample_ms" not in cols:
            self._conn().execute(
                "ALTER TABLE positions ADD COLUMN sample_ms INTEGER NOT NULL DEFAULT 0"
            )
        self._conn().execute("DROP INDEX IF EXISTS positions_one_open_mint")
        self._conn().execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS positions_one_open_mint_version
            ON positions(mint, config_version) WHERE status = 'open'
            """
        )

    def _add_text(self, table: str, column: str) -> None:
        cols = {str(row[1]) for row in self._conn().execute(f"PRAGMA table_info({table})")}
        if column in cols:
            return
        self._conn().execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")

    @classmethod
    def read(
        cls, path: Path, *, config_version: str = "", count_versions: tuple[str, ...] = ()
    ) -> Ledger:
        """Open an existing blotter without writing. The schema must already exist."""
        ledger = cls.__new__(cls)
        ledger.path = path
        ledger.config_version = config_version
        ledger.count_versions = count_versions
        uri = "file:" + quote(path.resolve().as_posix()) + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        ledger._db = connection
        return ledger

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def next_position_id(self) -> str:
        row = self._conn().execute("SELECT COUNT(*) AS n FROM positions").fetchone()
        count = int(row["n"]) if row is not None else 0
        return f"p{count + 1:06d}"

    def save_position(self, pos: Position) -> None:
        self._conn().execute(
            """
            INSERT INTO positions (
              position_id, mint, symbol, status, opened_ts, opened_ms, closed_ts,
              tokens_original, tokens_remaining, cost_usd_original, cost_usd_remaining,
              entry_price, entry_liquidity_usd, last_price, peak_price, creator,
              creator_pct_entry, creator_pct_now, creator_checked_ms, realized_pnl_usd,
              last_reason, stages_done, entry_top_holder_pct, entry_lp_locked_pct,
              config_version, empty_pair_streak, entry_quote_reserve_sol,
              last_liquidity_usd, last_quote_reserve_sol, sample_ms
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(position_id) DO UPDATE SET
              status=excluded.status, closed_ts=excluded.closed_ts,
              tokens_original=excluded.tokens_original,
              tokens_remaining=excluded.tokens_remaining,
              cost_usd_original=excluded.cost_usd_original,
              cost_usd_remaining=excluded.cost_usd_remaining,
              entry_price=excluded.entry_price,
              last_price=excluded.last_price, peak_price=excluded.peak_price,
              creator_pct_now=excluded.creator_pct_now,
              creator_checked_ms=excluded.creator_checked_ms,
              realized_pnl_usd=excluded.realized_pnl_usd, last_reason=excluded.last_reason,
              stages_done=excluded.stages_done,
              empty_pair_streak=excluded.empty_pair_streak,
              last_liquidity_usd=excluded.last_liquidity_usd,
              last_quote_reserve_sol=excluded.last_quote_reserve_sol,
              sample_ms=excluded.sample_ms
            """,
            _position_row(pos),
        )
        self._conn().commit()

    def add_trade(self, trade: Trade, *, config_version: str | None = None) -> None:
        pnl = "" if trade.pnl_usd is None else _text(trade.pnl_usd)
        version = self.config_version if config_version is None else config_version
        self._conn().execute(
            """
            INSERT INTO trades (
              position_id, mint, symbol, side, ts, epoch_ms, size_usd, fill_price,
              token_amount, fee_usd, slippage_usd, pnl_usd, reason, config_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                trade.position_id,
                trade.mint,
                trade.symbol,
                trade.side,
                trade.ts,
                trade.epoch_ms,
                _text(trade.size_usd),
                _text(trade.fill_price),
                _text(trade.token_amount),
                _text(trade.fee_usd),
                _text(trade.slippage_usd),
                pnl,
                trade.reason,
                version,
            ),
        )
        self._conn().commit()

    def add_evaluation(
        self,
        *,
        ts: str,
        epoch_ms: int,
        facts: TokenFacts,
        passed: bool,
        reasons: tuple[str, ...],
        weight: Decimal | None,
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO evaluations (
              ts, epoch_ms, mint, symbol, passed, reasons, signal_weight, price_usd,
              volume_m5_usd, lp_locked_pct, top10_holder_pct, sniper_bundle_pct,
              insider_network_pct, config_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                ts,
                epoch_ms,
                facts.mint,
                facts.symbol,
                1 if passed else 0,
                ";".join(reasons),
                "" if weight is None else _text(weight),
                _opt(facts.price_usd),
                _opt(facts.volume_m5_usd),
                _opt(facts.lp_locked_pct),
                _opt(facts.top10_holder_pct),
                _opt(facts.insider_network_pct),
                _opt(facts.insider_network_pct),
                self.config_version,
            ),
        )
        self._conn().commit()

    def add_rate(
        self,
        ts: str,
        *,
        host: str,
        status: int,
        limit_header: str,
        remaining: str,
        retry_after: str,
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO rate_limits (
              ts, host, status, limit_header, remaining_header, retry_after, config_version
            )
            VALUES (?,?,?,?,?,?,?)
            """,
            (
                ts,
                host,
                status,
                limit_header[:40],
                remaining[:40],
                retry_after[:40],
                self.config_version,
            ),
        )
        self._conn().commit()

    def add_note(self, ts: str, note: str) -> None:
        self._conn().execute(
            "INSERT INTO notes (ts, note, config_version) VALUES (?, ?, ?)",
            (ts, note[:200], self.config_version),
        )
        self._conn().commit()

    def open_positions(self) -> list[Position]:
        rows = self._conn().execute(
            "SELECT * FROM positions WHERE status = 'open' ORDER BY opened_ms, position_id"
        )
        return [_position(row) for row in rows]

    def closed_positions(self) -> list[Position]:
        rows = self._conn().execute(
            "SELECT * FROM positions WHERE status = 'closed' ORDER BY closed_ts, opened_ms"
        )
        return self._match_version([_position(row) for row in rows])

    def last_eval_ms(self, mint: str) -> int | None:
        rows = self._conn().execute(
            "SELECT epoch_ms, config_version FROM evaluations WHERE mint = ?",
            (mint,),
        )
        found = [
            int(row["epoch_ms"]) for row in rows if self._same_version(str(row["config_version"]))
        ]
        if not found:
            return None
        return max(found)

    def realized_on(self, day: str) -> Decimal:
        """Sum sell pnl whose timestamp starts with the UTC day."""
        rows = self._conn().execute(
            """
            SELECT pnl_usd, config_version FROM trades
            WHERE side = 'sell' AND ts LIKE ? AND pnl_usd != ''
            """,
            (f"{day}%",),
        )
        total = Decimal(0)
        for row in rows:
            if self._same_version(str(row["config_version"])):
                total += Decimal(str(row["pnl_usd"]))
        return total

    def realized_for(self, day: str, version: str) -> Decimal:
        """Sell pnl for one sleeve on one UTC day. Other sleeves are not included.

        The session stamps exit rows with its own config version. The position
        row carries the sleeve version, so attribution follows the position.
        """
        rows = self._conn().execute(
            """
            SELECT trades.pnl_usd AS pnl_usd
            FROM trades
            JOIN positions ON positions.position_id = trades.position_id
            WHERE trades.side = 'sell'
              AND trades.ts LIKE ?
              AND trades.pnl_usd != ''
              AND positions.config_version = ?
            """,
            (f"{day}%", version),
        )
        return sum((Decimal(str(row["pnl_usd"])) for row in rows), start=Decimal(0))

    def realized_version(self, version: str) -> Decimal:
        """Cumulative realized pnl for one config version."""
        rows = self._conn().execute(
            """
            SELECT realized_pnl_usd FROM positions
            WHERE status = 'closed' AND config_version = ?
            """,
            (version,),
        )
        return sum((Decimal(str(row["realized_pnl_usd"])) for row in rows), start=Decimal(0))

    def add_watch(
        self,
        *,
        mint: str,
        config_version: str,
        started_ms: int,
        high: Decimal,
        liquidity: Decimal,
        snapshot: str,
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO pullback_watches (
              mint, config_version, status, started_ms, high_price, liquidity_at_high,
              last_price, last_liquidity, snapshot_json, reason, updated_ms
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                mint,
                config_version,
                "watching",
                started_ms,
                _text(high),
                _text(liquidity),
                _text(high),
                _text(liquidity),
                snapshot,
                "waiting",
                started_ms,
            ),
        )
        self._conn().commit()

    def watch_exists(self, mint: str, config_version: str) -> bool:
        row = (
            self._conn()
            .execute(
                """
            SELECT 1 AS hit FROM pullback_watches
            WHERE mint = ? AND config_version = ? LIMIT 1
            """,
                (mint, config_version),
            )
            .fetchone()
        )
        return row is not None

    def watching(self, config_version: str) -> list[sqlite3.Row]:
        return list(
            self._conn().execute(
                """
                SELECT * FROM pullback_watches
                WHERE status = 'watching' AND config_version = ?
                ORDER BY id
                """,
                (config_version,),
            )
        )

    def update_watch(
        self,
        row_id: int,
        *,
        status: str,
        high: Decimal,
        liquidity_at_high: Decimal,
        last_price: Decimal,
        last_liquidity: Decimal,
        reason: str,
        now_ms: int,
    ) -> None:
        self._conn().execute(
            """
            UPDATE pullback_watches SET
              status=?, high_price=?, liquidity_at_high=?, last_price=?,
              last_liquidity=?, reason=?, updated_ms=?
            WHERE id=?
            """,
            (
                status,
                _text(high),
                _text(liquidity_at_high),
                _text(last_price),
                _text(last_liquidity),
                reason[:80],
                now_ms,
                row_id,
            ),
        )
        self._conn().commit()

    def add_ct_feature(
        self,
        *,
        mint: str,
        ts: str,
        epoch_ms: int,
        config_version: str,
        caller_hits: str,
        social_text: str,
        judge_take: str,
        judge_organic: str,
        judge_late: str,
        judge_exit_risk: str,
        narrative: str,
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO ct_features (
              mint, ts, epoch_ms, config_version, caller_hits, social_text,
              judge_take, judge_organic, judge_late, judge_exit_risk, narrative_text
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                mint,
                ts,
                epoch_ms,
                config_version,
                caller_hits[:200],
                social_text[:200],
                judge_take[:40],
                judge_organic[:40],
                judge_late[:40],
                judge_exit_risk[:40],
                narrative[:200],
            ),
        )
        self._conn().commit()

    def save_sleeve_book(
        self,
        *,
        config_version: str,
        sleeve_id: str,
        equity: Decimal,
        realized: Decimal,
        day: str,
        day_pnl: Decimal,
        halted: bool,
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO sleeve_books (
              config_version, sleeve_id, paper_equity_usd, realized_pnl_usd,
              day, day_pnl_usd, halted
            ) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(config_version) DO UPDATE SET
              sleeve_id=excluded.sleeve_id,
              paper_equity_usd=excluded.paper_equity_usd,
              realized_pnl_usd=excluded.realized_pnl_usd,
              day=excluded.day,
              day_pnl_usd=excluded.day_pnl_usd,
              halted=excluded.halted
            """,
            (
                config_version,
                sleeve_id,
                _text(equity),
                _text(realized),
                day,
                _text(day_pnl),
                1 if halted else 0,
            ),
        )
        self._conn().commit()

    def day_halt_latched(self, version: str, day: str) -> bool:
        """True when this book already halted on this UTC day.

        The row is one per config version. A different ``day`` is the next
        bot day, so yesterday's flag does not carry over.
        """
        row = (
            self._conn()
            .execute(
                "SELECT day, halted FROM sleeve_books WHERE config_version = ?",
                (version,),
            )
            .fetchone()
        )
        if row is None:
            return False
        return str(row["day"]) == day and int(row["halted"]) == 1

    def position_mark_path(self, position_id: str) -> list[tuple[int, Decimal]]:
        """Prices from ``position_marks`` only. Lab ``forward_marks`` are omitted."""
        rows = self._conn().execute(
            """
            SELECT poll_ms, price_usd FROM position_marks
            WHERE position_id = ? AND price_usd IS NOT NULL
            ORDER BY poll_ms
            """,
            (position_id,),
        )
        return [(int(row["poll_ms"]), Decimal(str(row["price_usd"]))) for row in rows]

    def price_path(self, position_id: str, mint: str, after_ms: int) -> list[tuple[int, Decimal]]:
        """Position marks, or forward marks when the position has no path.

        The exit replay does not call this. It uses ``position_mark_path`` so a
        1h/3h/6h/24h lab horizon cannot stand in for the poll path.
        """
        path = self.position_mark_path(position_id)
        if path:
            return path
        forward = self._conn().execute(
            """
            SELECT due_ms, price_usd FROM forward_marks
            WHERE mint = ? AND due_ms >= ? AND price_usd != ''
            ORDER BY due_ms
            """,
            (mint, after_ms),
        )
        return [(int(row["due_ms"]), Decimal(str(row["price_usd"]))) for row in forward]

    def version_bounds(self) -> tuple[int | None, int | None]:
        """First and last epoch ms stamped with this config version."""
        stamps: list[int] = []
        queries = (
            "SELECT epoch_ms AS ms, config_version FROM evaluations",
            "SELECT opened_ms AS ms, config_version FROM positions",
            "SELECT epoch_ms AS ms, config_version FROM trades",
        )
        for sql in queries:
            for row in self._conn().execute(sql):
                if self._same_version(str(row["config_version"])):
                    stamps.append(int(row["ms"]))
        if not stamps:
            return None, None
        return min(stamps), max(stamps)

    def _same_version(self, stored: str) -> bool:
        if self.count_versions:
            return stored in self.count_versions
        if not self.config_version:
            return True
        return stored == self.config_version

    def _match_version(self, positions: list[Position]) -> list[Position]:
        if self.count_versions:
            return [pos for pos in positions if pos.config_version in self.count_versions]
        if not self.config_version:
            return positions
        return [pos for pos in positions if pos.config_version == self.config_version]

    def rejection_counts(self) -> list[tuple[str, int]]:
        rows = self._conn().execute(
            "SELECT reasons, config_version FROM evaluations WHERE passed = 0"
        )
        counts: dict[str, int] = {}
        for row in rows:
            if not self._same_version(str(row["config_version"])):
                continue
            for part in str(row["reasons"]).split(";"):
                if part and part != "passed":
                    counts[part] = counts.get(part, 0) + 1
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return ranked

    def rate_summary(self) -> list[tuple[str, int, int, str]]:
        """Host, status, count, and the lowest remaining header seen."""
        rows = self._conn().execute(
            """
            SELECT host, status, COUNT(*) AS n, MIN(remaining_header) AS remaining
            FROM rate_limits GROUP BY host, status ORDER BY host, status
            """
        )
        return [
            (str(row["host"]), int(row["status"]), int(row["n"]), str(row["remaining"]))
            for row in rows
        ]

    def add_signal_call(
        self,
        *,
        caller: str,
        mint: str,
        ts: str,
        epoch_ms: int,
        configured_weight: Decimal,
    ) -> None:
        """Append one external call. Forward prices start empty."""
        self._conn().execute(
            """
            INSERT INTO signal_calls (
              caller, mint, called_ts, called_ms, configured_weight, price_at_call,
              last_price, last_price_ts, last_mark_ms, max_price, min_price,
              return_from_call, peak_return, trough_return, config_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                caller,
                mint,
                ts,
                epoch_ms,
                _text(configured_weight),
                "",
                "",
                "",
                0,
                "",
                "",
                "",
                "",
                "",
                self.config_version,
            ),
        )
        self._conn().commit()

    def add_smart_hit(
        self, *, wallet: str, mint: str, ts: str, epoch_ms: int, selling: bool
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO smart_wallet_hits (
              wallet, mint, called_ts, called_ms, selling, price_at_call, last_price,
              last_price_ts, last_mark_ms, max_price, min_price, return_from_call,
              peak_return, trough_return, config_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                wallet,
                mint,
                ts,
                epoch_ms,
                1 if selling else 0,
                "",
                "",
                "",
                0,
                "",
                "",
                "",
                "",
                "",
                self.config_version,
            ),
        )
        self._conn().commit()

    def note_creator(
        self, *, creator: str, mint: str, ts: str, epoch_ms: int, rugged: bool
    ) -> None:
        row = (
            self._conn()
            .execute(
                "SELECT id FROM creator_seen WHERE creator = ? AND mint = ?",
                (creator, mint),
            )
            .fetchone()
        )
        if row is not None:
            return
        self._conn().execute(
            """
            INSERT INTO creator_seen (
              creator, mint, called_ts, called_ms, rugged, price_at_call, last_price,
              last_price_ts, last_mark_ms, max_price, min_price, return_from_call,
              peak_return, trough_return, config_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                creator,
                mint,
                ts,
                epoch_ms,
                1 if rugged else 0,
                "",
                "",
                "",
                0,
                "",
                "",
                "",
                "",
                "",
                self.config_version,
            ),
        )
        self._conn().commit()

    def add_judge(
        self,
        *,
        mint: str,
        ts: str,
        epoch_ms: int,
        organic: Decimal,
        late: Decimal,
        exit_risk: Decimal,
        take: Decimal,
        config_version: str | None = None,
    ) -> None:
        version = self.config_version if config_version is None else config_version
        self._conn().execute(
            """
            INSERT INTO judge_notes (
              mint, called_ts, called_ms, organic, late, exit_risk, take,
              realized_take, realized_exit_risk, realized_late, realized_organic,
              config_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                mint,
                ts,
                epoch_ms,
                _text(organic),
                _text(late),
                _text(exit_risk),
                _text(take),
                "",
                "",
                "",
                "",
                version,
            ),
        )
        self._conn().commit()

    def realize_judge(self, mint: str, flags: tuple[int, int, int, int]) -> None:
        """Fill realized outcomes on judge rows that do not have them yet."""
        take, exit_risk, late, organic = flags
        self._conn().execute(
            """
            UPDATE judge_notes SET
              realized_take=?, realized_exit_risk=?, realized_late=?, realized_organic=?
            WHERE mint = ? AND realized_take = ''
            """,
            (str(take), str(exit_risk), str(late), str(organic), mint),
        )
        self._conn().commit()

    def judge_notes(self) -> list[sqlite3.Row]:
        return list(self._conn().execute("SELECT * FROM judge_notes ORDER BY id"))

    def mark_signal_mint(self, mint: str, price: Decimal, ts: str, now_ms: int) -> None:
        """First price is the baseline. A later price fills the forward return."""
        if price <= 0:
            return
        changed = False
        for table in _FORWARD_TABLES:
            changed = self._mark_table(table, mint, price, ts=ts, now_ms=now_ms) or changed
        if changed:
            self._conn().commit()

    def signal_mints_due(self, now_ms: int, poll_seconds: int, limit: int) -> list[str]:
        """Mints whose forward price is missing or older than the poll gap."""
        if limit <= 0:
            return []
        cutoff = now_ms - poll_seconds * 1000
        found: list[str] = []
        seen: set[str] = set()
        for table in _FORWARD_TABLES:
            for mint in self._due_mints(table, cutoff):
                if mint in seen:
                    continue
                seen.add(mint)
                found.append(mint)
                if len(found) >= limit:
                    return found
        return found

    def _mark_table(self, table: str, mint: str, price: Decimal, *, ts: str, now_ms: int) -> bool:
        rows = self._conn().execute(_SELECT[table], (mint,)).fetchall()
        for row in rows:
            self._conn().execute(_UPDATE[table], _signal_mark(row, price, ts, now_ms))
        return bool(rows)

    def _due_mints(self, table: str, cutoff: int) -> list[str]:
        rows = self._conn().execute(_DUE[table], (cutoff,))
        return [str(row["mint"]) for row in rows]

    def signal_caller_stats(self) -> list[tuple[str, Decimal, int, int, Decimal | None]]:
        """Caller, latest configured weight, count, priced count, mean forward return."""
        rows = self._conn().execute(
            "SELECT caller, configured_weight, return_from_call FROM signal_calls ORDER BY id"
        )
        buckets: dict[str, list[tuple[str, str]]] = {}
        for row in rows:
            buckets.setdefault(str(row["caller"]), []).append(
                (str(row["configured_weight"]), str(row["return_from_call"]))
            )
        return [_caller_stat(caller, items) for caller, items in sorted(buckets.items())]

    def add_lab(
        self,
        *,
        mint: str,
        symbol: str,
        ts: str,
        epoch_ms: int,
        passed: bool,
        reasons: tuple[str, ...],
        price: Decimal | None,
        total_holders: int | None,
        holders_growth: Decimal | None,
        largest_holder_pct: Decimal | None,
        insider_group_size: int | None,
        insider_network_pct: Decimal | None,
        creator_token_count: int | None,
        token_flags: str,
        clone_name: bool,
        btc_1h: Decimal | None,
        sol_1h: Decimal | None,
        graduations: int | None,
        eval_slot: int | None,
        runup_pct: Decimal | None,
        normalized_name: str,
        insider_state: str = "",
        graph_insiders: int | None = None,
        deepest_pool_usd: Decimal | None = None,
        onchain_quote_sol: Decimal | None = None,
        top10_with_pool: Decimal | None = None,
        top10_without_pool: Decimal | None = None,
        onchain_lp_burned: bool | None = None,
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO lab_observations (
              mint, symbol, ts, epoch_ms, passed, reasons, price_usd, total_holders,
              holders_growth, largest_holder_pct, insider_group_size, insider_network_pct,
              creator_token_count, token_flags, clone_name, btc_1h, sol_1h,
              graduations_per_hour, eval_slot, runup_pct, normalized_name, config_version,
              insider_state, graph_insiders, deepest_pool_usd, onchain_quote_sol,
              top10_with_pool, top10_without_pool, onchain_lp_burned
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                mint,
                symbol,
                ts,
                epoch_ms,
                1 if passed else 0,
                ";".join(reasons),
                _opt(price),
                "" if total_holders is None else str(total_holders),
                _opt(holders_growth),
                _opt(largest_holder_pct),
                "" if insider_group_size is None else str(insider_group_size),
                _opt(insider_network_pct),
                "" if creator_token_count is None else str(creator_token_count),
                token_flags,
                1 if clone_name else 0,
                _opt(btc_1h),
                _opt(sol_1h),
                "" if graduations is None else str(graduations),
                "" if eval_slot is None else str(eval_slot),
                _opt(runup_pct),
                normalized_name,
                self.config_version,
                insider_state,
                "" if graph_insiders is None else str(graph_insiders),
                _opt(deepest_pool_usd),
                _opt(onchain_quote_sol),
                _opt(top10_with_pool),
                _opt(top10_without_pool),
                "" if onchain_lp_burned is None else ("1" if onchain_lp_burned else "0"),
            ),
        )
        self._conn().commit()

    def schedule_forward(self, mint: str, eval_ms: int, horizons: tuple[int, ...]) -> None:
        for horizon in horizons:
            self._conn().execute(
                """
                INSERT INTO forward_marks (
                  mint, eval_ms, horizon_s, due_ms, price_usd, ts, config_version
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (mint, eval_ms, horizon, eval_ms + horizon * 1000, "", "", self.config_version),
            )
        self._conn().commit()

    def due_forward(self, now_ms: int, limit: int) -> list[tuple[int, str]]:
        rows = self._conn().execute(
            """
            SELECT id, mint FROM forward_marks
            WHERE due_ms <= ? AND price_usd = '' AND config_version = ?
            ORDER BY due_ms LIMIT ?
            """,
            (now_ms, self.config_version, limit),
        )
        return [(int(row["id"]), str(row["mint"])) for row in rows]

    def fill_forward(self, row_id: int, price: Decimal, ts: str) -> None:
        self._conn().execute(
            "UPDATE forward_marks SET price_usd = ?, ts = ? WHERE id = ?",
            (_text(price), ts, row_id),
        )
        self._conn().commit()

    def lab_rows(self) -> list[sqlite3.Row]:
        rows = self._conn().execute(
            "SELECT * FROM lab_observations WHERE config_version = ? ORDER BY epoch_ms",
            (self.config_version,),
        )
        return list(rows)

    def forward_rows(self) -> list[sqlite3.Row]:
        rows = self._conn().execute(
            "SELECT * FROM forward_marks WHERE config_version = ? ORDER BY eval_ms, horizon_s",
            (self.config_version,),
        )
        return list(rows)

    def prior_runners(self) -> list[tuple[str, Decimal]]:
        rows = self._conn().execute(
            """
            SELECT normalized_name, runup_pct FROM lab_observations
            WHERE config_version = ? AND runup_pct != ''
            """,
            (self.config_version,),
        )
        found: list[tuple[str, Decimal]] = []
        for row in rows:
            found.append((str(row["normalized_name"]), Decimal(str(row["runup_pct"]))))
        return found

    def previous_holders(self, mint: str) -> int | None:
        row = (
            self._conn()
            .execute(
                """
            SELECT total_holders FROM lab_observations
            WHERE mint = ? AND config_version = ? AND total_holders != ''
            ORDER BY epoch_ms DESC LIMIT 1
            """,
                (mint, self.config_version),
            )
            .fetchone()
        )
        if row is None:
            return None
        return int(row["total_holders"])

    def add_holder_sample(self, mint: str, address: str, pct: Decimal, epoch_ms: int) -> None:
        self._conn().execute(
            """
            INSERT INTO holder_samples (mint, address, pct, epoch_ms, config_version)
            VALUES (?,?,?,?,?)
            """,
            (mint, address, _text(pct), epoch_ms, self.config_version),
        )
        self._conn().commit()

    def holder_drop(self, mint: str, address: str, now_ms: int, window_ms: int) -> Decimal | None:
        """Largest drop versus a sample of this holder inside the window, in percentage points."""
        rows = self._conn().execute(
            """
            SELECT pct FROM holder_samples
            WHERE mint = ? AND address = ? AND epoch_ms >= ? AND epoch_ms < ?
              AND config_version = ?
            """,
            (mint, address, now_ms - window_ms, now_ms, self.config_version),
        )
        pcts = [Decimal(str(row["pct"])) for row in rows]
        if not pcts:
            return None
        return max(pcts)

    def add_position_mark(
        self,
        *,
        position_id: str,
        mint: str,
        ts: str,
        poll_ms: int,
        price: Decimal | None,
        latency_ms: int | None,
        pair_created_at: int | None,
        price_change: str,
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO position_marks (
              position_id, mint, poll_ts, poll_ms, price_usd, latency_ms,
              pair_created_at, price_change, config_version
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (
                position_id,
                mint,
                ts,
                poll_ms,
                None if price is None else _text(price),
                latency_ms,
                pair_created_at,
                price_change[:400] or None,
                self.config_version,
            ),
        )
        self._conn().commit()

    def add_ws_gap(
        self,
        *,
        disconnected_at: str,
        disconnected_ms: int,
        reconnected_at: str,
        reconnected_ms: int,
        duration_ms: int,
        reason: str,
    ) -> int:
        cursor = self._conn().execute(
            """
            INSERT INTO ws_gaps (
              disconnected_at, disconnected_ms, reconnected_at, reconnected_ms,
              duration_ms, reason, config_version
            ) VALUES (?,?,?,?,?,?,?)
            """,
            (
                disconnected_at,
                disconnected_ms,
                reconnected_at,
                reconnected_ms,
                duration_ms,
                reason[:80],
                self.config_version,
            ),
        )
        self._conn().commit()
        return int(cursor.lastrowid or 0)

    def add_missed_migration(
        self, *, mint: str, migrated_ms: int, source: str, gap_id: int
    ) -> bool:
        cursor = self._conn().execute(
            """
            INSERT OR IGNORE INTO missed_migrations (
              mint, migrated_at, migrated_ms, source, gap_id, config_version
            ) VALUES (?,?,?,?,?,?)
            """,
            (
                mint,
                format_ts_utc(migrated_ms / 1000),
                migrated_ms,
                source[:160],
                gap_id,
                self.config_version,
            ),
        )
        self._conn().commit()
        return cursor.rowcount == 1

    def add_shadow_exit(
        self,
        *,
        position_id: str,
        mint: str,
        epoch_ms: int,
        reason: str,
        flat_fill_price: Decimal,
        flat_slippage_bps: int,
        flat_proceeds_usd: Decimal,
        token_amount: Decimal,
        quote_status: str | None,
        quote_out_amount: str | None,
        quote_implied_price: Decimal | None,
        quote_impact_bps: Decimal | None,
        delta_price: Decimal | None,
        delta_proceeds_usd: Decimal | None,
        delta_bps: Decimal | None,
    ) -> None:
        self._conn().execute(
            """
            INSERT INTO shadow_exits (
              position_id, mint, epoch_ms, reason, flat_fill_price, flat_slippage_bps,
              flat_proceeds_usd, token_amount, quote_status, quote_out_amount,
              quote_implied_price, quote_impact_bps, delta_price, delta_proceeds_usd,
              delta_bps, config_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                position_id,
                mint,
                epoch_ms,
                reason[:80],
                _text(flat_fill_price),
                flat_slippage_bps,
                _text(flat_proceeds_usd),
                _text(token_amount),
                quote_status,
                quote_out_amount,
                _null_text(quote_implied_price),
                _null_text(quote_impact_bps),
                _null_text(delta_price),
                _null_text(delta_proceeds_usd),
                _null_text(delta_bps),
                self.config_version,
            ),
        )
        self._conn().commit()

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError("ledger is closed")
        return self._db


def _row_int(row: sqlite3.Row, name: str) -> int:
    if name not in set(row.keys()):
        return 0
    value = row[name]
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _optional_dec(row: sqlite3.Row, name: str) -> Decimal:
    names = set(row.keys())
    if name not in names:
        return Decimal(0)
    text = str(row[name])
    return Decimal(text) if text else Decimal(0)


def _text(value: Decimal) -> str:
    return format(value, "f")


def _null_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return _text(value)


def _signal_mark(row: sqlite3.Row, price: Decimal, ts: str, now_ms: int) -> tuple[object, ...]:
    first_text = str(row["price_at_call"])
    if not first_text:
        text = _text(price)
        return (text, text, ts, now_ms, text, text, "", "", "", int(row["id"]))
    first = Decimal(first_text)
    peak = _span(row["max_price"], price, max)
    trough = _span(row["min_price"], price, min)
    return (
        _text(first),
        _text(price),
        ts,
        now_ms,
        _text(peak),
        _text(trough),
        _text((price - first) / first),
        _text((peak - first) / first),
        _text((trough - first) / first),
        int(row["id"]),
    )


def _span(stored: object, price: Decimal, choose: object) -> Decimal:
    text = str(stored)
    if not text:
        return price
    if choose is max:
        return max(Decimal(text), price)
    return min(Decimal(text), price)


def _caller_stat(
    caller: str, items: list[tuple[str, str]]
) -> tuple[str, Decimal, int, int, Decimal | None]:
    returns = [Decimal(item[1]) for item in items if item[1]]
    mean = None if not returns else sum(returns, start=Decimal(0)) / Decimal(len(returns))
    return (caller, Decimal(items[-1][0]), len(items), len(returns), mean)


def _opt(value: Decimal | None) -> str:
    return "" if value is None else _text(value)


def _dec(value: object) -> Decimal:
    return Decimal(str(value))


def _position_row(pos: Position) -> tuple[object, ...]:
    return (
        pos.position_id,
        pos.mint,
        pos.symbol,
        pos.status,
        pos.opened_ts,
        pos.opened_ms,
        pos.closed_ts,
        _text(pos.tokens_original),
        _text(pos.tokens_remaining),
        _text(pos.cost_usd_original),
        _text(pos.cost_usd_remaining),
        _text(pos.entry_price),
        _text(pos.entry_liquidity_usd),
        _text(pos.last_price),
        _text(pos.peak_price),
        pos.creator,
        _text(pos.creator_pct_entry),
        _text(pos.creator_pct_now),
        pos.creator_checked_ms,
        _text(pos.realized_pnl_usd),
        pos.last_reason,
        pos.stages_done,
        _text(pos.entry_top_holder_pct),
        _text(pos.entry_lp_locked_pct),
        pos.config_version,
        pos.empty_pair_streak,
        _text(pos.entry_quote_reserve_sol),
        _text(pos.last_liquidity_usd),
        _text(pos.last_quote_reserve_sol),
        pos.sample_ms,
    )


def _position(row: sqlite3.Row) -> Position:
    return Position(
        position_id=str(row["position_id"]),
        mint=str(row["mint"]),
        symbol=str(row["symbol"]),
        status=str(row["status"]),
        opened_ts=str(row["opened_ts"]),
        opened_ms=int(row["opened_ms"]),
        closed_ts=str(row["closed_ts"]),
        tokens_original=_dec(row["tokens_original"]),
        tokens_remaining=_dec(row["tokens_remaining"]),
        cost_usd_original=_dec(row["cost_usd_original"]),
        cost_usd_remaining=_dec(row["cost_usd_remaining"]),
        entry_price=_dec(row["entry_price"]),
        entry_liquidity_usd=_dec(row["entry_liquidity_usd"]),
        last_price=_dec(row["last_price"]),
        peak_price=_dec(row["peak_price"]),
        creator=str(row["creator"]),
        creator_pct_entry=_dec(row["creator_pct_entry"]),
        creator_pct_now=_dec(row["creator_pct_now"]),
        creator_checked_ms=int(row["creator_checked_ms"]),
        realized_pnl_usd=_dec(row["realized_pnl_usd"]),
        last_reason=str(row["last_reason"]),
        stages_done=int(row["stages_done"]) if "stages_done" in set(row.keys()) else 1,
        entry_top_holder_pct=_optional_dec(row, "entry_top_holder_pct"),
        entry_lp_locked_pct=_optional_dec(row, "entry_lp_locked_pct"),
        config_version=str(row["config_version"]) if "config_version" in set(row.keys()) else "",
        empty_pair_streak=(
            int(row["empty_pair_streak"]) if "empty_pair_streak" in set(row.keys()) else 0
        ),
        entry_quote_reserve_sol=_optional_dec(row, "entry_quote_reserve_sol"),
        last_liquidity_usd=_optional_dec(row, "last_liquidity_usd"),
        last_quote_reserve_sol=_optional_dec(row, "last_quote_reserve_sol"),
        sample_ms=_row_int(row, "sample_ms"),
    )
