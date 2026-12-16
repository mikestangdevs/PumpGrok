"""Sleeve daily-loss halts. These reproduce the 2026-12-13 paper blotter.

S1 booked a large realized loss and kept opening. S0 halted. The pooled day
was halted. Exits on open positions still have to run, and the next bot day
clears the flag.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.funnel.config import load_funnel_config
from pumpgrok.funnel.cycle import open_position, unrealized_pnl
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Judgement, Mark, TokenFacts, Trade
from pumpgrok.funnel.session import _halted, run_once
from pumpgrok.funnel.signals import ConfigSignal, NullSignal
from pumpgrok.funnel.sleeve_halt import main as halt_main
from pumpgrok.funnel.sleeve_runner import advance_sleeves
from pumpgrok.funnel.sleeves import is_baseline_position, loss_limit_hit
from pumpgrok.replay.clock import FixtureClock

_S1 = "2026-12-12-s1-exits-v2"
_S2 = "2026-12-12-s2-pullback-entry"
_MINT_A = "A" * 32
_MINT_B = "B" * 32
_MINT_C = "C" * 32
_DAY = datetime(2026, 12, 13, 23, 33, tzinfo=UTC)
_NEXT = datetime(2026, 12, 14, 0, 5, tzinfo=UTC)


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


def _facts(mint: str, symbol: str = "TEST") -> TokenFacts:
    return TokenFacts(
        mint=mint,
        symbol=symbol,
        mint_revoked=True,
        freeze_revoked=True,
        lp_locked_pct=Decimal("100"),
        lp_kind="amm",
        top10_holder_pct=Decimal("20"),
        insider_network_pct=Decimal("5"),
        volume_m5_usd=Decimal("5000"),
        volume_h1_usd=Decimal("20000"),
        liquidity_usd=Decimal("20000"),
        price_usd=Decimal("1"),
        creator="Creator11111111111111111111111111111111",
        creator_holder_pct=Decimal("2"),
        rugged=False,
        danger_risks=(),
        buys_m5=8,
        sells_m5=3,
        buys_h1=8,
        sells_h1=3,
        runup_pct=Decimal("10"),
        age_seconds=700,
        quote_reserve_sol=Decimal("100"),
        social_text="twitter=1",
    )


def _ledger(cfg) -> Ledger:
    return Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )


def _book_loss(
    ledger: Ledger,
    cfg,
    version: str,
    pnl: Decimal,
    ts: str,
    mint: str,
    position_id: str,
    *,
    trade_version: str | None = None,
) -> None:
    """Close a sleeve position the way the session books the sell.

    ``add_trade`` without a version uses the session ledger version, which is
    S0. That is the row the live blotter wrote for S1 exits.
    """
    pos, _buy = open_position(
        _facts(mint, "LOST"),
        replace(cfg, config_version=version),
        position_id=position_id,
        ts=ts,
        epoch_ms=1_000,
    )
    pos.status = "closed"
    pos.closed_ts = ts
    pos.tokens_remaining = Decimal(0)
    pos.cost_usd_remaining = Decimal(0)
    pos.realized_pnl_usd = pnl
    ledger.save_position(pos)
    ledger.add_trade(
        Trade(
            position_id=pos.position_id,
            mint=pos.mint,
            symbol=pos.symbol,
            side="sell",
            ts=ts,
            epoch_ms=2_000,
            size_usd=Decimal("25"),
            fill_price=pos.entry_price,
            token_amount=pos.tokens_original,
            fee_usd=Decimal("0"),
            slippage_usd=Decimal("0"),
            pnl_usd=pnl,
            reason="hard_stop",
        ),
        config_version=trade_version,
    )


def _book_row(ledger: Ledger, version: str) -> tuple[int, str]:
    row = (
        ledger._conn()
        .execute(
            "SELECT halted, day_pnl_usd FROM sleeve_books WHERE config_version = ?",
            (version,),
        )
        .fetchone()
    )
    assert row is not None
    return int(row["halted"]), str(row["day_pnl_usd"])


def _s1_open(ledger: Ledger) -> list[str]:
    return [pos.position_id for pos in ledger.open_positions() if pos.config_version == _S1]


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


@pytest.mark.asyncio
async def test_sleeve_keeps_entering_past_its_realized_daily_loss(tmp_path: Path) -> None:
    """S1 at a booked loss past $50 still opens, and the book stays unhalted."""
    cfg = _cfg(tmp_path)
    clock = FixtureClock(_DAY.timestamp())
    ts = clock.utc_iso()
    ledger = _ledger(cfg)
    _book_loss(ledger, cfg, _S1, Decimal("-60"), ts, _MINT_A, "p000001")
    winner, buy = open_position(
        _facts(_MINT_B, "WIN"),
        replace(cfg, config_version=_S1),
        position_id="p000002",
        ts=ts,
        epoch_ms=3_000,
    )
    winner.last_price = winner.entry_price * Decimal("20")
    winner.peak_price = winner.last_price
    ledger.save_position(winner)
    ledger.add_trade(buy, config_version=_S1)
    fresh = _facts(_MINT_C, "NEW")
    try:
        stamped = (
            ledger._conn()
            .execute(
                "SELECT config_version FROM trades WHERE position_id = 'p000001' AND side = 'sell'"
            )
            .fetchone()
        )
        assert stamped is not None
        assert stamped["config_version"] == cfg.config_version
        await advance_sleeves(
            _Feed({}, {}),
            ledger,
            cfg,
            [Judgement(fresh, True, ("passed",), Decimal(1))],
            ledger.open_positions(),
            ts=ts,
            now_ms=int(clock.now() * 1000),
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        assert _s1_open(ledger) == ["p000002"]
        halted, day_pnl = _book_row(ledger, _S1)
        assert halted == 1
        assert Decimal(day_pnl) <= Decimal("-50")
    finally:
        ledger.close()


@pytest.mark.asyncio
async def test_sleeve_enters_while_the_pool_is_halted(tmp_path: Path) -> None:
    """Baseline day is past the loss limit and S1 still opens."""
    cfg = _cfg(tmp_path)
    clock = FixtureClock(_DAY.timestamp())
    ts = clock.utc_iso()
    ledger = _ledger(cfg)
    _book_loss(ledger, cfg, cfg.config_version, Decimal("-60"), ts, _MINT_A, "p000001")
    fresh = _facts(_MINT_C, "NEW")
    feed = _Feed({fresh.mint: fresh}, {})
    try:
        assert _halted(ledger, ledger.open_positions(), cfg, ts[:10]) is True
        await run_once(feed, ledger, cfg, clock, NullSignal())
        assert _s1_open(ledger) == []
        halted, day_pnl = _book_row(ledger, _S1)
        assert halted == 0
        assert Decimal(day_pnl) == 0
    finally:
        ledger.close()


@pytest.mark.asyncio
async def test_pullback_sleeve_enters_past_its_realized_daily_loss(tmp_path: Path) -> None:
    cfg = _enable(_cfg(tmp_path), "s2")
    clock = FixtureClock(_DAY.timestamp())
    ts = clock.utc_iso()
    ledger = _ledger(cfg)
    facts = _facts(_MINT_C, "DIP")
    try:
        await advance_sleeves(
            _Feed({}, {}),
            ledger,
            cfg,
            [Judgement(facts, True, ("passed",), Decimal(0))],
            [],
            ts=ts,
            now_ms=1_000,
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        _book_loss(ledger, cfg, _S2, Decimal("-60"), ts, _MINT_A, "p000099")
        await advance_sleeves(
            _Feed({}, {facts.mint: Mark(Decimal("0.70"), Decimal("20000"), Decimal("2"), False)}),
            ledger,
            cfg,
            [],
            ledger.open_positions(),
            ts=ts,
            now_ms=601_000,
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        entered = [pos for pos in ledger.open_positions() if pos.config_version == _S2]
        assert entered == []
        halted, _day_pnl = _book_row(ledger, _S2)
        assert halted == 1
    finally:
        ledger.close()


@pytest.mark.asyncio
async def test_halted_sleeve_still_stops_out_and_the_next_bot_day_enters(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    clock = FixtureClock(_DAY.timestamp())
    ts = clock.utc_iso()
    now_ms = int(clock.now() * 1000)
    ledger = _ledger(cfg)
    _book_loss(ledger, cfg, _S1, Decimal("-60"), ts, _MINT_A, "p000001")
    held, buy = open_position(
        _facts(_MINT_B, "OPEN"),
        replace(cfg, config_version=_S1),
        position_id="p000002",
        ts=ts,
        epoch_ms=now_ms - 1_000,
    )
    held.creator_checked_ms = now_ms
    ledger.save_position(held)
    ledger.add_trade(buy, config_version=_S1)
    fresh = _facts(_MINT_C, "NEW")
    crash = Mark(held.entry_price * Decimal("0.5"), Decimal("20000"), Decimal("2"), False)
    feed = _Feed({fresh.mint: fresh}, {held.mint: crash})
    try:
        await run_once(feed, ledger, cfg, clock, NullSignal())
        closed = (
            ledger._conn()
            .execute("SELECT status FROM positions WHERE position_id = 'p000002'")
            .fetchone()
        )
        assert closed is not None and closed["status"] == "closed"
        assert _s1_open(ledger) == []
        halted, _day_pnl = _book_row(ledger, _S1)
        assert halted == 1
        clock.advance_to(_NEXT.timestamp())
        await run_once(feed, ledger, cfg, clock, NullSignal())
        opened = _s1_open(ledger)
        assert opened
        halted_next, _pnl_next = _book_row(ledger, _S1)
        assert halted_next == 0
    finally:
        ledger.close()


@pytest.mark.asyncio
async def test_open_loss_halts_before_the_booked_loss_does(tmp_path: Path) -> None:
    """Unrealized loss uses the percent cap when the dollar cap is wider."""
    cfg = replace(
        _cfg(tmp_path),
        daily_loss_halt_usd=Decimal("100"),
        daily_loss_halt_pct=Decimal("0.01"),
    )
    assert loss_limit_hit(Decimal("-20"), cfg) is True
    assert loss_limit_hit(Decimal("-5"), cfg) is False
    ts = "2026-12-13T23:33:00.000000Z"
    ledger = _ledger(cfg)
    held, buy = open_position(
        _facts(_MINT_B, "OPEN"),
        replace(cfg, config_version=_S1),
        position_id="p000001",
        ts=ts,
        epoch_ms=1_000,
    )
    held.last_price = held.entry_price * Decimal("0.1")
    ledger.save_position(held)
    ledger.add_trade(buy, config_version=_S1)
    fresh = _facts(_MINT_C, "NEW")
    try:
        await advance_sleeves(
            _Feed({}, {}),
            ledger,
            cfg,
            [Judgement(fresh, True, ("passed",), Decimal(1))],
            ledger.open_positions(),
            ts=ts,
            now_ms=2_000,
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        assert _s1_open(ledger) == ["p000001"]
        halted, _day_pnl = _book_row(ledger, _S1)
        assert halted == 1
    finally:
        ledger.close()


@pytest.mark.asyncio
async def test_day_halt_latches_through_a_recovery_until_the_next_utc_day(
    tmp_path: Path,
) -> None:
    """A trip stays on after pnl recovers, and the next UTC day clears it."""
    cfg = _cfg(tmp_path)
    day = "2026-12-13T23:33:00.000000Z"
    nxt = "2026-12-14T00:05:00.000000Z"
    ledger = _ledger(cfg)
    _book_loss(ledger, cfg, cfg.config_version, Decimal("-30"), day, _MINT_A, "p000001")
    held, buy = open_position(
        _facts(_MINT_B, "OPEN"),
        cfg,
        position_id="p000002",
        ts=day,
        epoch_ms=1_000,
    )
    held.last_price = held.entry_price * Decimal("0.1")
    ledger.save_position(held)
    ledger.add_trade(buy)
    s1_held, s1_buy = open_position(
        _facts(_MINT_C, "S1"),
        replace(cfg, config_version=_S1),
        position_id="p000003",
        ts=day,
        epoch_ms=1_100,
    )
    s1_held.last_price = s1_held.entry_price * Decimal("0.1")
    ledger.save_position(s1_held)
    ledger.add_trade(s1_buy, config_version=_S1)
    _book_loss(ledger, cfg, _S1, Decimal("-30"), day, "D" * 32, "p000004", trade_version=_S1)
    fresh = _facts("E" * 32, "NEW")
    try:
        assert _halted(ledger, ledger.open_positions(), cfg, day[:10]) is True
        await advance_sleeves(
            _Feed({}, {}),
            ledger,
            cfg,
            [Judgement(fresh, True, ("passed",), Decimal(1))],
            ledger.open_positions(),
            ts=day,
            now_ms=2_000,
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        assert _s1_open(ledger) == ["p000003"]
        assert _book_row(ledger, _S1)[0] == 1

        for pos in ledger.open_positions():
            pos.last_price = pos.entry_price
            ledger.save_position(pos)
        recovered = ledger.open_positions()
        baseline = [pos for pos in recovered if is_baseline_position(cfg, pos)]
        live = ledger.realized_on(day[:10]) + sum(
            (unrealized_pnl(pos, cfg) for pos in baseline), start=Decimal(0)
        )
        assert loss_limit_hit(live, cfg) is False
        s1_live = ledger.realized_for(day[:10], _S1) + sum(
            (unrealized_pnl(pos, cfg) for pos in recovered if pos.config_version == _S1),
            start=Decimal(0),
        )
        assert loss_limit_hit(s1_live, cfg) is False
        assert _halted(ledger, recovered, cfg, day[:10]) is True
        await advance_sleeves(
            _Feed({}, {}),
            ledger,
            cfg,
            [Judgement(fresh, True, ("passed",), Decimal(1))],
            recovered,
            ts=day,
            now_ms=3_000,
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        assert _s1_open(ledger) == ["p000003"]
        assert _book_row(ledger, _S1)[0] == 1
        assert _book_row(ledger, cfg.config_version)[0] == 1

        assert _halted(ledger, recovered, cfg, nxt[:10]) is False
        await advance_sleeves(
            _Feed({}, {}),
            ledger,
            cfg,
            [Judgement(fresh, True, ("passed",), Decimal(1))],
            recovered,
            ts=nxt,
            now_ms=4_000,
            kill=False,
            signal=ConfigSignal(cfg.callers),
        )
        assert len(_s1_open(ledger)) == 2
        assert _book_row(ledger, _S1)[0] == 0
        assert _book_row(ledger, cfg.config_version)[0] == 0
    finally:
        ledger.close()


def test_backfill_sets_the_sleeve_halt_from_booked_sells(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _cfg(tmp_path)
    ts = "2026-12-13T23:33:00.000000Z"
    ledger = _ledger(cfg)
    _book_loss(ledger, cfg, _S1, Decimal("-336.50"), ts, _MINT_A, "p000001")
    ledger.close()
    code = halt_main(["--day", "2026-12-13", "--ledger", str(cfg.ledger_path)])
    captured = capsys.readouterr()
    assert code == 0
    assert f"s1 {_S1} day_pnl=-336.50 halted=1" in captured.out
    assert "s2 " not in captured.out
    assert "s3 " not in captured.out
    again = _ledger(cfg)
    try:
        halted, day_pnl = _book_row(again, _S1)
        assert halted == 1
        assert day_pnl == "-336.50"
    finally:
        again.close()
    assert halt_main(["--day", "not-a-day"]) == 1
