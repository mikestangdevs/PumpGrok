"""One poll and the unattended loop. The clock is injected."""

from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal
from typing import Protocol

from pumpgrok.funnel.config import FunnelConfig, counts_version
from pumpgrok.funnel.cycle import (
    add_tranche,
    apply_exit,
    book_at_zero,
    consider_mark,
    judge,
    open_position,
    unrealized_pnl,
)
from pumpgrok.funnel.gates import evaluate_gates
from pumpgrok.funnel.judge import current_judge, realized_flags
from pumpgrok.funnel.kill import kill_switch_engaged
from pumpgrok.funnel.lab import is_clone, normalize_name
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.measure import exit_atoms, quote_kwargs, remember_mark, remember_shadow
from pumpgrok.funnel.models import Judgement, Mark, PollStats, Position, TokenFacts, Trade
from pumpgrok.funnel.sellability import SellQuote, TokenFlags, decide_sellability
from pumpgrok.funnel.signal_log import record_signal_calls, update_signal_outcomes
from pumpgrok.funnel.signals import SignalSource
from pumpgrok.funnel.sleeve_runner import advance_sleeves
from pumpgrok.funnel.sleeves import is_baseline_position, loss_limit_hit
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
    next_full = start
    try:
        while deadline is None or clock.monotonic() < deadline:
            if clock.monotonic() >= next_full:
                stats = await run_once(feed, ledger, cfg, clock, signal)
                _log_poll(stats)
                seen_status = _note_status(feed, ledger, clock=clock, previous=seen_status)
                next_full = clock.monotonic() + cfg.poll_seconds
            else:
                await _fast_rug_watch(feed, ledger, cfg, clock=clock)
            if deadline is not None and clock.monotonic() >= deadline:
                break
            delay = _sleep_seconds(ledger, cfg, clock, next_full)
            if delay <= 0:
                continue
            await clock.sleep(delay)
    finally:
        await feed.aclose()


async def run_once(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    clock: Clock,
    signal: SignalSource,
    *,
    record_measures: bool = True,
) -> PollStats:
    """Exits first, then entries. A kill switch flattens and blocks new buys."""
    now_ms = int(clock.now() * 1000)
    ts = clock.utc_iso()
    record_signal_calls(signal, ledger, ts=ts, now_ms=now_ms)
    kill = kill_switch_engaged(cfg.kill_switch_file)
    positions = ledger.open_positions()
    closed = await _exit_open(
        feed,
        ledger,
        cfg,
        clock=clock,
        positions=positions,
        kill=kill,
        record_measures=record_measures,
    )
    positions = ledger.open_positions()
    halted = _halted(ledger, positions, cfg, ts[:10])
    discovered = await feed.poll_mints()
    btc_1h, sol_1h = await _regime(feed)
    judgements, evaluated = await _evaluate(
        feed,
        ledger,
        cfg,
        signal,
        discovered,
        positions=positions,
        ts=ts,
        now_ms=now_ms,
        btc_1h=btc_1h,
        sol_1h=sol_1h,
    )
    opened = _allocate(
        judgements, positions, ledger, cfg, ts=ts, now_ms=now_ms, kill=kill, halted=halted
    )
    _store_judgements(ledger, judgements, ts, now_ms)
    await _advance_stages(feed, ledger, cfg, ts=ts, now_ms=now_ms)
    await _fill_forward(feed, ledger, cfg, ts=ts, now_ms=now_ms)
    await update_signal_outcomes(
        feed, ledger, cfg, judgements, ledger.open_positions(), ts=ts, now_ms=now_ms
    )
    await advance_sleeves(
        feed,
        ledger,
        cfg,
        judgements,
        positions,
        ts=ts,
        now_ms=now_ms,
        kill=kill,
        signal=signal,
        pool_halted=halted,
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


def _sleep_seconds(ledger: Ledger, cfg: FunnelConfig, clock: Clock, next_full: float) -> float:
    """Young positions sleep on the fast cadence. Never sleep past the next full poll."""
    now_ms = int(clock.now() * 1000)
    delay = float(cfg.poll_seconds)
    if _has_young_position(ledger, cfg, now_ms):
        delay = float(cfg.fast_rug_poll_seconds)
    remaining = next_full - clock.monotonic()
    if remaining <= 0:
        return 0.0
    return min(delay, remaining)


def _has_young_position(ledger: Ledger, cfg: FunnelConfig, now_ms: int) -> bool:
    window_ms = cfg.fast_rug_window_seconds * 1000
    return any(now_ms - pos.opened_ms < window_ms for pos in ledger.open_positions())


async def _fast_rug_watch(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    *,
    clock: Clock,
) -> None:
    """Re-mark young positions between full polls. A kill switch flattens every open position."""
    kill = kill_switch_engaged(cfg.kill_switch_file)
    now_ms = int(clock.now() * 1000)
    positions = ledger.open_positions()
    if not kill:
        window_ms = cfg.fast_rug_window_seconds * 1000
        positions = [pos for pos in positions if now_ms - pos.opened_ms < window_ms]
    if not positions:
        return
    closed = await _exit_open(
        feed,
        ledger,
        cfg,
        clock=clock,
        positions=positions,
        kill=kill,
        record_measures=True,
    )
    log.info("fast rug watch closed=%s open=%s", closed, len(ledger.open_positions()))


async def _exit_open(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    *,
    clock: Clock,
    positions: list[Position],
    kill: bool,
    record_measures: bool,
) -> int:
    closed = 0
    now_ms = int(clock.now() * 1000)
    ts = clock.utc_iso()
    for pos in positions:
        closed += await _exit_one(
            feed,
            ledger,
            cfg,
            pos,
            ts=ts,
            now_ms=now_ms,
            kill=kill,
            record_measures=record_measures,
        )
    return closed


async def _exit_one(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    pos: Position,
    *,
    ts: str,
    now_ms: int,
    kill: bool,
    record_measures: bool,
) -> int:
    want_creator = (not kill) and _creator_due(pos, cfg, now_ms)
    observed = await feed.mark(pos.mint, want_creator=want_creator)
    _keep_mark(record_measures, ledger, pos, observed, ts=ts, now_ms=now_ms)
    mark = observed
    if mark is None:
        mark = Mark(None, None, None, None)
        if not kill:
            ledger.add_note(ts, f"mark_missing {pos.mint}")
            return 0
    if mark.dex_status == 200 and mark.pair_present is False:
        pos.empty_pair_streak += 1
    elif mark.pair_present is True:
        pos.empty_pair_streak = 0
    _shadow_holders(ledger, pos.mint, mark, cfg, now_ms=now_ms, ts=ts)
    if pos.empty_pair_streak >= cfg.no_price_polls and not kill:
        trade = book_at_zero(pos, ts=ts, epoch_ms=now_ms)
        _keep_shadow(record_measures, ledger, trade, None, mark, cfg=cfg, decimals=None)
        ledger.add_trade(trade)
        ledger.save_position(pos)
        return 1
    order = consider_mark(pos, mark, cfg, now_ms, kill=kill)
    if order is None:
        ledger.save_position(pos)
        return 0
    trade = apply_exit(pos, order, cfg, ts=ts, epoch_ms=now_ms)
    quote, decimals = await _log_exit_quote(feed, ledger, pos, ts, trade.token_amount)
    _keep_shadow(record_measures, ledger, trade, quote, mark, cfg=cfg, decimals=decimals)
    ledger.add_trade(trade)
    ledger.save_position(pos)
    if pos.status == "closed" and trade.pnl_usd is not None:
        ledger.realize_judge(pos.mint, realized_flags(trade.pnl_usd, trade.reason))
        return 1
    return 0


def _keep_mark(
    record: bool,
    ledger: Ledger,
    pos: Position,
    mark: Mark | None,
    *,
    ts: str,
    now_ms: int,
) -> None:
    if record:
        remember_mark(ledger, pos, mark, ts, now_ms)


def _keep_shadow(
    record: bool,
    ledger: Ledger,
    trade: Trade,
    quote: SellQuote | None,
    mark: Mark,
    *,
    cfg: FunnelConfig,
    decimals: int | None,
) -> None:
    if record:
        remember_shadow(ledger, trade, quote, mark, flat_bps=cfg.slippage_bps, decimals=decimals)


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
    btc_1h: Decimal | None,
    sol_1h: Decimal | None,
) -> tuple[list[Judgement], int]:
    open_mints = {pos.mint for pos in positions if is_baseline_position(cfg, pos)}
    judgements: list[Judgement] = []
    evaluated = 0
    for mint in mints:
        if mint in open_mints or not _due(ledger, cfg, mint, now_ms):
            continue
        checked = getattr(feed, "load_checked", None)
        if callable(checked):
            outcome = await checked(mint)
            if getattr(outcome, "ghost", False):
                _record_fetch_failure(ledger, mint, ts, now_ms, "migrate_ghost")
                finish = getattr(feed, "finish_migration", None)
                if callable(finish):
                    finish(mint)
                continue
            if getattr(outcome, "retryable", False):
                reason = str(getattr(outcome, "reason", "fetch_failed"))
                _defer_slot(feed, ledger, mint, ts, now_ms=now_ms, reason=reason)
                continue
            facts = getattr(outcome, "facts", None)
            fail = str(getattr(outcome, "reason", ""))
            if facts is None:
                _record_fetch_failure(ledger, mint, ts, now_ms, fail or "fetch_failed")
                slot = _eval_slot(feed, mint)
                _ack_migration(feed, mint)
                continue
        else:
            facts = await feed.load(mint)
        evaluated += 1
        slot = _eval_slot(feed, mint)
        _ack_migration(feed, mint)
        if facts is None:
            _record_fetch_failure(ledger, mint, ts, now_ms)
            continue
        facts = _with_migration_age(feed, facts, now_ms)
        item = _one_judgement(facts, cfg, signal, ledger, ts=ts, now_ms=now_ms)
        if item.passed:
            item = await _sell_check(feed, item, cfg, ledger, ts)
        _write_lab(
            feed,
            ledger,
            cfg,
            item,
            facts,
            ts=ts,
            now_ms=now_ms,
            btc_1h=btc_1h,
            sol_1h=sol_1h,
            eval_slot=slot,
        )
        judgements.append(item)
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


async def _regime(feed: FunnelFeed) -> tuple[Decimal | None, Decimal | None]:
    fn = getattr(feed, "market_changes", None)
    if not callable(fn):
        return None, None
    found = await fn()
    if not isinstance(found, tuple) or len(found) != 2:
        return None, None
    btc = found[0] if isinstance(found[0], Decimal) else None
    sol = found[1] if isinstance(found[1], Decimal) else None
    return btc, sol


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


async def _sell_check(
    feed: FunnelFeed,
    item: Judgement,
    cfg: FunnelConfig,
    ledger: Ledger,
    ts: str,
) -> Judgement:
    quote_fn = getattr(feed, "sell_quote", None)
    if not callable(quote_fn):
        return item
    quote = await quote_fn(item.facts)
    if not isinstance(quote, SellQuote):
        quote = SellQuote("error", None, None)
    flags = TokenFlags(
        transfer_fee="fee" in item.facts.token_flags,
        transfer_hook="hook" in item.facts.token_flags,
        permanent_delegate="delegate" in item.facts.token_flags,
        default_frozen="frozen" in item.facts.token_flags,
        raw=item.facts.token_flags,
    )
    ok, reason = decide_sellability(quote, flags, impact_max=cfg.sell_impact_max)
    slip = "" if quote.implied_slip_bps is None else str(quote.implied_slip_bps)
    ledger.add_note(ts, f"quote_slip_entry {item.facts.mint} status={quote.status} bps={slip}")
    if not ok:
        item.passed = False
        item.weight = None
        item.reasons = (*item.reasons, reason)
    return item


def _write_lab(
    feed: FunnelFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    item: Judgement,
    facts: TokenFacts,
    *,
    ts: str,
    now_ms: int,
    btc_1h: Decimal | None,
    sol_1h: Decimal | None,
    eval_slot: int | None,
) -> None:
    previous = ledger.previous_holders(facts.mint)
    growth = None
    if previous and facts.total_holders is not None and previous > 0:
        growth = Decimal(facts.total_holders) / Decimal(previous) - 1
    name = normalize_name(facts.symbol)
    runup = facts.runup_pct if facts.runup_pct is not None else Decimal(0)
    if facts.h24_pct is not None and facts.h24_pct > runup:
        runup = facts.h24_pct
    grads = _graduations(feed)
    ledger.add_lab(
        mint=facts.mint,
        symbol=facts.symbol,
        ts=ts,
        epoch_ms=now_ms,
        passed=item.passed,
        reasons=item.reasons,
        price=facts.price_usd,
        total_holders=facts.total_holders,
        holders_growth=growth,
        largest_holder_pct=facts.largest_holder_pct,
        insider_group_size=facts.insider_group_size,
        insider_network_pct=facts.insider_network_pct,
        creator_token_count=facts.creator_token_count,
        token_flags=facts.token_flags,
        clone_name=is_clone(name, ledger.prior_runners()),
        btc_1h=btc_1h,
        sol_1h=sol_1h,
        graduations=grads,
        eval_slot=eval_slot,
        runup_pct=runup,
        normalized_name=name,
        insider_state=facts.insider_state,
        graph_insiders=facts.graph_insiders,
        deepest_pool_usd=facts.deepest_pool_usd,
        onchain_quote_sol=facts.onchain_quote_sol,
        top10_with_pool=facts.top10_with_pool_pct,
        top10_without_pool=facts.top10_holder_pct,
        onchain_lp_burned=facts.onchain_lp_burned,
    )
    note = f"insider_state {facts.mint} {facts.insider_state} graph={facts.graph_insiders}"
    ledger.add_note(ts, note)
    ledger.schedule_forward(facts.mint, now_ms, cfg.lab_horizons)


def _graduations(feed: FunnelFeed) -> int | None:
    count = getattr(feed, "graduations_per_hour", None)
    if not callable(count):
        return None
    value = count()
    return value if isinstance(value, int) else None


def _eval_slot(feed: FunnelFeed, mint: str) -> int | None:
    look = getattr(feed, "eval_slot", None)
    if not callable(look):
        return None
    value = look(mint)
    return value if isinstance(value, int) else None


def _shadow_holders(
    ledger: Ledger,
    mint: str,
    mark: Mark,
    cfg: FunnelConfig,
    *,
    now_ms: int,
    ts: str,
) -> None:
    window = cfg.holder_dump_window_seconds * 1000
    for address, pct in mark.holders:
        prior = ledger.holder_drop(mint, address, now_ms, window)
        if prior is not None and prior - pct >= cfg.holder_dump_points:
            drop = prior - pct
            ledger.add_note(ts, f"would_fire holder_dump {mint} {address} drop={drop}")
        ledger.add_holder_sample(mint, address, pct, now_ms)


async def _fill_forward(
    feed: FunnelFeed, ledger: Ledger, cfg: FunnelConfig, *, ts: str, now_ms: int
) -> None:
    price_fn = getattr(feed, "mark", None)
    if not callable(price_fn):
        return
    for row_id, mint in ledger.due_forward(now_ms, cfg.forward_marks_per_poll):
        mark = await price_fn(mint, want_creator=False)
        if isinstance(mark, Mark) and mark.price_usd is not None and mark.price_usd > 0:
            ledger.fill_forward(row_id, mark.price_usd, ts)


async def _log_exit_quote(
    feed: FunnelFeed, ledger: Ledger, pos: Position, ts: str, tokens: Decimal
) -> tuple[SellQuote | None, int | None]:
    """The exit quote that was already fetched. One call, same place as before."""
    quote_fn = getattr(feed, "sell_quote", None)
    load = getattr(feed, "load", None)
    if not callable(quote_fn) or not callable(load):
        return None, None
    facts = await load(pos.mint)
    if not isinstance(facts, TokenFacts):
        return None, None
    quote = await quote_fn(facts, **quote_kwargs(quote_fn, exit_atoms(tokens, facts.decimals)))
    if not isinstance(quote, SellQuote):
        return None, facts.decimals
    slip = "" if quote.implied_slip_bps is None else str(quote.implied_slip_bps)
    ledger.add_note(ts, f"quote_slip_exit {pos.mint} status={quote.status} bps={slip}")
    return quote, facts.decimals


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
        if not is_baseline_position(cfg, pos):
            continue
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
    open_mints = {pos.mint for pos in positions if is_baseline_position(cfg, pos)}
    current = [pos for pos in positions if counts_version(cfg, pos.config_version)]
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


def _defer_slot(
    feed: FunnelFeed,
    ledger: Ledger,
    mint: str,
    ts: str,
    *,
    now_ms: int,
    reason: str,
) -> None:
    """Keep the slot. Three failed cycles record the reason and move on."""
    bump = getattr(feed, "bump_migration_try", None)
    count = bump(mint) if callable(bump) else 3
    ledger.add_note(ts, f"{reason} {mint} try={count}")
    if isinstance(count, int) and count < 3:
        hold = getattr(feed, "hold_migration", None)
        if callable(hold):
            hold(mint, now_ms + 20_000)
        return
    _record_fetch_failure(ledger, mint, ts, now_ms, reason)
    _ack_migration(feed, mint)


def _record_fetch_failure(
    ledger: Ledger, mint: str, ts: str, now_ms: int, reason: str = "fetch_failed"
) -> None:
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
        reasons=(reason,),
        weight=None,
    )
    ledger.add_lab(
        mint=mint,
        symbol="?",
        ts=ts,
        epoch_ms=now_ms,
        passed=False,
        reasons=(reason,),
        price=None,
        total_holders=None,
        holders_growth=None,
        largest_holder_pct=None,
        insider_group_size=None,
        insider_network_pct=None,
        creator_token_count=None,
        token_flags="",
        clone_name=False,
        btc_1h=None,
        sol_1h=None,
        graduations=None,
        eval_slot=None,
        runup_pct=None,
        normalized_name="",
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
    """Baseline day halt. Unrealized pnl can trip it, and the trip latches.

    A recovery later the same UTC day does not clear the flag. The next bot
    day is a new ``day`` string, so the latch does not apply and the total
    is computed again.
    """
    latched = ledger.day_halt_latched(cfg.config_version, day)
    baseline = [pos for pos in positions if is_baseline_position(cfg, pos)]
    total = ledger.realized_on(day) + sum(
        (unrealized_pnl(pos, cfg) for pos in baseline), start=Decimal(0)
    )
    tripped = latched or loss_limit_hit(total, cfg)
    ledger.save_sleeve_book(
        config_version=cfg.config_version,
        sleeve_id="s0",
        equity=cfg.paper_equity_usd,
        realized=ledger.realized_on(day),
        day=day,
        day_pnl=ledger.realized_on(day),
        halted=tripped,
    )
    return tripped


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
