"""One poll and the unattended loop. The clock is injected."""

from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal
from typing import Protocol

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.cycle import (
    add_tranche,
    apply_exit,
    consider_mark,
    judge,
    open_position,
    unrealized_pnl,
)
from pumpgrok.funnel.gates import evaluate_gates
from pumpgrok.funnel.judge import current_judge, realized_flags
from pumpgrok.funnel.kill import kill_switch_engaged
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Judgement, Mark, PollStats, Position, TokenFacts
from pumpgrok.funnel.signal_log import record_signal_calls, update_signal_outcomes
from pumpgrok.funnel.signals import SignalSource
from pumpgrok.funnel.smart_wallets import SmartWalletBook, current_wallet_book
from pumpgrok.replay.clock import Clock

__all__ = ["FunnelFeed", "run_once", "run_session"]

log = logging.getLogger("pumpgrok.funnel")


class FunnelFeed(Protocol):
    """What the loop needs from a live or scripted feed."""

    async def start(self) -> None: ...

    async def aclose(self) -> None: ...

    def status(self) -> str: ...

    async def poll_mints(self) -> list[str]: ...

    async def load(self, mint: str) -> TokenFacts | None: ...

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None: ...


async def run_session(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    *,
    clock: Clock,
    signal: SignalSource,
    minutes: int,
) -> None:
    """Poll until ``minutes`` elapse. Zero minutes runs until the task is cancelled."""
    start = clock.monotonic()
    deadline = None if minutes <= 0 else start + (minutes * 60)
    await feed.start()
    seen_status = ""
    try:
        while deadline is None or clock.monotonic() < deadline:
            stats = await run_once(feed, ledger, cfg, clock, signal)
            _log_poll(stats)
            seen_status = _note_status(feed, ledger, clock=clock, previous=seen_status)
            if deadline is not None and clock.monotonic() >= deadline:
                break
            await clock.sleep(cfg.poll_seconds)
    finally:
        await feed.aclose()


async def run_once(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    clock: Clock,
    signal: SignalSource,
) -> PollStats:
    """Exits first, then entries. A kill switch flattens and blocks new buys."""
    now_ms = int(clock.now() * 1000)
    ts = clock.utc_iso()
    record_signal_calls(signal, ledger, ts=ts, now_ms=now_ms)
    kill = kill_switch_engaged(cfg.kill_switch_file)
    positions = ledger.open_positions()
    closed = await _exit_open(feed, ledger, cfg, clock=clock, positions=positions, kill=kill)
    positions = ledger.open_positions()
    halted = _halted(ledger, positions, cfg, ts[:10])
    discovered = await feed.poll_mints()
    judgements, evaluated = await _evaluate(
        feed, ledger, cfg, signal, discovered, positions=positions, ts=ts, now_ms=now_ms
    )
    opened = _allocate(
        judgements, positions, ledger, cfg, ts=ts, now_ms=now_ms, kill=kill, halted=halted
    )
    _store_judgements(ledger, judgements, ts, now_ms)
    await _advance_stages(feed, ledger, cfg, ts=ts, now_ms=now_ms)
    await update_signal_outcomes(
        feed, ledger, cfg, judgements, ledger.open_positions(), ts=ts, now_ms=now_ms
    )
    return PollStats(
        discovered=len(discovered),
        evaluated=evaluated,
        opened=opened,
        closed=closed,
        open_positions=len(ledger.open_positions()),
        halted=halted,
        kill=kill,
    )


async def _exit_open(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    *,
    clock: Clock,
    positions: list[Position],
    kill: bool,
) -> int:
    closed = 0
    now_ms = int(clock.now() * 1000)
    ts = clock.utc_iso()
    for pos in positions:
        want_creator = (not kill) and _creator_due(pos, cfg, now_ms)
        mark = await feed.mark(pos.mint, want_creator=want_creator)
        if mark is None:
            mark = Mark(None, None, None, None)
            if not kill:
                ledger.add_note(ts, f"mark_missing {pos.mint}")
                continue
        order = consider_mark(pos, mark, cfg, now_ms, kill=kill)
        if order is None:
            ledger.save_position(pos)
            continue
        trade = apply_exit(pos, order, cfg, ts=ts, epoch_ms=now_ms)
        ledger.add_trade(trade)
        ledger.save_position(pos)
        if pos.status == "closed" and trade.pnl_usd is not None:
            ledger.realize_judge(pos.mint, realized_flags(trade.pnl_usd, trade.reason))
            closed += 1
    return closed


async def _evaluate(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    signal: SignalSource,
    mints: list[str],
    *,
    positions: list[Position],
    ts: str,
    now_ms: int,
) -> tuple[list[Judgement], int]:
    open_mints = {pos.mint for pos in positions}
    judgements: list[Judgement] = []
    evaluated = 0
    for mint in mints:
        if mint in open_mints or not _due(ledger, cfg, mint, now_ms):
            continue
        facts = await feed.load(mint)
        evaluated += 1
        _ack_migration(feed, mint)
        if facts is None:
            _record_fetch_failure(ledger, mint, ts, now_ms)
            continue
        facts = _with_migration_age(feed, facts, now_ms)
        judgements.append(_one_judgement(facts, cfg, signal, ledger, ts=ts, now_ms=now_ms))
    return judgements, evaluated


def _with_migration_age(feed: FunnelFeed, facts: TokenFacts, now_ms: int) -> TokenFacts:
    if facts.pair_created_ms is not None or facts.age_seconds is not None:
        return facts
    migrated = _migration_ms(feed, facts.mint)
    if migrated is None:
        return facts
    return replace(facts, age_seconds=max(0, (now_ms - migrated) // 1000))


def _ack_migration(feed: FunnelFeed, mint: str) -> None:
    ack = getattr(feed, "ack_migration", None)
    if callable(ack):
        ack(mint)


def _migration_ms(feed: FunnelFeed, mint: str) -> int | None:
    look = getattr(feed, "migration_ms", None)
    if not callable(look):
        return None
    found = look(mint)
    return found if isinstance(found, int) else None


def _one_judgement(
    facts: TokenFacts,
    cfg: FunnelConfig,
    signal: SignalSource,
    ledger: Ledger,
    *,
    ts: str,
    now_ms: int,
) -> Judgement:
    book = current_wallet_book()
    stamped = replace(
        facts,
        smart_wallets_inside=book.inside(facts.mint),
        smart_wallets_selling=book.selling(facts.mint),
        age_seconds=_age_seconds(facts, now_ms),
    )
    if stamped.creator:
        ledger.note_creator(
            creator=stamped.creator,
            mint=stamped.mint,
            ts=ts,
            epoch_ms=now_ms,
            rugged=bool(stamped.rugged),
        )
    item = judge(stamped, cfg, signal)
    if item.passed and item.weight is not None:
        item.weight += book.weight(facts.mint)
        _log_judge(cfg, facts.mint, ledger, ts, now_ms)
    return item


def _age_seconds(facts: TokenFacts, now_ms: int) -> int | None:
    if facts.pair_created_ms is None:
        return facts.age_seconds
    return max(0, (now_ms - facts.pair_created_ms) // 1000)


def _log_judge(cfg: FunnelConfig, mint: str, ledger: Ledger, ts: str, now_ms: int) -> None:
    if not cfg.judge_enabled:
        return
    view = current_judge().assess(mint)
    if view is None:
        return
    ledger.add_judge(
        mint=mint,
        ts=ts,
        epoch_ms=now_ms,
        organic=view.organic,
        late=view.late,
        exit_risk=view.exit_risk,
        take=view.take,
    )


async def _advance_stages(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    *,
    ts: str,
    now_ms: int,
) -> None:
    if len(cfg.entry_stages) < 2:
        return
    book = current_wallet_book()
    for pos in ledger.open_positions():
        if pos.stages_done >= len(cfg.entry_stages):
            continue
        if now_ms <= pos.opened_ms + pos.stages_done * cfg.stage_gap_seconds * 1000:
            continue
        facts = await feed.load(pos.mint)
        if facts is None or not _stage_ok(facts, cfg, book, now_ms):
            pos.stages_done = len(cfg.entry_stages)
            ledger.save_position(pos)
            continue
        trade = add_tranche(pos, facts, cfg, ts=ts, epoch_ms=now_ms)
        ledger.add_trade(trade)
        ledger.save_position(pos)


def _stage_ok(facts: TokenFacts, cfg: FunnelConfig, book: SmartWalletBook, now_ms: int) -> bool:
    stamped = replace(
        facts,
        smart_wallets_inside=book.inside(facts.mint),
        smart_wallets_selling=book.selling(facts.mint),
        age_seconds=_age_seconds(facts, now_ms),
    )
    return evaluate_gates(stamped, cfg).passed


def _allocate(
    judgements: list[Judgement],
    positions: list[Position],
    ledger: Ledger,
    cfg: FunnelConfig,
    *,
    ts: str,
    now_ms: int,
    kill: bool,
    halted: bool,
) -> int:
    block = "kill_switch" if kill else "daily_loss_halt" if halted else ""
    if block:
        for item in judgements:
            if item.passed:
                item.skip = block
        return 0
    return _open_ranked(judgements, positions, ledger, cfg, ts=ts, now_ms=now_ms)


def _open_ranked(
    judgements: list[Judgement],
    positions: list[Position],
    ledger: Ledger,
    cfg: FunnelConfig,
    *,
    ts: str,
    now_ms: int,
) -> int:
    open_mints = {pos.mint for pos in positions}
    current = [pos for pos in positions if pos.config_version == cfg.config_version]
    deployed = sum((pos.cost_usd_remaining for pos in current), start=Decimal(0))
    slots = cfg.max_open_positions - len(current)
    ranked = sorted(
        (item for item in judgements if item.passed),
        key=lambda item: (-(item.weight or Decimal(0)), item.facts.mint),
    )
    opened = 0
    for item in ranked:
        skip = _skip(item, open_mints, slots, deployed, cfg)
        if skip:
            item.skip = skip
            continue
        pos, trade = open_position(
            item.facts,
            cfg,
            position_id=ledger.next_position_id(),
            ts=ts,
            epoch_ms=now_ms,
        )
        ledger.save_position(pos)
        ledger.add_trade(trade)
        positions.append(pos)
        open_mints.add(pos.mint)
        deployed += cfg.ticket_usd
        slots -= 1
        opened += 1
        item.opened = True
    return opened


def _skip(
    item: Judgement,
    open_mints: set[str],
    slots: int,
    deployed: Decimal,
    cfg: FunnelConfig,
) -> str:
    if item.facts.mint in open_mints:
        return "already_open"
    if slots <= 0:
        return "max_positions"
    if deployed + cfg.ticket_usd > cfg.paper_equity_usd:
        return "equity_cap"
    return ""


def _record_fetch_failure(ledger: Ledger, mint: str, ts: str, now_ms: int) -> None:
    blank = TokenFacts(
        mint=mint,
        symbol="?",
        mint_revoked=None,
        freeze_revoked=None,
        lp_locked_pct=None,
        lp_kind="missing",
        top10_holder_pct=None,
        insider_network_pct=None,
        volume_m5_usd=None,
        volume_h1_usd=None,
        liquidity_usd=None,
        price_usd=None,
        creator=None,
        creator_holder_pct=None,
        rugged=None,
        danger_risks=(),
    )
    ledger.add_evaluation(
        ts=ts,
        epoch_ms=now_ms,
        facts=blank,
        passed=False,
        reasons=("fetch_failed",),
        weight=None,
    )


def _store_judgements(ledger: Ledger, judgements: list[Judgement], ts: str, now_ms: int) -> None:
    for item in judgements:
        reasons = item.reasons if not item.skip else (*item.reasons, item.skip)
        ledger.add_evaluation(
            ts=ts,
            epoch_ms=now_ms,
            facts=item.facts,
            passed=item.passed,
            reasons=reasons,
            weight=item.weight,
        )


def _halted(ledger: Ledger, positions: list[Position], cfg: FunnelConfig, day: str) -> bool:
    total = ledger.realized_on(day) + sum(
        (unrealized_pnl(pos, cfg) for pos in positions), start=Decimal(0)
    )
    if total <= -cfg.daily_loss_halt_usd:
        return True
    return total <= -(cfg.paper_equity_usd * cfg.daily_loss_halt_pct)


def _due(ledger: Ledger, cfg: FunnelConfig, mint: str, now_ms: int) -> bool:
    last = ledger.last_eval_ms(mint)
    if last is None:
        return True
    return now_ms - last >= cfg.reevaluate_seconds * 1000


def _creator_due(pos: Position, cfg: FunnelConfig, now_ms: int) -> bool:
    return now_ms - pos.creator_checked_ms >= cfg.rug_recheck_seconds * 1000


def _note_status(feed: FunnelFeed, ledger: Ledger, *, clock: Clock, previous: str) -> str:
    status = feed.status()
    if status and status != previous:
        ledger.add_note(clock.utc_iso(), status)
    return status or previous


def _log_poll(stats: PollStats) -> None:
    log.info(
        "poll discovered=%s evaluated=%s opened=%s closed=%s open=%s halted=%s kill=%s",
        stats.discovered,
        stats.evaluated,
        stats.opened,
        stats.closed,
        stats.open_positions,
        stats.halted,
        stats.kill,
    )
