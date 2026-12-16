"""Paper funnel gates, fills, exits, ledger, and the signal hook."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.funnel.config import FunnelConfigError, load_funnel_config
from pumpgrok.funnel.cycle import judge, open_position
from pumpgrok.funnel.exits import plan_exit
from pumpgrok.funnel.fills import buy_fill, sell_fill
from pumpgrok.funnel.gates import evaluate_gates
from pumpgrok.funnel.judge import PaperJudge, install_judge, note_judgement
from pumpgrok.funnel.kill import kill_switch_engaged
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import build_facts
from pumpgrok.funnel.models import Mark, TokenFacts
from pumpgrok.funnel.report import render_report
from pumpgrok.funnel.session import run_once
from pumpgrok.funnel.signals import ConfigSignal, NullSignal
from pumpgrok.replay.clock import FixtureClock

_MINT = "A" * 40 + "pump"
_MINT_B = "B" * 40 + "pump"


def _cfg(tmp_path: Path):
    loaded = load_funnel_config()
    return replace(
        loaded,
        ledger_path=tmp_path / "funnel.sqlite",
        kill_switch_file=tmp_path / "KILLSWITCH",
        max_open_positions=1,
        reevaluate_seconds=600,
    )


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
        "price_usd": Decimal("0.001"),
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
        "smart_wallets_inside": 0,
        "smart_wallets_selling": 0,
        "quote_reserve_sol": Decimal("100"),
    }
    base.update(overrides)
    return TokenFacts(**base)  # type: ignore[arg-type]


def test_packaged_thresholds_match_the_stated_gates() -> None:
    cfg = load_funnel_config()
    assert cfg.min_lp_locked_pct == Decimal("90")
    assert cfg.max_top10_holder_pct == Decimal("30")
    assert cfg.max_insider_network_pct == Decimal("20")
    assert cfg.min_volume_m5_usd == Decimal("3000")
    assert cfg.ticket_usd == Decimal("25")
    assert cfg.max_open_positions == 4
    assert cfg.daily_loss_halt_usd == Decimal("50")
    assert cfg.fee_bps_per_side == 125
    assert cfg.slippage_bps == 100
    assert cfg.hard_stop_pct == Decimal("-0.25")
    assert cfg.liquidity_drop_pct == Decimal("0.30")
    assert cfg.max_hold_seconds == 21600
    assert cfg.min_entry_liquidity_usd == Decimal("8000")
    assert cfg.min_quote_reserve_sol == Decimal("70")
    assert cfg.min_age_seconds == 600
    assert cfg.scout_interval_seconds == 300
    assert cfg.scout_max_mints == 10
    assert cfg.take_profit[0].sell_fraction_of_original == Decimal("0.40")
    assert cfg.take_profit[-1].sell_fraction_of_original == Decimal("0.80")
    weights = {caller.name: caller.weight for caller in cfg.callers}
    assert weights["Kit0"] == Decimal("0.1")
    assert weights["Tradewiki Wiki"] == Decimal(0)
    assert weights["TrashBoat"] == Decimal("-0.1")
    assert weights["BAY BAY"] == Decimal(0)
    assert weights["Kamello"] == Decimal(0)
    assert cfg.signal_min_calls == 30
    assert cfg.config_version == "2026-12-16-halt-latch"
    assert cfg.count_versions == (
        "2026-12-05-paper",
        "2026-12-06-paper-measure",
        "2026-12-10-fast-rug",
        "2026-12-16-halt-latch",
    )
    assert cfg.fast_rug_window_seconds == 180
    assert cfg.fast_rug_poll_seconds == 5
    assert cfg.fast_rug_liquidity_drop_pct == Decimal("0.12")
    assert cfg.fast_rug_hard_stop_pct == Decimal("-0.12")
    assert cfg.max_top10_holder_pct == Decimal("30")
    assert cfg.reject_danger_risks is True
    assert cfg.min_m5_vs_hour_multiple == Decimal("3")
    assert cfg.ledger_path.name == "paper_funnel.sqlite"


def test_gates_fail_closed_when_a_fact_is_missing() -> None:
    cfg = load_funnel_config()
    result = evaluate_gates(_facts(lp_locked_pct=None, lp_kind="missing"), cfg)
    assert not result.passed
    assert "lp_blind" in result.reasons


def test_bonding_curve_lock_is_not_an_amm_lock() -> None:
    cfg = load_funnel_config()
    result = evaluate_gates(
        _facts(lp_kind="bonding_curve", lp_locked_pct=Decimal("100")),
        cfg,
    )
    assert result.reasons == ("lp_bonding_curve",) or "lp_bonding_curve" in result.reasons


def test_passing_mint_has_no_reasons() -> None:
    cfg = load_funnel_config()
    result = evaluate_gates(_facts(), cfg)
    assert result.passed
    assert result.reasons == ()


def test_round_trip_fee_is_about_two_and_a_half_percent() -> None:
    ticket = Decimal("100")
    buy = buy_fill(ticket, Decimal("1"), 125, 0)
    sell = sell_fill(buy.tokens, Decimal("1"), ticket, 125, 0)
    kept = (ticket + sell.pnl_usd) / ticket
    assert abs(kept - (Decimal("0.9875") ** 2)) < Decimal("0.0000001")


def test_slippage_makes_the_round_trip_worse() -> None:
    ticket = Decimal("100")
    flat = sell_fill(buy_fill(ticket, Decimal("1"), 125, 0).tokens, Decimal("1"), ticket, 125, 0)
    slipped_buy = buy_fill(ticket, Decimal("1"), 125, 100)
    slipped = sell_fill(slipped_buy.tokens, Decimal("1"), ticket, 125, 100)
    assert slipped.pnl_usd < flat.pnl_usd


def test_exit_ladder_trail_time_liquidity_and_dev_sell(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    pos, _trade = open_position(_facts(), cfg, position_id="p000001", ts="t", epoch_ms=0)
    hard = plan_exit(
        pos, Mark(Decimal("0.0007"), Decimal("20000"), Decimal("2"), False), cfg, 1_000, kill=False
    )
    assert hard is not None and hard.reason == "hard_stop"
    rich = plan_exit(
        pos,
        Mark(pos.entry_price * Decimal("3"), Decimal("20000"), Decimal("2"), False),
        cfg,
        1_000,
        kill=False,
    )
    assert rich is not None and rich.reason.startswith("take_profit_")
    liq = plan_exit(
        pos,
        Mark(pos.entry_price, pos.entry_liquidity_usd * Decimal("0.5"), Decimal("2"), False),
        cfg,
        1_000,
        kill=False,
    )
    assert liq is not None and liq.reason == "liquidity_drop"
    dev = plan_exit(
        pos, Mark(pos.entry_price, Decimal("20000"), Decimal("1"), False), cfg, 1_000, kill=False
    )
    assert dev is not None and dev.reason == "dev_sell"
    pos.tokens_remaining = pos.tokens_original * Decimal("0.2")
    pos.peak_price = pos.entry_price * Decimal("1.4")
    trail = plan_exit(
        pos,
        Mark(pos.peak_price * Decimal("0.6"), Decimal("20000"), Decimal("2"), False),
        cfg,
        1_000,
        kill=False,
    )
    assert trail is not None and trail.reason == "trailing_stop"
    held = plan_exit(
        pos,
        Mark(pos.entry_price, Decimal("20000"), Decimal("2"), False),
        cfg,
        21_600_000,
        kill=False,
    )
    assert held is None
    pos.peak_price = pos.entry_price
    timed = plan_exit(
        pos,
        Mark(pos.entry_price, Decimal("20000"), Decimal("2"), False),
        cfg,
        21_600_000,
        kill=False,
    )
    assert timed is not None and timed.reason == "time_stop"
    pos.entry_top_holder_pct = Decimal("12")
    whale = plan_exit(
        pos,
        Mark(pos.entry_price, Decimal("20000"), Decimal("2"), False, top_holder_pct=Decimal("6")),
        cfg,
        1_000,
        kill=False,
    )
    assert whale is not None and whale.reason == "whale_dump"


def test_signal_is_not_called_when_gates_fail() -> None:
    cfg = load_funnel_config()

    class Boom:
        def weight(self, mint: str) -> Decimal:
            raise AssertionError(mint)

    judged = judge(_facts(mint_revoked=False), cfg, Boom())
    assert not judged.passed
    assert judged.weight is None


def test_negative_weight_cannot_block_a_pass() -> None:
    cfg = load_funnel_config()

    class Negative:
        def weight(self, mint: str) -> Decimal:
            del mint
            return Decimal("-5")

    judged = judge(_facts(), cfg, Negative())
    assert judged.passed
    assert judged.weight == Decimal("-5")


def test_rugcheck_curve_parses_as_bonding_curve() -> None:
    rug = {
        "mintAuthority": None,
        "freezeAuthority": None,
        "creator": "Creator",
        "rugged": False,
        "risks": [],
        "graphInsidersDetected": 0,
        "topHolders": [{"address": "Wallet", "pct": Decimal("10"), "insider": False}],
        "markets": [{"marketType": "pump_fun", "lp": {"lpLockedPct": Decimal("100")}}],
        "knownAccounts": {},
    }
    facts = build_facts(_MINT, rug, None)
    assert facts.lp_kind == "bonding_curve"
    assert facts.mint_revoked is True
    assert facts.insider_network_pct is None


def test_amm_pool_is_left_out_of_top10() -> None:
    rug = {
        "mintAuthority": None,
        "freezeAuthority": None,
        "creator": "Creator",
        "rugged": False,
        "risks": [],
        "topHolders": [
            {"address": "Pool", "owner": "Pool", "pct": Decimal("80"), "insider": False},
            {"address": "Wallet", "pct": Decimal("10"), "insider": False},
        ],
        "markets": [
            {
                "marketType": "pump_fun_amm",
                "pubkey": "Pool",
                "lp": {
                    "lpLockedPct": Decimal("95"),
                    "baseUSD": Decimal("8000"),
                    "quoteUSD": Decimal("8000"),
                    "quote": Decimal("100"),
                    "quoteMint": "So11111111111111111111111111111111111111112",
                },
            }
        ],
        "knownAccounts": {"Pool": {"type": "AMM"}},
    }
    facts = build_facts(_MINT, rug, None)
    assert facts.lp_kind == "amm"
    assert facts.lp_locked_pct == Decimal("95")
    assert facts.top10_holder_pct == Decimal("10")


def test_config_rejects_a_key_in_the_url(tmp_path: Path) -> None:
    source = (
        Path(load_funnel_config.__code__.co_filename).resolve().parents[1]
        / "config"
        / "paper_funnel.toml"
    )
    text = source.read_text(encoding="utf-8").replace(
        "https://api.rugcheck.xyz/v1/stats/new_tokens",
        "https://api.rugcheck.xyz/v1/stats/new_tokens?api-key=abcd",
    )
    path = tmp_path / "bad.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(FunnelConfigError):
        load_funnel_config(path)


def test_kill_file_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    flag = tmp_path / "KILLSWITCH"
    monkeypatch.delenv("PUMPGROK_KILLSWITCH", raising=False)
    assert not kill_switch_engaged(flag)
    flag.write_text("stop\n", encoding="utf-8")
    assert kill_switch_engaged(flag)
    flag.unlink()
    monkeypatch.setenv("PUMPGROK_KILLSWITCH", "1")
    assert kill_switch_engaged(flag)


class _Feed:
    def __init__(self, facts: dict[str, TokenFacts], marks: dict[str, Mark]) -> None:
        self._facts = facts
        self._marks = marks

    async def start(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def status(self) -> str:
        return "scripted"

    async def poll_mints(self) -> list[str]:
        return list(self._facts)

    async def load(self, mint: str) -> TokenFacts | None:
        return self._facts.get(mint)

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None:
        del want_creator
        return self._marks.get(mint)


class _Weighted:
    def __init__(self, weights: dict[str, Decimal]) -> None:
        self._weights = weights
        self.calls: list[str] = []

    def weight(self, mint: str) -> Decimal:
        self.calls.append(mint)
        return self._weights[mint]

    def take_calls(self) -> tuple[object, ...]:
        return ()


@pytest.mark.asyncio
async def test_higher_weight_takes_the_only_slot(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    low = _facts(mint=_MINT, symbol="LOW")
    high = _facts(mint=_MINT_B, symbol="HIGH")
    feed = _Feed({low.mint: low, high.mint: high}, {})
    signal = _Weighted({low.mint: Decimal("1"), high.mint: Decimal("9")})
    ledger = Ledger(cfg.ledger_path)
    clock = FixtureClock(1_700_000_000)
    try:
        stats = await run_once(feed, ledger, cfg, clock, signal)
    finally:
        ledger.close()
    assert stats.opened == 1
    assert signal.calls == [low.mint, high.mint] or set(signal.calls) == {low.mint, high.mint}
    report = render_report(cfg)
    assert "HIGH" in report
    assert "open positions: 1" in report


@pytest.mark.asyncio
async def test_kill_switch_flattens_and_blocks_entries(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ledger = Ledger(cfg.ledger_path)
    clock = FixtureClock(1_700_000_000)
    facts = _facts()
    pos, trade = open_position(facts, cfg, position_id="p000001", ts=clock.utc_iso(), epoch_ms=1)
    ledger.save_position(pos)
    ledger.add_trade(trade)
    cfg.kill_switch_file.write_text("stop\n", encoding="utf-8")
    mark = Mark(Decimal("0.002"), Decimal("20000"), Decimal("2"), False)
    feed = _Feed({facts.mint: facts}, {facts.mint: mark})
    try:
        stats = await run_once(feed, ledger, cfg, clock, NullSignal())
        closed = ledger.closed_positions()
    finally:
        ledger.close()
    assert stats.opened == 0
    assert stats.closed == 1
    assert closed[0].last_reason == "kill_switch"


def test_logged_call_does_not_bypass_a_failed_gate() -> None:
    cfg = load_funnel_config()
    signal = ConfigSignal(cfg.callers)
    signal.submit("Kit0", _MINT)
    judged = judge(_facts(mint_revoked=False), cfg, signal)
    assert not judged.passed
    assert judged.weight is None
    assert signal.weight(_MINT) == Decimal("0.1")


@pytest.mark.asyncio
async def test_kit0_wins_the_tie_and_ticket_stays_fixed(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    signal = ConfigSignal(cfg.callers)
    kit = _facts(mint=_MINT, symbol="KIT")
    trash = _facts(mint=_MINT_B, symbol="TRASH")
    signal.submit("TrashBoat", trash.mint)
    signal.submit("Kit0", kit.mint)
    feed = _Feed({kit.mint: kit, trash.mint: trash}, {})
    ledger = Ledger(cfg.ledger_path)
    clock = FixtureClock(1_700_000_000)
    try:
        stats = await run_once(feed, ledger, cfg, clock, signal)
        opens = ledger.open_positions()
    finally:
        ledger.close()
    assert stats.opened == 1
    assert opens[0].symbol == "KIT"
    assert opens[0].cost_usd_original == Decimal("25")


@pytest.mark.asyncio
async def test_negative_caller_still_enters_when_it_is_the_only_pass(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    signal = ConfigSignal(cfg.callers)
    trash = _facts(mint=_MINT, symbol="TRASH")
    signal.submit("TrashBoat", trash.mint)
    feed = _Feed({trash.mint: trash}, {})
    ledger = Ledger(cfg.ledger_path)
    clock = FixtureClock(1_700_000_000)
    try:
        stats = await run_once(feed, ledger, cfg, clock, signal)
        opens = ledger.open_positions()
    finally:
        ledger.close()
    assert stats.opened == 1
    assert opens[0].cost_usd_original == Decimal("25")


def test_call_log_keeps_forward_return_and_holds_the_config_weight(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    ledger = Ledger(cfg.ledger_path)
    try:
        ledger.add_signal_call(
            caller="Kit0",
            mint=_MINT,
            ts="2026-12-05T00:00:00.000000Z",
            epoch_ms=1_000,
            configured_weight=Decimal("0.1"),
        )
        ledger.mark_signal_mint(_MINT, Decimal("1"), "2026-12-05T00:00:01.000000Z", 2_000)
        first = ledger.signal_caller_stats()
        ledger.mark_signal_mint(_MINT, Decimal("1.2"), "2026-12-05T00:05:00.000000Z", 3_000)
        stats = ledger.signal_caller_stats()
    finally:
        ledger.close()
    assert first[0][3] == 0
    caller, weight, count, priced, mean = stats[0]
    assert caller == "Kit0"
    assert weight == Decimal("0.1")
    assert count == 1
    assert priced == 1
    assert mean == Decimal("0.2")
    report = render_report(cfg)
    assert "Kit0 weight=0.10000000 calls=1 priced=1" in report
    assert "config_weight_held" in report
    assert "rescore_ready" not in report


def test_zero_weight_callers_do_not_move_the_rank() -> None:
    signal = ConfigSignal(load_funnel_config().callers)
    signal.submit("Tradewiki Wiki", _MINT)
    signal.submit("BAY BAY", _MINT)
    signal.submit("Kamello", _MINT)
    assert signal.weight(_MINT) == Decimal(0)
    signal.submit("Kit0", _MINT)
    signal.submit("TrashBoat", _MINT)
    assert signal.weight(_MINT) == Decimal(0)


def test_article_thresholds_reject_dev_flow_runup_and_honeypot() -> None:
    cfg = load_funnel_config()
    assert cfg.min_m5_vs_hour_multiple == Decimal("3")
    assert cfg.max_creator_holder_pct == Decimal("5")
    assert cfg.max_runup_pct == Decimal("300")
    assert cfg.rug_recheck_seconds == 15
    assert cfg.entry_stages == (Decimal("1"),)
    assert cfg.judge_enabled is False
    assert cfg.smart_wallet_gate is False
    assert "creator_cap" in evaluate_gates(_facts(creator_holder_pct=Decimal("6")), cfg).reasons
    assert "buy_sell" in evaluate_gates(_facts(buys_m5=1, sells_m5=4), cfg).reasons
    assert "buy_sell" not in evaluate_gates(_facts(buys_m5=5, sells_m5=5), cfg).reasons
    assert "runup" in evaluate_gates(_facts(runup_pct=Decimal("301")), cfg).reasons
    assert "runup" not in evaluate_gates(_facts(runup_pct=Decimal("300")), cfg).reasons
    assert "honeypot" in evaluate_gates(_facts(buys_h1=20, sells_h1=0), cfg).reasons
    assert "too_new" in evaluate_gates(_facts(age_seconds=60), cfg).reasons
    assert "liquidity_floor" in evaluate_gates(_facts(liquidity_usd=Decimal("7000")), cfg).reasons
    paced = evaluate_gates(
        _facts(volume_m5_usd=Decimal("4000"), volume_h1_usd=Decimal("120000")),
        cfg,
    )
    assert "volume_pace" in paced.reasons


def test_smart_wallet_gate_requires_listed_holders_and_no_sellers() -> None:
    cfg = replace(load_funnel_config(), smart_wallet_gate=True, min_smart_wallets=2)
    short = evaluate_gates(_facts(smart_wallets_inside=1, smart_wallets_selling=0), cfg)
    held = evaluate_gates(_facts(smart_wallets_inside=2, smart_wallets_selling=0), cfg)
    selling = evaluate_gates(_facts(smart_wallets_inside=2, smart_wallets_selling=1), cfg)
    assert "smart_wallets" in short.reasons
    assert held.passed
    assert "smart_wallet_selling" in selling.reasons


@pytest.mark.asyncio
async def test_judge_logs_a_pass_and_calibrates_the_close(tmp_path: Path) -> None:
    cfg = replace(_cfg(tmp_path), judge_enabled=True)
    install_judge(PaperJudge())
    note_judgement(
        _MINT,
        organic=Decimal("0.7"),
        late=Decimal("0.2"),
        exit_risk=Decimal("0.8"),
        take=Decimal("0.6"),
    )
    facts = _facts()
    mark = Mark(Decimal("0.0004"), Decimal("20000"), Decimal("2"), False)
    feed = _Feed({facts.mint: facts}, {facts.mint: mark})
    ledger = Ledger(cfg.ledger_path)
    clock = FixtureClock(1_700_000_000)
    try:
        await run_once(feed, ledger, cfg, clock, ConfigSignal(cfg.callers))
        clock.advance_to(clock.now() + 30)
        await run_once(feed, ledger, cfg, clock, ConfigSignal(cfg.callers))
        notes = ledger.judge_notes()
    finally:
        ledger.close()
        install_judge(PaperJudge())
    assert len(notes) == 1
    assert str(notes[0]["realized_exit_risk"]) == "1"
    assert "exit_risk" in render_report(cfg)


@pytest.mark.asyncio
async def test_second_stage_adds_the_rest_of_the_ticket(tmp_path: Path) -> None:
    cfg = replace(
        _cfg(tmp_path),
        entry_stages=(Decimal("0.5"), Decimal("0.5")),
        stage_gap_seconds=0,
        max_open_positions=4,
    )
    facts = _facts()
    feed = _Feed({facts.mint: facts}, {})
    ledger = Ledger(cfg.ledger_path)
    clock = FixtureClock(1_700_000_000)
    try:
        await run_once(feed, ledger, cfg, clock, NullSignal())
        first = ledger.open_positions()[0]
        clock.advance_to(clock.now() + 5)
        await run_once(feed, ledger, cfg, clock, NullSignal())
        second = ledger.open_positions()[0]
    finally:
        ledger.close()
    assert first.stages_done == 1
    assert first.cost_usd_original == Decimal("12.5")
    assert second.stages_done == 2
    assert second.cost_usd_original == Decimal("25")
