"""S1 exits, S2 pullback watches, S3 shadow logging, and the promotion bar."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from pumpgrok.funnel import shadow_judge as shadow_mod
from pumpgrok.funnel import telegram_calls as telegram_mod
from pumpgrok.funnel.config import load_funnel_config
from pumpgrok.funnel.cycle import apply_exit, consider_mark, open_position
from pumpgrok.funnel.exits import plan_exit
from pumpgrok.funnel.exits_s1 import breakeven_mid, plan_s1_exit, tp1_done
from pumpgrok.funnel.fills import sell_fill
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import build_facts
from pumpgrok.funnel.models import Judgement, Mark, TokenFacts, Trade
from pumpgrok.funnel.phase2 import ct_gate_allows, smart_tiebreak, x_search_status
from pumpgrok.funnel.promotion_bar import promotion_for, sleeve_report
from pumpgrok.funnel.pullback import classify_pullback
from pumpgrok.funnel.replay_s1 import (
    ReplayRow,
    book_stats,
    compare_position,
    render_comparison,
    run_replay,
    simulate_s1,
)
from pumpgrok.funnel.report import render_report
from pumpgrok.funnel.session import _halted
from pumpgrok.funnel.shadow_judge import _post_chat, parse_shadow_json
from pumpgrok.funnel.signals import ConfigSignal, install_signal_source
from pumpgrok.funnel.sleeve_runner import _halted as sleeve_halted
from pumpgrok.funnel.sleeve_runner import advance_sleeves
from pumpgrok.funnel.sleeves import is_baseline_position
from pumpgrok.funnel.snapshots import dump_facts, load_facts
from pumpgrok.funnel.telegram_calls import (
    arm_telegram,
    extract_mints,
    ingest_message,
    listener_status,
)
from pumpgrok.replay.clock import FixtureClock

_MINT = "A" * 32


def _cfg(tmp_path: Path):
    loaded = load_funnel_config()
    return replace(
        loaded,
        ledger_path=tmp_path / "funnel.sqlite",
        kill_switch_file=tmp_path / "KILLSWITCH",
    )


def _enable(cfg, *sleeve_ids: str):
    sleeves = tuple(
        replace(item, enabled=True) if item.sleeve_id in sleeve_ids else item
        for item in cfg.sleeves
    )
    return replace(cfg, sleeves=sleeves)


def _facts(**overrides: object) -> TokenFacts:
    base: dict[str, object] = {
        "mint": _MINT,
        "symbol": "TEST",
        "mint_revoked": True,
        "freeze_revoked": True,
        "lp_locked_pct": Decimal("100"),
        "lp_kind": "amm",
        "top10_holder_pct": Decimal("20"),
        "insider_network_pct": Decimal("5"),
        "volume_m5_usd": Decimal("5000"),
        "volume_h1_usd": Decimal("20000"),
        "liquidity_usd": Decimal("20000"),
        "price_usd": Decimal("1"),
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
        "quote_reserve_sol": Decimal("100"),
        "social_text": "twitter=1",
    }
    base.update(overrides)
    return TokenFacts(**base)  # type: ignore[arg-type]


def _pos(cfg, *, opened_ms: int = 0):
    pos, _trade = open_position(_facts(), cfg, position_id="p000001", ts="t", epoch_ms=opened_ms)
    return pos


def test_packaged_sleeves_leave_the_baseline_gates_alone() -> None:
    cfg = load_funnel_config()
    assert cfg.config_version == "2026-12-16-halt-latch"
    assert cfg.max_top10_holder_pct == Decimal("30")
    assert cfg.min_quote_reserve_sol == Decimal("70")
    assert cfg.min_entry_liquidity_usd == Decimal("8000")
    assert cfg.min_volume_m5_usd == Decimal("3000")
    assert cfg.reject_danger_risks is True
    assert cfg.judge_enabled is False
    assert cfg.judge_shadow is False
    by_id = {item.sleeve_id: item for item in cfg.sleeves}
    assert by_id["s1"].enabled and by_id["s1"].config_version == "2026-12-12-s1-exits-v2"
    assert by_id["s2"].enabled is False
    assert by_id["s2"].entry == "pullback" and by_id["s2"].exits == "s1"
    assert by_id["s3"].enabled is False
    assert by_id["s3"].entry == "shadow"
    assert by_id["s4"].enabled is False
    assert by_id["s5"].enabled is False
    assert "2026-12-12-s1-exits-v2" not in cfg.count_versions


def test_s1_time_stop_flattens_a_flat_name_at_ten_minutes() -> None:
    cfg = load_funnel_config()
    pos = _pos(cfg, opened_ms=0)
    quiet = plan_s1_exit(
        pos,
        Mark(pos.entry_price * Decimal("1.05"), Decimal("20000"), Decimal("2"), False),
        cfg,
        599_000,
        kill=False,
    )
    assert quiet is None
    stopped = plan_s1_exit(
        pos,
        Mark(pos.entry_price * Decimal("1.05"), Decimal("20000"), Decimal("2"), False),
        cfg,
        600_000,
        kill=False,
    )
    assert stopped is not None and stopped.reason == "time_stop"
    pos.peak_price = pos.entry_price * Decimal("1.20")
    held = plan_s1_exit(
        pos,
        Mark(pos.entry_price * Decimal("1.05"), Decimal("20000"), Decimal("2"), False),
        cfg,
        600_000,
        kill=False,
    )
    assert held is None


def test_s1_scales_one_third_then_moves_the_stop_to_breakeven() -> None:
    cfg = load_funnel_config()
    pos = _pos(cfg, opened_ms=0)
    first = plan_s1_exit(
        pos,
        Mark(pos.entry_price * Decimal("2"), Decimal("20000"), Decimal("2"), False),
        cfg,
        60_000,
        kill=False,
    )
    assert first is not None and first.reason == "take_profit_1"
    assert abs(first.tokens - pos.tokens_original / 3) < Decimal("0.0001")
    apply_exit(pos, first, cfg, ts="t", epoch_ms=60_000)
    assert tp1_done(pos)
    stop = breakeven_mid(pos.entry_price, cfg.fee_bps_per_side, cfg.slippage_bps)
    assert stop > pos.entry_price
    even = plan_s1_exit(
        pos,
        Mark(pos.entry_price, Decimal("20000"), Decimal("2"), False),
        cfg,
        120_000,
        kill=False,
    )
    assert even is not None and even.reason == "breakeven"
    assert even.mid_price >= stop


def test_s1_trails_the_final_third_forty_percent_off_the_peak() -> None:
    cfg = load_funnel_config()
    pos = _pos(cfg, opened_ms=0)
    for multiple, stamp in ((Decimal("2"), 60_000), (Decimal("3"), 120_000)):
        order = plan_s1_exit(
            pos,
            Mark(pos.entry_price * multiple, Decimal("20000"), Decimal("2"), False),
            cfg,
            stamp,
            kill=False,
        )
        assert order is not None
        apply_exit(pos, order, cfg, ts="t", epoch_ms=stamp)
        pos.peak_price = max(pos.peak_price, pos.entry_price * multiple)
    assert pos.tokens_remaining <= pos.tokens_original / 3 + Decimal("0.0001")
    pos.peak_price = pos.entry_price * Decimal("4")
    held = plan_s1_exit(
        pos,
        Mark(pos.entry_price * Decimal("3"), Decimal("20000"), Decimal("2"), False),
        cfg,
        180_000,
        kill=False,
    )
    assert held is None
    trailed = plan_s1_exit(
        pos,
        Mark(pos.entry_price * Decimal("2.2"), Decimal("20000"), Decimal("2"), False),
        cfg,
        200_000,
        kill=False,
    )
    assert trailed is not None and trailed.reason == "trailing_stop"


def test_baseline_consider_mark_still_uses_the_s0_ladder() -> None:
    cfg = load_funnel_config()
    pos = _pos(cfg, opened_ms=0)
    direct = plan_exit(
        pos,
        Mark(pos.entry_price * Decimal("1.6"), Decimal("20000"), Decimal("2"), False),
        cfg,
        60_000,
        kill=False,
    )
    routed = consider_mark(
        replace(pos),
        Mark(pos.entry_price * Decimal("1.6"), Decimal("20000"), Decimal("2"), False),
        cfg,
        60_000,
        kill=False,
    )
    assert direct is not None and routed is not None
    assert routed.reason == direct.reason == "take_profit_0.50"
    assert is_baseline_position(cfg, pos)


def test_replay_on_synthetic_marks_reports_s1_against_s0() -> None:
    cfg = load_funnel_config()
    pos = _pos(cfg, opened_ms=1_000)
    marks = [
        (60_000, pos.entry_price * Decimal("2")),
        (120_000, pos.entry_price * Decimal("3")),
        (180_000, pos.entry_price * Decimal("4")),
        (240_000, pos.entry_price * Decimal("2.3")),
    ]
    simulated = simulate_s1(pos, marks, cfg, liquidity=Decimal("20000"))
    assert simulated > 0
    text = render_comparison(
        [ReplayRow(pos.position_id, pos.mint, Decimal("-3"), simulated, len(marks))],
        equity=cfg.paper_equity_usd,
    )
    assert "S1 exit replay" in text
    assert "expectancy_without_top3=" in text
    stats = book_stats([Decimal("-3"), simulated], cfg.paper_equity_usd)
    assert stats.n == 2
    assert stats.win_rate == Decimal("0.5")
    assert stats.max_drawdown_usd is not None


def test_pullback_enters_only_inside_the_band_with_flat_liquidity() -> None:
    view = classify_pullback(
        high=Decimal("1"),
        price=Decimal("0.70"),
        liquidity_at_high=Decimal("100"),
        liquidity=Decimal("100"),
        started_ms=0,
        now_ms=10_000,
    )
    assert view.action == "enter"
    deep = classify_pullback(
        high=Decimal("1"),
        price=Decimal("0.50"),
        liquidity_at_high=Decimal("100"),
        liquidity=Decimal("100"),
        started_ms=0,
        now_ms=10_000,
    )
    assert deep.action == "too_deep"
    drained = classify_pullback(
        high=Decimal("1"),
        price=Decimal("0.70"),
        liquidity_at_high=Decimal("100"),
        liquidity=Decimal("50"),
        started_ms=0,
        now_ms=10_000,
    )
    assert drained.action == "drain"
    expired = classify_pullback(
        high=Decimal("1"),
        price=Decimal("0.90"),
        liquidity_at_high=Decimal("100"),
        liquidity=Decimal("110"),
        started_ms=0,
        now_ms=3_600_000,
    )
    assert expired.action == "expired"


@pytest.mark.asyncio
async def test_s2_watch_expires_or_enters_without_touching_s0(tmp_path: Path) -> None:
    cfg = _enable(_cfg(tmp_path), "s2")
    facts = _facts()
    pos, trade = open_position(facts, cfg, position_id="p000001", ts="t", epoch_ms=1_000)
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    ledger.save_position(pos)
    ledger.add_trade(trade)

    class _Feed:
        def __init__(self) -> None:
            self.price = Decimal("1")
            self.liquidity = Decimal("20000")

        async def mark(self, mint: str, *, want_creator: bool) -> Mark:
            del mint, want_creator
            return Mark(self.price, self.liquidity, Decimal("2"), False)

    feed = _Feed()
    judgement = Judgement(facts, True, ("passed",), Decimal(0))
    try:
        await advance_sleeves(
            feed,
            ledger,
            cfg,
            [judgement],
            [pos],
            ts="2026-12-12T00:00:00Z",
            now_ms=1_000,
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        watches = ledger.watching("2026-12-12-s2-pullback-entry")
        assert len(watches) == 1
        s1 = [
            item for item in ledger.open_positions() if item.config_version.endswith("s1-exits-v2")
        ]
        assert len(s1) == 1
        assert is_baseline_position(cfg, pos)
        feed.price = Decimal("0.70")
        await advance_sleeves(
            feed,
            ledger,
            cfg,
            [],
            ledger.open_positions(),
            ts="2026-12-12T00:10:00Z",
            now_ms=601_000,
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        entered = [
            item
            for item in ledger.open_positions()
            if item.config_version == "2026-12-12-s2-pullback-entry"
        ]
        assert len(entered) == 1
        assert ledger.watching("2026-12-12-s2-pullback-entry") == []
    finally:
        ledger.close()


def test_migration_keeps_existing_rows_and_allows_two_open_sleeves(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite"
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE positions (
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
          last_reason TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX positions_one_open_mint
        ON positions(mint) WHERE status = 'open'
        """
    )
    connection.execute(
        """
        INSERT INTO positions VALUES (
          'p000001', ?, 'OLD', 'closed', 't', 1, 't2',
          '1', '0', '25', '0', '1', '100', '1', '1',
          'c', '1', '1', 1, '2', 'time_stop'
        )
        """,
        (_MINT,),
    )
    connection.commit()
    connection.close()
    cfg = _cfg(tmp_path)
    ledger = Ledger(path, config_version=cfg.config_version)
    try:
        kept = (
            ledger._conn()
            .execute("SELECT realized_pnl_usd, symbol FROM positions WHERE position_id = 'p000001'")
            .fetchone()
        )
        assert kept is not None
        assert kept["symbol"] == "OLD"
        assert Decimal(str(kept["realized_pnl_usd"])) == Decimal("2")
        first, _buy = open_position(
            _facts(),
            replace(cfg, config_version="2026-12-10-fast-rug"),
            position_id="p000002",
            ts="t",
            epoch_ms=2,
        )
        second, _buy2 = open_position(
            _facts(),
            replace(cfg, config_version="2026-12-12-s1-exits-v2"),
            position_id="p000003",
            ts="t",
            epoch_ms=3,
        )
        ledger.save_position(first)
        ledger.save_position(second)
        assert len(ledger.open_positions()) == 2
        tables = {
            str(row[0])
            for row in ledger._conn().execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"pullback_watches", "ct_features", "sleeve_books", "evaluations"} <= tables
    finally:
        ledger.close()


def test_s1_loss_does_not_halt_the_baseline_book(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    baseline, buy = open_position(_facts(), cfg, position_id="p000001", ts="t", epoch_ms=1)
    sleeve = replace(baseline, position_id="p000002", config_version="2026-12-12-s1-exits-v2")
    sleeve.realized_pnl_usd = Decimal("-80")
    sleeve.status = "open"
    ledger.save_position(baseline)
    ledger.save_position(sleeve)
    try:
        assert _halted(ledger, ledger.open_positions(), cfg, "2026-12-12") is False
        assert (
            sleeve_halted(
                ledger,
                cfg,
                "2026-12-12-s1-exits-v2",
                ledger.open_positions(),
                "2026-12-12",
            )
            is False
        )
        ledger.add_trade(
            replace_trade(buy, sleeve.position_id, Decimal("-80")),
            config_version=sleeve.config_version,
        )
        assert sleeve_halted(
            ledger,
            cfg,
            sleeve.config_version,
            ledger.open_positions(),
            "t",
        )
    finally:
        ledger.close()


def replace_trade(buy: Trade, position_id: str, pnl: Decimal) -> Trade:
    return Trade(
        position_id=position_id,
        mint=buy.mint,
        symbol=buy.symbol,
        side="sell",
        ts="t",
        epoch_ms=2,
        size_usd=Decimal("1"),
        fill_price=Decimal("1"),
        token_amount=Decimal("1"),
        fee_usd=Decimal("0"),
        slippage_usd=Decimal("0"),
        pnl_usd=pnl,
        reason="hard_stop",
    )


def test_telegram_ingest_is_optional_and_notes_configured_callers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PUMPGROK_TELEGRAM_API_ID", raising=False)
    monkeypatch.delenv("PUMPGROK_TELEGRAM_API_HASH", raising=False)
    monkeypatch.delenv("PUMPGROK_TELEGRAM_SESSION", raising=False)
    assert listener_status() == "credentials_missing"
    assert extract_mints("look at " + _MINT + " twice " + _MINT) == (_MINT,)
    cfg = load_funnel_config()
    source = ConfigSignal(cfg.callers)
    install_signal_source(source)
    try:
        assert ingest_message("Kit0", f"ape {_MINT}") == 1
        assert source.caller_names(_MINT) == ("Kit0",)
        assert source.weight(_MINT) == Decimal("0.1")
    finally:
        install_signal_source(ConfigSignal(()))


def test_shadow_json_parses_and_a_miss_is_empty() -> None:
    raw = json.dumps(
        {
            "organic": 0.7,
            "late": 0.2,
            "exit_risk": 0.4,
            "take": 0.8,
            "trend_fit": 0.6,
            "virality": 0.5,
            "community_signals": 0.4,
            "launch_timing": 0.3,
        }
    )
    parsed = parse_shadow_json("noise " + raw)
    assert parsed is not None and parsed.view is not None
    assert parsed.view.take == Decimal("0.8")
    assert "trend_fit" in parsed.narrative
    assert parse_shadow_json("not json") is None


def test_phase2_gates_stay_off_until_enabled() -> None:
    assert (
        ct_gate_allows(
            enabled=False,
            caller_count=5,
            judge_take=Decimal("0.9"),
            cutoff=Decimal("0.55"),
            breadth_min=2,
        )
        is False
    )
    assert ct_gate_allows(
        enabled=True,
        caller_count=2,
        judge_take=Decimal("0.55"),
        cutoff=Decimal("0.55"),
        breadth_min=2,
    )
    assert x_search_status(enabled=False) == "disabled"
    assert smart_tiebreak((Decimal("0.4"), None), enabled=False, cap=Decimal("0.2")) == 0
    assert smart_tiebreak((Decimal("0.4"), Decimal("0.1")), enabled=True, cap=Decimal("0.2")) == (
        Decimal("0.2")
    )


def test_sleeve_report_s0_ignores_legacy_count_versions(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    assert cfg.config_version == "2026-12-16-halt-latch"
    assert "2026-12-05-paper" in cfg.count_versions
    assert "2026-12-06-paper-measure" in cfg.count_versions
    day = 86_400_000
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    try:
        stamp = "2026-12-12T00:00:00Z"
        for index, version in enumerate(("2026-12-05-paper", "2026-12-06-paper-measure")):
            ledger.save_position(
                _closed(
                    cfg,
                    Decimal("100"),
                    index,
                    version,
                    opened_ms=index * 10 * day,
                    closed_ts=stamp,
                )
            )
        for index in range(2):
            ledger.save_position(
                _closed(
                    cfg,
                    Decimal("-1"),
                    10 + index,
                    cfg.config_version,
                    opened_ms=(30 + index) * day,
                    closed_ts=stamp,
                )
            )
        for index in range(4):
            ledger.save_position(
                _closed(
                    cfg,
                    Decimal("1"),
                    20 + index,
                    "2026-12-12-s1-exits-v2",
                    closed_ts=stamp,
                )
            )
    finally:
        ledger.close()
    lines = sleeve_report(cfg)
    s0 = next(line for line in lines if line.startswith("  s0 "))
    s1 = next(line for line in lines if line.startswith("  s1 "))
    assert "closed=2 days=1 " in s0
    assert "expectancy=-1.00000000" in s0
    assert "without_top3=n/a" in s0
    assert s1.endswith("failed=days,closes")


def test_promotion_bar_requires_the_full_head_to_head(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    losers = [_closed(cfg, Decimal("-1"), index, "2026-12-12-s1-exits-v2") for index in range(3)]
    early = promotion_for(losers, losers, equity=Decimal("1000"), days=2, ticket=Decimal("25"))
    assert early.eligible is False
    assert "closes" in early.reasons
    winners = [
        _closed(
            cfg,
            Decimal("2") if index % 5 else Decimal("1"),
            index,
            "2026-12-12-s1-exits-v2",
        )
        for index in range(100)
    ]
    baseline = [_closed(cfg, Decimal("0.5"), index, cfg.config_version) for index in range(100)]
    ready = promotion_for(
        winners,
        baseline,
        equity=Decimal("1000"),
        days=14,
        ticket=Decimal("25"),
    )
    assert ready.eligible
    assert ready.beats_baseline
    assert ready.psr is not None
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    ledger.close()
    text = render_report(cfg)
    assert "live_trading: off" in text
    assert "2026-12-12-s1-exits-v2" in text
    assert "go-live bar:" in text
    assert "expectancy_without_top3_winners:" in text
    assert "retire candidate: no" in text


def _closed(  # type: ignore[no-untyped-def]
    cfg,
    pnl: Decimal,
    index: int,
    version: str,
    *,
    opened_ms: int | None = None,
    closed_ts: str | None = None,
):
    pos, _trade = open_position(
        _facts(mint=f"{index:032d}"[:32]),
        replace(cfg, config_version=version),
        position_id=f"p{index:06d}",
        ts="t",
        epoch_ms=1_000 + index if opened_ms is None else opened_ms,
    )
    pos.status = "closed"
    if closed_ts is None:
        pos.closed_ts = f"2026-12-{12 + index // 50:02d}T00:00:{index % 60:02d}Z"
    else:
        pos.closed_ts = closed_ts
    pos.realized_pnl_usd = pnl
    return pos


def test_replay_script_on_a_marked_position(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    pos = _pos(cfg, opened_ms=1_000)
    pos.status = "closed"
    pos.closed_ts = "2026-12-12T00:00:00Z"
    pos.realized_pnl_usd = Decimal("-4")
    pos.tokens_remaining = Decimal(0)
    try:
        ledger.save_position(pos)
        ledger.add_position_mark(
            position_id=pos.position_id,
            mint=pos.mint,
            ts="t2",
            poll_ms=120_000,
            price=pos.entry_price * Decimal("2.5"),
            latency_ms=10,
            pair_created_at=None,
            price_change="",
        )
    finally:
        ledger.close()
    completed = subprocess.run(
        [sys.executable, "scripts/replay_s1_exits.py", "--ledger", str(cfg.ledger_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert "S1 exit replay" in completed.stdout
    assert "positions: 1" in completed.stdout


def test_replay_stop_uses_protective_mid_once_the_sample_advances() -> None:
    cfg = load_funnel_config()
    pos = _pos(cfg, opened_ms=0)
    marks = [
        (20_000, pos.entry_price * Decimal("0.95")),
        (30_000, pos.entry_price * Decimal("0.50")),
    ]
    stop = pos.entry_price * (Decimal(1) + cfg.fast_rug_hard_stop_pct)
    at_stop = sell_fill(
        pos.tokens_original,
        stop,
        pos.cost_usd_original,
        cfg.fee_bps_per_side,
        cfg.slippage_bps,
    )
    at_wick = sell_fill(
        pos.tokens_original,
        pos.entry_price * Decimal("0.50"),
        pos.cost_usd_original,
        cfg.fee_bps_per_side,
        cfg.slippage_bps,
    )
    row = compare_position(pos, marks, cfg)
    assert at_stop.pnl_usd is not None and at_wick.pnl_usd is not None
    assert at_stop.pnl_usd > at_wick.pnl_usd
    assert row.s1_pnl == at_stop.pnl_usd
    assert row.s0_replayed_pnl == at_stop.pnl_usd
    assert row.end_of_marks is False


def test_replay_velocity_stop_works_past_two_minutes() -> None:
    cfg = load_funnel_config()
    pos = _pos(cfg, opened_ms=0)
    marks = [
        (60_000, pos.entry_price),
        (120_000, pos.entry_price),
        (170_000, pos.entry_price * Decimal("0.89")),
        (175_000, pos.entry_price * Decimal("1.50")),
    ]
    stopped = sell_fill(
        pos.tokens_original,
        pos.entry_price * Decimal("0.89"),
        pos.cost_usd_original,
        cfg.fee_bps_per_side,
        cfg.slippage_bps,
    )
    rally = sell_fill(
        pos.tokens_original,
        pos.entry_price * Decimal("1.50"),
        pos.cost_usd_original,
        cfg.fee_bps_per_side,
        cfg.slippage_bps,
    )
    row = compare_position(pos, marks, cfg)
    assert stopped.pnl_usd is not None and rally.pnl_usd is not None
    assert rally.pnl_usd > 0 > row.s1_pnl
    assert row.s1_pnl == stopped.pnl_usd
    assert row.s0_replayed_pnl == stopped.pnl_usd
    assert row.end_of_marks is False


def test_replay_skips_forward_marks_and_reports_the_harness(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    current = _shut(cfg, position_id="p000001", mint="A" * 32)
    forward_only = _shut(cfg, position_id="p000002", mint="B" * 32)
    legacy = _shut(
        cfg,
        position_id="p000003",
        mint="C" * 32,
        version="2026-12-05-paper",
    )
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    try:
        for pos in (current, forward_only, legacy):
            ledger.save_position(pos)
        for pos in (current, legacy):
            ledger.add_position_mark(
                position_id=pos.position_id,
                mint=pos.mint,
                ts="t2",
                poll_ms=60_000,
                price=pos.entry_price * Decimal("1.05"),
                latency_ms=1,
                pair_created_at=None,
                price_change="",
            )
        ledger.schedule_forward(forward_only.mint, forward_only.opened_ms, (3600,))
        due = ledger.due_forward(forward_only.opened_ms + 3_600_000, 5)
        assert len(due) == 1
        ledger.fill_forward(due[0][0], forward_only.entry_price * Decimal("3"), "fwd")
    finally:
        ledger.close()
    code, text = run_replay(["--ledger", str(cfg.ledger_path)])
    assert code == 0
    assert "positions: 1" in text.splitlines()
    assert "skipped_no_position_marks=1" in text.splitlines()
    assert "end_of_marks=1" in text.splitlines()
    assert text.splitlines()[4].startswith("S0_actual ")
    assert text.splitlines()[5].startswith("S0_replayed ")
    assert text.splitlines()[6].startswith("S1_replayed ")
    assert _report_field(text, "S0_actual", "realized") == "-4.00000000"
    assert _report_field(text, "S0_replayed", "realized") != "-4.00000000"
    code, wider = run_replay(["--ledger", str(cfg.ledger_path), "--include-legacy"])
    assert code == 0
    assert "positions: 2" in wider.splitlines()
    assert "skipped_no_position_marks=1" in wider.splitlines()
    assert "end_of_marks=2" in wider.splitlines()


def _shut(cfg, *, position_id: str, mint: str, version: str | None = None):  # type: ignore[no-untyped-def]
    used = cfg if version is None else replace(cfg, config_version=version)
    pos, _trade = open_position(
        _facts(mint=mint),
        used,
        position_id=position_id,
        ts="t",
        epoch_ms=1_000,
    )
    pos.status = "closed"
    pos.closed_ts = "2026-12-12T00:00:00Z"
    pos.realized_pnl_usd = Decimal("-4")
    pos.tokens_remaining = Decimal(0)
    return pos


def _report_field(text: str, label: str, key: str) -> str:
    prefix = f"{label} "
    for line in text.splitlines():
        if line.startswith(prefix):
            for part in line.split():
                if part.startswith(f"{key}="):
                    return part.split("=", 1)[1]
    raise AssertionError(label)


def test_shadow_router_falls_through_to_grok_and_uses_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_post(base: str, prompt: str, timeout: float, *, key: str) -> str | None:
        del prompt, timeout
        calls.append(base)
        if "x.ai" not in base:
            return None
        return (
            '{"organic":0.1,"late":0.2,"exit_risk":0.3,"take":0.4,'
            '"trend_fit":0.5,"virality":0.6,"community_signals":0.7,"launch_timing":0.8}'
        )

    monkeypatch.setattr(shadow_mod, "_post_chat", fake_post)
    monkeypatch.setenv("PUMPGROK_GROK__API_KEY", "present")
    monkeypatch.setattr(shadow_mod, "_charge", lambda: True)
    router = shadow_mod.ShadowRouter(
        base_url="http://10.20.10.19:8000/v1",
        provider="auto",
        clock=FixtureClock(10),
    )
    first = router.assess("Mint111", "hello")
    second = router.assess("Mint111", "hello")
    assert first is not None and first.view is not None and first.view.take == Decimal("0.4")
    assert second is not None and second.view is not None
    assert calls == [
        "http://10.20.10.19:8000/v1",
        "https://api.x.ai/v1",
        "http://10.20.10.19:8000/v1",
    ]
    deep = shadow_mod.ShadowRouter(
        base_url="http://10.20.10.19:8000/v1/",
        provider="deepseek",
        clock=FixtureClock(10),
    )
    assert deep.assess("Mint111", "hello") is None
    monkeypatch.delenv("PUMPGROK_GROK__API_KEY", raising=False)
    bare = shadow_mod.ShadowRouter(
        base_url="http://10.20.10.19:8000/v1",
        provider="grok",
        clock=FixtureClock(10),
    )
    assert bare.assess("Mint111", "x") is None
    monkeypatch.setenv("PUMPGROK_GROK__API_KEY", "present")
    monkeypatch.setattr(shadow_mod, "_charge", lambda: False)
    assert bare.assess("Other", "x") is None
    shadow_mod.arm_shadow("http://10.20.10.19:8000/v1", "auto", FixtureClock(1))
    shadow_mod.install_shadow(_Quiet())


def test_shadow_budget_debit_is_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert shadow_mod._charge() is True

    def broken(path: object) -> object:
        del path
        raise shadow_mod.BudgetUnavailable("down")

    monkeypatch.setattr(shadow_mod, "LayeredBudget", broken)
    assert shadow_mod._charge() is False


class _Quiet:
    def assess(self, mint: str, text: str) -> None:
        del mint, text


def test_shadow_post_reads_a_chat_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Response:
        def __init__(self, status: int, body: object) -> None:
            self.status_code = status
            self._body = body

        def json(self) -> object:
            return self._body

    def post(url: str, **kwargs: object) -> _Response:
        del url, kwargs
        return _Response(
            200,
            {"choices": [{"message": {"content": '{"take": 0.2}'}}]},
        )

    monkeypatch.setattr(httpx, "post", post)
    assert _post_chat("http://example.test/v1", "hi", 0.1, key="") == '{"take": 0.2}'
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: _Response(503, {}))
    assert _post_chat("https://api.x.ai/v1", "hi", 0.1, key="present") is None

    def boom(*args: object, **kwargs: object) -> _Response:
        del args, kwargs
        raise httpx.HTTPError("down")

    monkeypatch.setattr(httpx, "post", boom)
    assert _post_chat("http://example.test/v1", "hi", 0.1, key="") is None
    assert parse_shadow_json('{"organic": 2}') is None
    assert parse_shadow_json("[1, 2]") is None


def test_telegram_arms_without_a_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUMPGROK_TELEGRAM_API_ID", "1")
    monkeypatch.setenv("PUMPGROK_TELEGRAM_API_HASH", "hash")
    monkeypatch.setenv("PUMPGROK_TELEGRAM_SESSION", "session")
    assert listener_status() == "configured"
    assert arm_telegram() == "library_missing"
    assert ingest_message("Kit0", "no mint here") == 0

    def boom() -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(telegram_mod, "_arm", boom)
    assert arm_telegram() == "inactive"


def test_phase2_x_search_notices_a_key_without_sending(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PUMPGROK_GROK__API_KEY", raising=False)
    assert x_search_status(enabled=True) == "no_key"
    monkeypatch.setenv("PUMPGROK_GROK__API_KEY", "present")
    assert x_search_status(enabled=True) == "ready_not_sent"
    assert smart_tiebreak((None, Decimal("-1")), enabled=True, cap=Decimal("0.2")) == 0


def test_bad_snapshot_does_not_open() -> None:
    assert load_facts("not-json", price=Decimal("1"), liquidity=Decimal("2")) is None
    facts = dump_facts(_facts())
    loaded = load_facts(facts, price=Decimal("0.7"), liquidity=Decimal("20000"))
    assert loaded is not None and loaded.price_usd == Decimal("0.7")
    assert load_facts('{"mint": 1}', price=Decimal("1"), liquidity=Decimal("2")) is None
    assert load_facts("[]", price=Decimal("1"), liquidity=Decimal("2")) is None
    empty = '{"mint":"m","symbol":"S","creator":""}'
    assert load_facts(empty, price=Decimal("1"), liquidity=Decimal("2")) is None
    bad = facts.replace('"twitter=1"', '"twitter=1","lp_locked_pct":"nope"')
    assert load_facts(bad, price=Decimal("1"), liquidity=Decimal("2")) is not None
    social = build_facts(
        _MINT,
        {},
        [
            {
                "info": {
                    "socials": [{"type": "twitter"}, {"type": "bad type"}],
                    "websites": [{"url": "https://example.com"}],
                }
            }
        ],
    )
    assert social.social_text == "twitter=1 website=1"
