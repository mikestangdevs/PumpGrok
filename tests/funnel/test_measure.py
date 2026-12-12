"""Measurement writers stay off the trading decision."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.funnel.config import load_funnel_config
from pumpgrok.funnel.cycle import open_position
from pumpgrok.funnel.exits import plan_exit
from pumpgrok.funnel.feed import LiveFeed
from pumpgrok.funnel.http_json import HttpResult
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import mark_from
from pumpgrok.funnel.measure import (
    MIGRATION_SOURCE,
    SeenMigration,
    log_missed,
    read_gap_migrations,
    shadow_numbers,
)
from pumpgrok.funnel.measure_report import render_measure_report
from pumpgrok.funnel.migrations import MigrationBook, eval_offsets
from pumpgrok.funnel.models import Mark, TokenFacts, Trade
from pumpgrok.funnel.portal_stream import PortalStream
from pumpgrok.funnel.report import render_report
from pumpgrok.funnel.sellability import SellQuote, parse_jupiter_quote
from pumpgrok.funnel.session import run_once
from pumpgrok.funnel.signals import NullSignal
from pumpgrok.replay.clock import FixtureClock

_WSOL = "So11111111111111111111111111111111111111112"
_MINT = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAApump"
_OTHER = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBpump"
_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "funnel" / "decision_cycle.json"


def _facts(**overrides: object) -> TokenFacts:
    recorded = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    base: dict[str, object] = {
        "mint": recorded["mint"],
        "symbol": recorded["symbol"],
        "mint_revoked": True,
        "freeze_revoked": True,
        "lp_locked_pct": Decimal("100"),
        "lp_kind": "amm",
        "top10_holder_pct": Decimal("20"),
        "insider_network_pct": Decimal("5"),
        "volume_m5_usd": Decimal("5000"),
        "volume_h1_usd": Decimal("20000"),
        "liquidity_usd": Decimal(recorded["liquidity_usd"]),
        "price_usd": Decimal(recorded["entry_mid"]),
        "creator": "Creator11111111111111111111111111111111",
        "creator_holder_pct": Decimal("2"),
        "rugged": False,
        "danger_risks": (),
        "buys_m5": 8,
        "sells_m5": 3,
        "buys_h1": 8,
        "sells_h1": 3,
        "runup_pct": Decimal("10"),
        "age_seconds": 700,
        "honeypot_flagged": False,
        "quote_reserve_sol": Decimal("100"),
        "decimals": int(recorded["decimals"]),
    }
    base.update(overrides)
    return TokenFacts(**base)  # type: ignore[arg-type]


def _exit_mark() -> Mark:
    recorded = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    change = json.dumps(
        {"h1": recorded["price_change_h1"], "m5": recorded["price_change_m5"]},
        sort_keys=True,
        separators=(",", ":"),
    )
    return Mark(
        Decimal(recorded["exit_mid"]),
        Decimal(recorded["liquidity_usd"]),
        Decimal("2"),
        False,
        latency_ms=int(recorded["latency_ms"]),
        pair_created_at=int(recorded["pair_created_at"]),
        price_change=change,
        price_native=Decimal(recorded["price_native"]),
    )


def _quote() -> SellQuote:
    recorded = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    return parse_jupiter_quote(
        200,
        {
            "routePlan": [{"swapInfo": {}}],
            "outAmount": recorded["quote_out_amount"],
            "inAmount": recorded["quote_in_amount"],
            "priceImpactPct": recorded["quote_impact"],
        },
    )


class _Clock:
    def __init__(self) -> None:
        self.seconds = 1_700_000_000.0

    def now(self) -> float:
        return self.seconds

    async def sleep(self, seconds: float) -> None:
        self.seconds += seconds


class _Scripted:
    def __init__(self, facts: TokenFacts, mark: Mark, quote: SellQuote) -> None:
        self._facts = facts
        self._mark = mark
        self._quote = quote
        self.amounts: list[int | None] = []

    async def start(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def status(self) -> str:
        return "scripted"

    async def poll_mints(self) -> list[str]:
        return [self._facts.mint]

    async def load(self, mint: str) -> TokenFacts | None:
        if mint == self._facts.mint:
            return self._facts
        return None

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None:
        del want_creator
        if mint == self._facts.mint:
            return self._mark
        return None

    async def sell_quote(self, facts: TokenFacts, amount_atoms: int | None = None) -> SellQuote:
        del facts
        self.amounts.append(amount_atoms)
        return self._quote


def _decision_rows(path: Path) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    connection = sqlite3.connect(path)
    positions = connection.execute(
        """
        SELECT status, mint, entry_price, last_price, last_reason, tokens_remaining,
               realized_pnl_usd, cost_usd_remaining, config_version
        FROM positions ORDER BY position_id
        """
    ).fetchall()
    trades = connection.execute(
        """
        SELECT side, fill_price, token_amount, pnl_usd, reason, slippage_usd, position_id
        FROM trades ORDER BY side, epoch_ms, position_id
        """
    ).fetchall()
    connection.close()
    return positions, trades


def _marked(path: Path, position_id: str) -> int:
    connection = sqlite3.connect(path)
    row = connection.execute(
        "SELECT COUNT(*) FROM position_marks WHERE position_id = ?",
        (position_id,),
    ).fetchone()
    connection.close()
    return int(row[0]) if row is not None else 0


def _shadowed(path: Path, position_id: str) -> int:
    connection = sqlite3.connect(path)
    row = connection.execute(
        "SELECT COUNT(*) FROM shadow_exits WHERE position_id = ?",
        (position_id,),
    ).fetchone()
    connection.close()
    return int(row[0]) if row is not None else 0


def _count(path: Path, table: str) -> int:
    connection = sqlite3.connect(path)
    row = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    connection.close()
    return int(row[0]) if row is not None else 0


async def _cycle(path: Path, *, record: bool) -> _Scripted:
    cfg = replace(
        load_funnel_config(),
        ledger_path=path,
        kill_switch_file=path.parent / "KILLSWITCH",
        max_open_positions=1,
    )
    facts = _facts()
    feed = _Scripted(facts, _exit_mark(), _quote())
    ledger = Ledger(path, config_version=cfg.config_version, count_versions=cfg.count_versions)
    clock = FixtureClock(1_700_000_000)
    try:
        await run_once(feed, ledger, cfg, clock, NullSignal(), record_measures=record)
        clock.advance_to(clock.now() + 20)
        await run_once(feed, ledger, cfg, clock, NullSignal(), record_measures=record)
    finally:
        ledger.close()
    return feed


def test_position_mark_writer_stores_price_latency_and_pair_fields(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    ledger = Ledger(path, config_version="2026-12-06-paper-measure")
    mark = _exit_mark()
    try:
        ledger.add_position_mark(
            position_id="p000001",
            mint=_MINT,
            ts="2026-12-06T14:41:33Z",
            poll_ms=1_700_000_000_000,
            price=mark.price_usd,
            latency_ms=mark.latency_ms,
            pair_created_at=mark.pair_created_at,
            price_change=mark.price_change,
        )
        row = ledger._conn().execute("SELECT * FROM position_marks").fetchone()
    finally:
        ledger.close()
    assert row is not None
    assert row["position_id"] == "p000001"
    assert row["mint"] == _MINT
    assert row["price_usd"] == "0.0007"
    assert row["latency_ms"] == 180
    assert row["pair_created_at"] == 1700000000000
    assert "m5" in str(row["price_change"])
    assert "-35" in str(row["price_change"])


def test_ws_gap_writer_stores_duration_and_reason(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    ledger = Ledger(path, config_version="2026-12-06-paper-measure")
    try:
        gap_id = ledger.add_ws_gap(
            disconnected_at="2026-12-06T14:00:00.000000Z",
            disconnected_ms=1_000,
            reconnected_at="2026-12-06T14:00:15.000000Z",
            reconnected_ms=16_000,
            duration_ms=15_000,
            reason="ConnectionClosedError",
        )
        row = ledger._conn().execute("SELECT * FROM ws_gaps").fetchone()
    finally:
        ledger.close()
    assert gap_id > 0
    assert row is not None
    assert row["duration_ms"] == 15_000
    assert row["reason"] == "ConnectionClosedError"
    assert row["disconnected_at"].startswith("2026-12-06T14:00:00")


def test_missed_migration_writer_is_idempotent_and_not_a_candidate(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    ledger = Ledger(path, config_version="2026-12-06-paper-measure")
    book = MigrationBook()
    try:
        first = ledger.add_missed_migration(
            mint=_MINT, migrated_ms=1_700_000_000_000, source=MIGRATION_SOURCE, gap_id=1
        )
        second = ledger.add_missed_migration(
            mint=_MINT, migrated_ms=1_700_000_000_000, source=MIGRATION_SOURCE, gap_id=1
        )
        inserted = log_missed(
            book,
            ledger,
            [SeenMigration(_MINT, 1_700_000_000_000), SeenMigration(_OTHER, 1_700_000_100_000)],
            source=MIGRATION_SOURCE,
            gap_id=1,
        )
    finally:
        ledger.close()
    assert first is True
    assert second is False
    assert inserted == 1
    assert book.seen_ms(_OTHER) is None
    assert book.pending() == 0
    offsets = eval_offsets(600, (1200, 2400))
    assert book.due(9_000_000_000, offsets, 3) == []


def test_shadow_writer_stores_null_when_no_quote_and_delta_when_quoted(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    ledger = Ledger(path, config_version="2026-12-06-paper-measure")
    mark = _exit_mark()
    numbers = shadow_numbers(
        _quote(),
        flat_price=Decimal("0.0007") * Decimal("0.99"),
        tokens=Decimal("1000"),
        flat_bps=100,
        mark=mark,
        decimals=6,
    )
    try:
        ledger.add_shadow_exit(
            position_id="p000001",
            mint=_MINT,
            epoch_ms=1,
            reason="hard_stop",
            flat_fill_price=Decimal("0.000693"),
            flat_slippage_bps=100,
            flat_proceeds_usd=Decimal("0.69"),
            token_amount=Decimal("1000"),
            quote_status=None,
            quote_out_amount=None,
            quote_implied_price=None,
            quote_impact_bps=None,
            delta_price=None,
            delta_proceeds_usd=None,
            delta_bps=None,
        )
        ledger.add_shadow_exit(
            position_id="p000001",
            mint=_MINT,
            epoch_ms=2,
            reason="hard_stop",
            flat_fill_price=Decimal("0.0007") * Decimal("0.99"),
            flat_slippage_bps=100,
            flat_proceeds_usd=Decimal("1"),
            token_amount=Decimal("1000"),
            quote_status=numbers.status,
            quote_out_amount=numbers.out_amount,
            quote_implied_price=numbers.implied_price,
            quote_impact_bps=numbers.impact_bps,
            delta_price=numbers.delta_price,
            delta_proceeds_usd=numbers.delta_proceeds_usd,
            delta_bps=numbers.delta_bps,
        )
        rows = ledger._conn().execute("SELECT * FROM shadow_exits ORDER BY epoch_ms").fetchall()
    finally:
        ledger.close()
    assert rows[0]["quote_out_amount"] is None
    assert rows[0]["quote_impact_bps"] is None
    assert rows[0]["flat_slippage_bps"] == 100
    assert rows[1]["quote_out_amount"] == "5000000"
    assert Decimal(rows[1]["quote_impact_bps"]) == Decimal("120")
    assert Decimal(rows[1]["delta_bps"]) == Decimal("20")
    assert rows[1]["quote_implied_price"] is not None


def test_mark_fields_do_not_change_the_exit_order() -> None:
    cfg = load_funnel_config()
    facts = _facts()
    pos, _trade = open_position(facts, cfg, position_id="p000001", ts="t", epoch_ms=1)
    plain = Mark(Decimal("0.0007"), Decimal("20000"), Decimal("2"), False)
    rich = _exit_mark()
    left = plan_exit(pos, plain, cfg, 2_000, kill=False)
    right = plan_exit(pos, rich, cfg, 2_000, kill=False)
    assert left == right
    assert left is not None
    assert left.reason == "hard_stop"
    # The sample is 2s old and the pool is intact, so the stop fills at the early stop.
    assert left.mid_price == pos.entry_price * (Decimal(1) + cfg.fast_rug_hard_stop_pct)


def test_pair_meta_is_stored_without_changing_the_price() -> None:
    recorded = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    body = [
        {
            "chainId": "solana",
            "baseToken": {"address": recorded["mint"]},
            "priceUsd": recorded["exit_mid"],
            "priceNative": recorded["price_native"],
            "liquidity": {"usd": recorded["liquidity_usd"]},
            "pairCreatedAt": recorded["pair_created_at"],
            "priceChange": {"m5": Decimal(recorded["price_change_m5"]), "h1": "-40"},
        }
    ]
    mark = mark_from(body, None, recorded["mint"])
    assert mark.price_usd == Decimal("0.0007")
    assert mark.pair_created_at == 1700000000000
    assert mark.price_native == Decimal("0.000005")
    assert mark.price_change == '{"h1":"-40","m5":"-35"}'


@pytest.mark.asyncio
async def test_decisions_match_with_instrumentation_on_and_off(tmp_path: Path) -> None:
    recorded = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    on_feed = await _cycle(tmp_path / "on" / "paper.sqlite", record=True)
    off_feed = await _cycle(tmp_path / "off" / "paper.sqlite", record=False)
    on_path = tmp_path / "on" / "paper.sqlite"
    off_path = tmp_path / "off" / "paper.sqlite"
    assert _decision_rows(on_path) == _decision_rows(off_path)
    assert on_feed.amounts == off_feed.amounts
    positions, trades = _decision_rows(on_path)
    assert positions[0][0] == "closed"
    assert positions[0][4] == "hard_stop"
    assert Decimal(str(positions[0][2])) == Decimal(recorded["entry_mid"]) * Decimal("1.01")
    sells = [row for row in trades if row[0] == "sell" and row[6] == "p000001"]
    assert len(sells) == 1
    assert Decimal(str(sells[0][1])) == Decimal(recorded["exit_mid"]) * Decimal("0.99")
    assert sells[0][4] == "hard_stop"
    assert _marked(on_path, "p000001") == 1
    assert _shadowed(on_path, "p000001") == 1
    assert _count(off_path, "position_marks") == 0
    assert _count(off_path, "shadow_exits") == 0


def test_opening_the_ledger_again_does_not_rewrite_trading_rows(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    cfg = replace(
        load_funnel_config(),
        ledger_path=path,
        kill_switch_file=tmp_path / "KILLSWITCH",
        config_version="2026-12-05-paper",
    )
    ledger = Ledger(path, config_version="2026-12-05-paper")
    pos, trade = open_position(_facts(), cfg, position_id="p000033", ts="t", epoch_ms=5)
    ledger.save_position(pos)
    ledger.add_trade(trade)
    ledger.add_evaluation(
        ts="t",
        epoch_ms=5,
        facts=_facts(),
        passed=True,
        reasons=("passed",),
        weight=None,
    )
    ledger.close()
    before = _trading_dump(path)
    again = Ledger(
        path,
        config_version="2026-12-06-paper-measure",
        count_versions=("2026-12-05-paper", "2026-12-06-paper-measure"),
    )
    again.add_position_mark(
        position_id="p000033",
        mint=_MINT,
        ts="t2",
        poll_ms=6,
        price=Decimal("0.0007"),
        latency_ms=10,
        pair_created_at=None,
        price_change="",
    )
    kept = (
        again._conn()
        .execute("SELECT config_version FROM positions WHERE position_id = 'p000033'")
        .fetchone()
    )
    closed = [item.position_id for item in again.closed_positions()]
    again.close()
    assert _trading_dump(path) == before
    assert kept is not None
    assert kept["config_version"] == "2026-12-05-paper"
    assert closed == []
    assert _count(path, "position_marks") == 1


def _trading_dump(path: Path) -> list[tuple[str, tuple[object, ...]]]:
    connection = sqlite3.connect(path)
    dumped: list[tuple[str, tuple[object, ...]]] = []
    for table in ("positions", "trades", "evaluations", "notes"):
        rows = connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        dumped.extend((table, tuple(row)) for row in rows)
    connection.close()
    return dumped


@pytest.mark.asyncio
async def test_portal_reconnect_reports_one_gap() -> None:
    seen: list[tuple[int, int, str]] = []
    clock = _Clock()
    book = MigrationBook()
    stream = PortalStream(
        "wss://pumpportal.fun/api/data",
        clock,
        book,
        on_reconnect=lambda down, up, reason: seen.append((down, up, reason)),
    )
    calls = {"n": 0}

    async def once() -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("ConnectionClosedError")
        stream._mark_up()
        stream._stop = True

    stream._once = once  # type: ignore[method-assign]
    await stream._run()
    assert len(seen) == 1
    down, up, reason = seen[0]
    assert reason == "ConnectionError"
    assert up - down == 15_000
    assert book.pending() == 0


@pytest.mark.asyncio
async def test_backfill_logs_migrations_and_swallows_rpc_failure(tmp_path: Path) -> None:
    cfg = replace(
        load_funnel_config(),
        ledger_path=tmp_path / "paper.sqlite",
        kill_switch_file=tmp_path / "KILLSWITCH",
    )
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    clock = FixtureClock(1_700_000_000)
    feed = LiveFeed(cfg, clock, ledger)
    body = {
        "result": [
            {"signature": "sig1", "blockTime": 1_700_000_100, "err": None},
            {"signature": "bad", "blockTime": 1_700_000_100, "err": {"code": 1}},
        ]
    }
    tx = {
        "result": {
            "meta": {
                "logMessages": ["Program log: Instruction: Migrate"],
                "preTokenBalances": [{"mint": _WSOL}, {"mint": _MINT}],
            }
        }
    }

    async def rpc(method: str, params: list[object]) -> HttpResult:
        del params
        if method == "getSignaturesForAddress":
            return HttpResult(200, body)
        return HttpResult(200, tx)

    try:
        found = await read_gap_migrations(rpc, 1_700_000_000_000, 1_700_000_200_000)
        assert [item.mint for item in found] == [_MINT]
        feed._book.note("other", 1)
        log_missed(feed._book, ledger, found, source=MIGRATION_SOURCE, gap_id=4)
        assert feed._book.seen_ms(_MINT) is None

        async def boom(method: str, params: list[object]) -> HttpResult:
            del method, params
            raise RuntimeError("rpc down")

        feed._rpc = boom  # type: ignore[method-assign]
        await feed._backfill_gap(1, 2, 0)
        assert feed._book.pending() == 1
    finally:
        await feed.aclose()
        ledger.close()


def test_measure_report_summarizes_marks_gaps_and_shadow(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    ledger = Ledger(path, config_version="2026-12-06-paper-measure")
    try:
        ledger.add_position_mark(
            position_id="p000001",
            mint=_MINT,
            ts="2026-12-06T14:41:18.000000Z",
            poll_ms=1_000,
            price=Decimal("0.0009"),
            latency_ms=40,
            pair_created_at=1700000000000,
            price_change='{"m5":"-1"}',
        )
        ledger.add_position_mark(
            position_id="p000001",
            mint=_MINT,
            ts="2026-12-06T14:41:33.000000Z",
            poll_ms=16_000,
            price=Decimal("0.0007"),
            latency_ms=180,
            pair_created_at=1700000000000,
            price_change='{"m5":"-35"}',
        )
        ledger.add_trade(
            _sell_trade(),
        )
        ledger.add_ws_gap(
            disconnected_at="2026-12-06T14:00:00.000000Z",
            disconnected_ms=1,
            reconnected_at="2026-12-06T14:00:15.000000Z",
            reconnected_ms=15001,
            duration_ms=15000,
            reason="ConnectionClosedError",
        )
        ledger.add_missed_migration(
            mint=_OTHER, migrated_ms=2_000, source=MIGRATION_SOURCE, gap_id=1
        )
        ledger.add_shadow_exit(
            position_id="p000001",
            mint=_MINT,
            epoch_ms=16_100,
            reason="hard_stop",
            flat_fill_price=Decimal("0.000693"),
            flat_slippage_bps=100,
            flat_proceeds_usd=Decimal("1"),
            token_amount=Decimal("10"),
            quote_status="ok",
            quote_out_amount="5000000",
            quote_implied_price=Decimal("0.0007"),
            quote_impact_bps=Decimal("120"),
            delta_price=Decimal("0.000007"),
            delta_proceeds_usd=Decimal("0.01"),
            delta_bps=Decimal("20"),
        )
    finally:
        ledger.close()
    text = render_measure_report(path)
    assert "lag_ms=100" in text
    assert "latency_ms=180" in text
    assert "poll_gap_ms=15000" in text
    assert "gaps: 1" in text
    assert "missed_migrations: 1" in text
    assert "mean_flat_slippage_bps: 100" in text
    assert "mean_delta_bps: 20" in text
    root = Path(__file__).resolve().parents[2]
    ran = subprocess.run(
        [sys.executable, "scripts/measure_report.py", "--ledger", str(path)],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ran.returncode == 0
    assert "lag_ms=100" in ran.stdout
    missing = tmp_path / "absent.sqlite"
    assert "no ledger" in render_measure_report(missing)
    assert not missing.exists()


def _sell_trade() -> Trade:
    return Trade(
        position_id="p000001",
        mint=_MINT,
        symbol="FIX",
        side="sell",
        ts="2026-12-06T14:41:33.100000Z",
        epoch_ms=16_100,
        size_usd=Decimal("1"),
        fill_price=Decimal("0.000693"),
        token_amount=Decimal("10"),
        fee_usd=Decimal("0.01"),
        slippage_usd=Decimal("0.01"),
        pnl_usd=Decimal("-1"),
        reason="hard_stop",
    )


def test_prior_version_still_counts_toward_slots_and_closes(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    cfg = replace(
        load_funnel_config(),
        ledger_path=path,
        kill_switch_file=tmp_path / "KILLSWITCH",
        max_open_positions=1,
    )
    old = Ledger(path, config_version="2026-12-05-paper")
    pos, trade = open_position(
        _facts(),
        replace(cfg, config_version="2026-12-05-paper"),
        position_id="p000001",
        ts="t",
        epoch_ms=5,
    )
    pos.status = "closed"
    pos.closed_ts = "2026-12-06T00:00:00Z"
    old.save_position(pos)
    old.add_trade(trade)
    old.close()
    current = Ledger(path, config_version=cfg.config_version, count_versions=cfg.count_versions)
    try:
        closed = current.closed_positions()
        day = current.realized_on("t")
    finally:
        current.close()
    assert [item.position_id for item in closed] == ["p000001"]
    assert "closed positions: 1" in render_report(cfg)
    assert "2026-12-05-paper" in render_report(cfg)
    assert day == Decimal(0)


@pytest.mark.asyncio
async def test_an_open_position_from_the_prior_version_still_uses_a_slot(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    cfg = replace(
        load_funnel_config(),
        ledger_path=path,
        kill_switch_file=tmp_path / "KILLSWITCH",
        max_open_positions=1,
    )
    ledger = Ledger(path, config_version=cfg.config_version, count_versions=cfg.count_versions)
    held, trade = open_position(
        _facts(),
        replace(cfg, config_version="2026-12-05-paper"),
        position_id="p000001",
        ts="t",
        epoch_ms=1,
    )
    ledger.save_position(held)
    ledger.add_trade(trade)
    fresh = _facts(mint=_OTHER, symbol="NEW")
    feed = _Scripted(fresh, _exit_mark(), _quote())
    clock = FixtureClock(1_700_000_000)
    try:
        stats = await run_once(feed, ledger, cfg, clock, NullSignal())
        still_open = ledger.open_positions()
    finally:
        ledger.close()
    assert stats.opened == 0
    baseline = [pos for pos in still_open if pos.config_version == "2026-12-05-paper"]
    assert [pos.position_id for pos in baseline] == ["p000001"]
    assert baseline[0].config_version == "2026-12-05-paper"
