"""Lab math, the sellability gate, the no-price exit, and the concentration report."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.funnel.config import load_funnel_config
from pumpgrok.funnel.cycle import book_at_zero, open_position
from pumpgrok.funnel.lab import (
    classify_path,
    concentration,
    dead_money_flags,
    is_clone,
    normalize_name,
    path_events,
)
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Mark, TokenFacts
from pumpgrok.funnel.report import render_report
from pumpgrok.funnel.sellability import (
    SellQuote,
    TokenFlags,
    decide_sellability,
    parse_jupiter_quote,
)
from pumpgrok.funnel.session import run_once
from pumpgrok.funnel.signals import NullSignal
from pumpgrok.replay.clock import FixtureClock

_MINT = "A" * 40 + "pump"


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
        "quote_reserve_sol": Decimal("100"),
    }
    base.update(overrides)
    return TokenFacts(**base)  # type: ignore[arg-type]


def test_path_and_what_if_math() -> None:
    entry = Decimal("1")
    assert classify_path(entry, [(3600, Decimal("0.7"))]) == "loser"
    assert classify_path(entry, [(3600, Decimal("1.6")), (21600, Decimal("0.5"))]) == "winner"
    assert classify_path(entry, [(3600, Decimal("1.1"))]) == "open"
    marks = [
        (3600, Decimal("0.8")),
        (21600, Decimal("1.6")),
        (86400, Decimal("1")),
    ]
    dip, even = path_events(entry, marks)
    assert dip and even
    early, late = dead_money_flags(entry, Decimal("1.01"), Decimal("1.10"))
    assert early and late
    assert normalize_name("Quantum 2!") == "quantum"
    assert is_clone("quantumcat", [("quantum", Decimal("300"))])
    assert not is_clone("cat", [("quantum", Decimal("300"))])


def test_concentration_flags_a_result_that_needs_the_best_trade() -> None:
    stats = concentration([Decimal("30"), Decimal("-5"), Decimal("-5"), Decimal("-5")])
    assert stats["expectancy"] == Decimal("15") / 4
    assert stats["without_best"] == Decimal("-5")
    assert stats["without_top3_winners"] == Decimal("-5")
    assert stats["flag_best"] is True
    assert stats["median"] == Decimal("-5")
    quiet = concentration([Decimal("2"), Decimal("2"), Decimal("2"), Decimal("2")])
    assert quiet["flag_best"] is False
    assert quiet["flag_best_3"] is False
    assert quiet["without_top3_winners"] == Decimal("2")
    trimmed = concentration(
        [Decimal("10"), Decimal("9"), Decimal("8"), Decimal("1"), Decimal("-4")]
    )
    assert trimmed["without_top3_winners"] == Decimal("-1.5")


def _closed_book(path: Path, pnls: list[Decimal]) -> str:
    cfg = replace(
        load_funnel_config(),
        ledger_path=path,
        kill_switch_file=path.parent / "KILLSWITCH",
    )
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    try:
        for index, pnl in enumerate(pnls):
            pos, _buy = open_position(
                _facts(mint=f"{index:032d}"[:32]),
                cfg,
                position_id=f"p{index:06d}",
                ts="2026-12-16T00:00:00Z",
                epoch_ms=1_000 + index,
            )
            pos.status = "closed"
            pos.closed_ts = "2026-12-16T01:00:00Z"
            pos.tokens_remaining = Decimal(0)
            pos.realized_pnl_usd = pnl
            ledger.save_position(pos)
    finally:
        ledger.close()
    return render_report(cfg)


def test_go_live_bar_flags_a_book_that_needs_its_top_winners(tmp_path: Path) -> None:
    bad = _closed_book(tmp_path / "bad.sqlite", [Decimal("100")] * 3 + [Decimal("-10")] * 47)
    failed = next(row for row in bad.splitlines() if "expectancy_without_top3_winners:" in row)
    assert failed.endswith(" fail")
    assert "retire candidate: yes" in bad
    assert "live_trading: off" in bad
    good = _closed_book(tmp_path / "good.sqlite", [Decimal("1")] * 50)
    passed = next(row for row in good.splitlines() if "expectancy_without_top3_winners:" in row)
    assert passed.endswith(" pass")
    assert "retire candidate: no" in good


def test_sellability_rejects_impact_route_errors_and_token2022() -> None:
    flags = TokenFlags()
    ok, reason = decide_sellability(SellQuote("ok", Decimal("0.09"), Decimal("900")), flags)
    assert ok and reason == ""
    ok, reason = decide_sellability(SellQuote("ok", Decimal("0.327"), Decimal("3270")), flags)
    assert reason == "sell_impact"
    ok, reason = decide_sellability(SellQuote("no_route", None, None), flags)
    assert reason == "no_sell_route"
    ok, reason = decide_sellability(SellQuote("error", None, None), flags)
    assert reason == "blind_sell_quote"
    fee = TokenFlags(transfer_fee=True)
    ok, reason = decide_sellability(SellQuote("ok", Decimal("0"), Decimal("0")), fee)
    assert reason == "token2022_fee"
    parsed = parse_jupiter_quote(400, {"error": "not tradable"})
    assert parsed.status == "no_route"
    parsed = parse_jupiter_quote(
        200, {"routePlan": [{"percent": 100}], "outAmount": "10", "priceImpactPct": "0.01"}
    )
    assert parsed.status == "ok"
    assert parsed.impact == Decimal("0.01")


@pytest.mark.asyncio
async def test_no_price_books_zero_and_http_errors_do_not_count(tmp_path: Path) -> None:
    cfg = load_funnel_config()
    pos, buy = open_position(_facts(), cfg, position_id="p1", ts="t", epoch_ms=0)
    trade = book_at_zero(pos, ts="t2", epoch_ms=1)
    assert pos.status == "closed"
    assert trade.fill_price == 0
    assert trade.pnl_usd == -buy.size_usd

    path = tmp_path / "paper.sqlite"
    ledger = Ledger(path, config_version=cfg.config_version)
    pos, _buy = open_position(_facts(), cfg, position_id="p1", ts="t", epoch_ms=1_700_000_000_000)
    ledger.save_position(pos)
    feed = _MarkFeed(Mark(None, None, None, None, dex_status=500, pair_present=None))
    clock = FixtureClock(1_700_000_000)
    try:
        for _ in range(12):
            clock.advance_to(clock.now() + 15)
            await run_once(feed, ledger, cfg, clock, NullSignal())
        assert ledger.open_positions()
        feed.mark_value = Mark(None, None, None, None, dex_status=200, pair_present=False)
        for _ in range(11):
            clock.advance_to(clock.now() + 15)
            await run_once(feed, ledger, cfg, clock, NullSignal())
        assert ledger.open_positions()
        clock.advance_to(clock.now() + 15)
        await run_once(feed, ledger, cfg, clock, NullSignal())
        closed = ledger.closed_positions()
    finally:
        ledger.close()
    assert len(closed) == 1
    assert closed[0].last_reason == "no_price"
    assert closed[0].realized_pnl_usd < 0


@pytest.mark.asyncio
async def test_sell_quote_blocks_a_gate_pass_and_lab_rows_are_written(tmp_path: Path) -> None:
    cfg = replace(
        load_funnel_config(),
        ledger_path=tmp_path / "paper.sqlite",
        kill_switch_file=tmp_path / "KILL",
    )
    facts = _facts(decimals=6, token_flags="")
    feed = _QuoteFeed(facts, SellQuote("ok", Decimal("0.4"), Decimal("4000")))
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    clock = FixtureClock(1_700_000_000)
    try:
        stats = await run_once(feed, ledger, cfg, clock, NullSignal())
        assert stats.opened == 0
        rows = ledger.lab_rows()
        forwards = ledger.forward_rows()
        notes = ledger._conn().execute("SELECT note FROM notes").fetchall()
    finally:
        ledger.close()
    assert len(rows) == 1
    assert rows[0]["passed"] == 0
    assert "sell_impact" in str(rows[0]["reasons"])
    assert len(forwards) == 4
    assert any("quote_slip_entry" in str(row["note"]) for row in notes)
    text = render_report(cfg)
    assert "sell_impact" in text
    assert "too_thin" in text
    assert "forward_scheduled: 4" in text


class _MarkFeed:
    def __init__(self, mark: Mark) -> None:
        self.mark_value = mark

    async def start(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def status(self) -> str:
        return "scripted"

    async def poll_mints(self) -> list[str]:
        return []

    async def load(self, mint: str):  # type: ignore[no-untyped-def]
        del mint
        return None

    async def mark(self, mint: str, *, want_creator: bool) -> Mark:
        del mint, want_creator
        return self.mark_value


class _QuoteFeed:
    def __init__(self, facts: object, quote: SellQuote) -> None:
        self._facts = facts
        self._quote = quote

    async def start(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def status(self) -> str:
        return "scripted"

    async def poll_mints(self) -> list[str]:
        return [_MINT]

    async def load(self, mint: str):  # type: ignore[no-untyped-def]
        del mint
        return self._facts

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None:
        del mint, want_creator
        return None

    async def sell_quote(self, facts: object) -> SellQuote:
        del facts
        return self._quote
