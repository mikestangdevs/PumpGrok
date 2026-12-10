"""Fast-rug and liquidity_drop protection. Entry gates stay where they are."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.funnel.config import (
    FunnelConfig,
    FunnelConfigError,
    load_funnel_config,
    packaged_config_path,
)
from pumpgrok.funnel.cycle import apply_exit, consider_mark, open_position
from pumpgrok.funnel.exits import plan_exit
from pumpgrok.funnel.fills import INTACT_POOL_FRACTION
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import mark_from
from pumpgrok.funnel.models import Mark, Position, TokenFacts
from pumpgrok.funnel.session import _fast_rug_watch, _sleep_seconds, run_session
from pumpgrok.funnel.signals import NullSignal
from pumpgrok.replay.clock import FixtureClock

_MINT = "A" * 40 + "pump"
_WSOL = "So11111111111111111111111111111111111111112"


def _cfg(tmp_path: Path):
    loaded = load_funnel_config()
    return replace(
        loaded,
        ledger_path=tmp_path / "funnel.sqlite",
        kill_switch_file=tmp_path / "KILLSWITCH",
    )


def _facts(**overrides: object) -> TokenFacts:
    base: dict[str, object] = {
        "mint": _MINT,
        "symbol": "RUG",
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
        "quote_reserve_sol": Decimal("100"),
    }
    base.update(overrides)
    return TokenFacts(**base)  # type: ignore[arg-type]


def _position(tmp_path: Path, *, epoch_ms: int = 0) -> tuple[Position, FunnelConfig]:
    cfg = _cfg(tmp_path)
    pos, _trade = open_position(_facts(), cfg, position_id="p000001", ts="t", epoch_ms=epoch_ms)
    return pos, cfg


def _mark(pos: Position, price_frac: str, liq_frac: str, *, quote: str | None = None) -> Mark:
    reserve = None if quote is None else Decimal(quote)
    return Mark(
        pos.entry_price * Decimal(price_frac),
        pos.entry_liquidity_usd * Decimal(liq_frac),
        Decimal("2"),
        False,
        quote_reserve_sol=reserve,
    )


def test_reserved_entry_thresholds_are_unchanged() -> None:
    cfg = load_funnel_config()
    assert cfg.max_top10_holder_pct == Decimal("30")
    assert cfg.reject_danger_risks is True
    assert cfg.min_entry_liquidity_usd == Decimal("8000")
    assert cfg.min_quote_reserve_sol == Decimal("70")
    assert cfg.min_volume_m5_usd == Decimal("3000")
    assert cfg.min_m5_vs_hour_multiple == Decimal("3")
    assert cfg.hard_stop_pct == Decimal("-0.25")
    assert cfg.liquidity_drop_pct == Decimal("0.30")


def test_fast_poll_must_be_shorter_than_the_full_poll(tmp_path: Path) -> None:
    text = (
        packaged_config_path()
        .read_text(encoding="utf-8")
        .replace(
            "fast_rug_poll_seconds = 5",
            "fast_rug_poll_seconds = 15",
        )
    )
    path = tmp_path / "slow.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(FunnelConfigError, match="fast_rug_poll_seconds"):
        load_funnel_config(path)


def test_looser_early_liquidity_trigger_is_rejected(tmp_path: Path) -> None:
    text = (
        packaged_config_path()
        .read_text(encoding="utf-8")
        .replace(
            'fast_rug_liquidity_drop_pct = "0.12"',
            'fast_rug_liquidity_drop_pct = "0.50"',
        )
    )
    path = tmp_path / "loose-liq.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(FunnelConfigError, match="fast_rug_liquidity_drop_pct"):
        load_funnel_config(path)


def test_looser_early_stop_is_rejected(tmp_path: Path) -> None:
    text = (
        packaged_config_path()
        .read_text(encoding="utf-8")
        .replace(
            'fast_rug_hard_stop_pct = "-0.12"',
            'fast_rug_hard_stop_pct = "-0.50"',
        )
    )
    path = tmp_path / "loose.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(FunnelConfigError, match="fast_rug_hard_stop_pct"):
        load_funnel_config(path)


def test_early_window_stops_tighter_than_the_later_rules(tmp_path: Path) -> None:
    held, cfg = _position(tmp_path)
    assert consider_mark(held, _mark(held, "0.93", "1"), cfg, 5_000, kill=False) is None
    soft, _cfg_same = _position(tmp_path)
    dipped = consider_mark(soft, _mark(soft, "0.89", "1"), cfg, 5_000, kill=False)
    assert dipped is not None and dipped.reason == "hard_stop"
    later, _ignored = _position(tmp_path)
    assert consider_mark(later, _mark(later, "0.87", "1"), cfg, 200_000, kill=False) is None
    deep, _again = _position(tmp_path)
    stopped = consider_mark(deep, _mark(deep, "0.74", "1"), cfg, 200_000, kill=False)
    assert stopped is not None and stopped.reason == "hard_stop"


def test_early_liquidity_exit_and_later_thirty_percent_rule(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    mild = consider_mark(pos, _mark(pos, "1", "0.90"), cfg, 5_000, kill=False)
    assert mild is None
    early = consider_mark(pos, _mark(pos, "1", "0.87"), cfg, 5_000, kill=False)
    assert early is not None and early.reason == "liquidity_drop"
    aged = _position(tmp_path)[0]
    quiet = consider_mark(aged, _mark(aged, "1", "0.85"), cfg, 200_000, kill=False)
    assert quiet is None
    late = consider_mark(aged, _mark(aged, "1", "0.69"), cfg, 200_000, kill=False)
    assert late is not None and late.reason == "liquidity_drop"


def test_liquidity_velocity_catches_a_fast_drain_after_the_window(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    pos.sample_ms = 200_000
    pos.last_liquidity_usd = pos.entry_liquidity_usd
    order = consider_mark(pos, _mark(pos, "1", "0.75"), cfg, 205_000, kill=False)
    assert order is not None and order.reason == "liquidity_drop"


def test_quote_reserve_drain_exits_without_changing_the_entry_floor(tmp_path: Path) -> None:
    cfg = load_funnel_config()
    assert cfg.min_quote_reserve_sol == Decimal("70")
    pos, cfg = _position(tmp_path)
    assert pos.entry_quote_reserve_sol == Decimal("100")
    safe = consider_mark(pos, _mark(pos, "1", "1", quote="85"), cfg, 5_000, kill=False)
    assert safe is None
    drained = consider_mark(pos, _mark(pos, "1", "1", quote="79"), cfg, 5_000, kill=False)
    assert drained is not None and drained.reason == "liquidity_drop"


def test_stepped_drain_exits_while_the_loss_is_still_small(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    first = consider_mark(pos, _mark(pos, "0.97", "0.96"), cfg, 5_000, kill=False)
    assert first is None
    second = consider_mark(pos, _mark(pos, "0.92", "0.87"), cfg, 10_000, kill=False)
    assert second is not None and second.reason == "liquidity_drop"
    trade = apply_exit(pos, second, cfg, ts="t", epoch_ms=10_000)
    assert trade.pnl_usd is not None
    assert trade.pnl_usd > Decimal("-8")
    assert trade.pnl_usd < Decimal(0)


def test_watched_gap_with_the_pool_intact_fills_at_the_stop(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    order = consider_mark(pos, _mark(pos, "0.60", "0.85"), cfg, 5_000, kill=False)
    assert order is not None and order.reason == "liquidity_drop"
    stop = pos.entry_price * (Decimal(1) + cfg.fast_rug_hard_stop_pct)
    assert order.mid_price == stop
    assert (
        pos.entry_liquidity_usd * Decimal("0.85") / pos.entry_liquidity_usd >= INTACT_POOL_FRACTION
    )
    trade = apply_exit(pos, order, cfg, ts="t", epoch_ms=5_000)
    assert trade.pnl_usd is not None and trade.pnl_usd > Decimal("-8")


def test_empty_pool_exits_at_the_slippage_cap(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    order = consider_mark(
        pos,
        Mark(pos.entry_price, Decimal(0), Decimal("2"), False),
        cfg,
        5_000,
        kill=False,
    )
    assert order is not None and order.reason == "liquidity_drop"
    assert order.slippage_bps == cfg.max_scaled_slippage_bps
    assert order.mid_price == pos.entry_price


def test_missing_price_liquidity_drop_stays_on_the_last_mark(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    order = plan_exit(
        pos,
        Mark(None, pos.entry_liquidity_usd * Decimal("0.5"), Decimal("2"), False),
        cfg,
        5_000,
        kill=False,
    )
    assert order is not None and order.reason == "liquidity_drop_stale_mark"
    assert order.mid_price == pos.last_price
    assert order.slippage_bps is None


def test_a_gap_without_a_pool_reading_is_not_clamped(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    order = plan_exit(
        pos,
        Mark(pos.entry_price * Decimal("0.50"), None, Decimal("2"), False),
        cfg,
        5_000,
        kill=False,
    )
    assert order is not None and order.reason == "hard_stop"
    assert order.mid_price == pos.entry_price * Decimal("0.50")


def test_one_tick_drain_books_the_collapsed_print(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    order = consider_mark(pos, _mark(pos, "0.03", "0.04"), cfg, 5_000, kill=False)
    assert order is not None and order.reason == "liquidity_drop"
    assert order.mid_price == pos.entry_price * Decimal("0.03")
    assert order.slippage_bps == cfg.max_scaled_slippage_bps
    trade = apply_exit(pos, order, cfg, ts="t", epoch_ms=5_000)
    assert trade.pnl_usd is not None and trade.pnl_usd < Decimal("-20")


def test_a_flyer_keeps_the_trail_instead_of_the_early_stop(tmp_path: Path) -> None:
    pos, cfg = _position(tmp_path)
    pos.tokens_remaining = pos.tokens_original * Decimal("0.2")
    pos.peak_price = pos.entry_price * Decimal("1.4")
    pos.last_price = pos.peak_price
    mid = pos.peak_price * Decimal("0.69")
    order = consider_mark(
        pos,
        Mark(mid, pos.entry_liquidity_usd, Decimal("2"), False),
        cfg,
        5_000,
        kill=False,
    )
    assert order is not None and order.reason == "trailing_stop"


def test_sample_survives_a_reopen(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    pos, _trade = open_position(_facts(), cfg, position_id="p000001", ts="t", epoch_ms=5_000)
    pos.last_liquidity_usd = Decimal("18000")
    pos.last_quote_reserve_sol = Decimal("90")
    pos.sample_ms = 12_345
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        ledger.save_position(pos)
    finally:
        ledger.close()
    again = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        loaded = again.open_positions()[0]
    finally:
        again.close()
    assert loaded.entry_quote_reserve_sol == Decimal("100")
    assert loaded.last_liquidity_usd == Decimal("18000")
    assert loaded.last_quote_reserve_sol == Decimal("90")
    assert loaded.sample_ms == 12_345


def test_mark_from_reads_wsol_quote_reserve() -> None:
    body = [
        {
            "chainId": "solana",
            "baseToken": {"address": _MINT},
            "quoteToken": {"address": _WSOL, "symbol": "SOL"},
            "priceUsd": "0.001",
            "liquidity": {"usd": "20000", "quote": "100.5"},
        }
    ]
    mark = mark_from(body, None, _MINT)
    assert mark.quote_reserve_sol == Decimal("100.5")
    other = [
        {
            "chainId": "solana",
            "baseToken": {"address": _MINT},
            "quoteToken": {"address": "USDC1111111111111111111111111111111111111"},
            "priceUsd": "0.001",
            "liquidity": {"usd": "20000", "quote": "100.5"},
        }
    ]
    assert mark_from(other, None, _MINT).quote_reserve_sol is None


class _AutoClock:
    def __init__(self, start: float) -> None:
        self._inner = FixtureClock(start)
        self.slept: list[float] = []

    def now(self) -> float:
        return self._inner.now()

    def monotonic(self) -> float:
        return self._inner.monotonic()

    def utc_iso(self) -> str:
        return self._inner.utc_iso()

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self._inner.advance_to(self._inner.now() + seconds)

    def timeout(self, seconds: float):
        return self._inner.timeout(seconds)


class _Marks:
    def __init__(self, marks: list[Mark]) -> None:
        self._marks = marks
        self.calls = 0

    async def start(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def status(self) -> str:
        return "scripted"

    async def poll_mints(self) -> list[str]:
        return []

    async def load(self, mint: str) -> TokenFacts | None:
        del mint
        return None

    async def mark(self, mint: str, *, want_creator: bool) -> Mark:
        del mint, want_creator
        mark = self._marks[min(self.calls, len(self._marks) - 1)]
        self.calls += 1
        return mark


def test_sleep_is_zero_when_the_full_poll_is_already_due(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    clock = _AutoClock(1_700_000_000)
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        assert _sleep_seconds(ledger, cfg, clock, clock.monotonic() - 1) == 0.0
    finally:
        ledger.close()


@pytest.mark.asyncio
async def test_fast_watch_kill_flattens_an_older_position(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    clock = _AutoClock(1_700_000_000)
    opened = int(clock.now() * 1000) - 200_000
    pos, trade = open_position(_facts(), cfg, position_id="p000001", ts="t", epoch_ms=opened)
    feed = _Marks([Mark(pos.entry_price, pos.entry_liquidity_usd, Decimal("2"), False)])
    cfg.kill_switch_file.write_text("stop\n", encoding="utf-8")
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        ledger.save_position(pos)
        ledger.add_trade(trade)
        await _fast_rug_watch(feed, ledger, cfg, clock=clock)
        closed = ledger.closed_positions()
    finally:
        ledger.close()
    assert len(closed) == 1
    assert closed[0].last_reason == "kill_switch"


@pytest.mark.asyncio
async def test_fast_watch_with_nothing_open_does_not_mark(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    clock = _AutoClock(1_700_000_000)
    feed = _Marks([Mark(Decimal("1"), Decimal("20000"), Decimal("2"), False)])
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        await _fast_rug_watch(feed, ledger, cfg, clock=clock)
    finally:
        ledger.close()
    assert feed.calls == 0


@pytest.mark.asyncio
async def test_young_position_is_remarked_every_five_seconds(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    clock = _AutoClock(1_700_000_000)
    pos, trade = open_position(
        _facts(),
        cfg,
        position_id="p000001",
        ts=clock.utc_iso(),
        epoch_ms=int(clock.now() * 1000),
    )
    healthy = Mark(pos.entry_price, pos.entry_liquidity_usd, Decimal("2"), False)
    feed = _Marks([healthy])
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        ledger.save_position(pos)
        ledger.add_trade(trade)
        await run_session(feed, ledger, cfg, clock=clock, signal=NullSignal(), minutes=1)
        still_open = ledger.open_positions()
    finally:
        ledger.close()
    assert still_open
    assert feed.calls >= 10
    assert clock.slept
    assert max(clock.slept) <= 5


@pytest.mark.asyncio
async def test_fast_cadence_exits_a_drain_before_the_pool_is_gone(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    clock = _AutoClock(1_700_000_000)
    pos, trade = open_position(
        _facts(),
        cfg,
        position_id="p000001",
        ts=clock.utc_iso(),
        epoch_ms=int(clock.now() * 1000),
    )
    feed = _Marks(
        [
            _mark(pos, "1", "1"),
            _mark(pos, "0.98", "0.96"),
            _mark(pos, "0.92", "0.87"),
        ]
    )
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        ledger.save_position(pos)
        ledger.add_trade(trade)
        await run_session(feed, ledger, cfg, clock=clock, signal=NullSignal(), minutes=1)
        closed = ledger.closed_positions()
    finally:
        ledger.close()
    assert len(closed) == 1
    assert closed[0].last_reason == "liquidity_drop"
    assert closed[0].realized_pnl_usd > Decimal("-8")
    assert feed.calls <= 4


@pytest.mark.asyncio
async def test_an_older_position_keeps_the_slow_poll(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    clock = _AutoClock(1_700_000_000)
    opened = int(clock.now() * 1000) - 200_000
    pos, trade = open_position(_facts(), cfg, position_id="p000001", ts="t", epoch_ms=opened)
    feed = _Marks([Mark(pos.entry_price, pos.entry_liquidity_usd, Decimal("2"), False)])
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        ledger.save_position(pos)
        ledger.add_trade(trade)
        await run_session(feed, ledger, cfg, clock=clock, signal=NullSignal(), minutes=1)
    finally:
        ledger.close()
    assert feed.calls == 4
    assert clock.slept == [15.0, 15.0, 15.0, 15.0]
