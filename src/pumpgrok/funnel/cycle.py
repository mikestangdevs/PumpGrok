"""Decide entries and apply exits. No network in this module."""

from __future__ import annotations

import logging
from decimal import Decimal

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.exits import note_fresh_mark
from pumpgrok.funnel.exits_s1 import plan_exit_for
from pumpgrok.funnel.fills import buy_fill, scaled_slippage_bps, sell_fill
from pumpgrok.funnel.gates import evaluate_gates
from pumpgrok.funnel.models import ExitOrder, Judgement, Mark, Position, TokenFacts, Trade
from pumpgrok.funnel.signals import SignalSource

__all__ = ["apply_exit", "judge", "open_position", "unrealized_pnl"]

log = logging.getLogger("pumpgrok.funnel")


def judge(facts: TokenFacts, cfg: FunnelConfig, signal: SignalSource) -> Judgement:
    """Gate first. The signal is called only when every gate passed."""
    verdict = evaluate_gates(facts, cfg)
    if not verdict.passed:
        return Judgement(facts, False, verdict.reasons, None)
    return Judgement(facts, True, ("passed",), _weight(signal, facts.mint))


def open_position(
    facts: TokenFacts,
    cfg: FunnelConfig,
    *,
    position_id: str,
    ts: str,
    epoch_ms: int,
) -> tuple[Position, Trade]:
    """Paper buy at the fixed ticket. Caller has already checked the gates."""
    price = facts.price_usd
    liquidity = facts.liquidity_usd
    creator = facts.creator
    creator_pct = facts.creator_holder_pct
    if price is None or liquidity is None or creator is None or creator_pct is None:
        raise RuntimeError("open requires a fully gated mint")
    portion = cfg.ticket_usd * cfg.entry_stages[0]
    slip = scaled_slippage_bps(
        cfg.slippage_bps,
        liquidity,
        below_usd=cfg.slippage_scales_below_usd,
        cap_bps=cfg.max_scaled_slippage_bps,
    )
    fill = buy_fill(portion, price, cfg.fee_bps_per_side, slip)
    pos = Position(
        position_id=position_id,
        mint=facts.mint,
        symbol=facts.symbol,
        status="open",
        opened_ts=ts,
        opened_ms=epoch_ms,
        closed_ts="",
        tokens_original=fill.tokens,
        tokens_remaining=fill.tokens,
        cost_usd_original=fill.cost_usd,
        cost_usd_remaining=fill.cost_usd,
        entry_price=fill.fill_price,
        entry_liquidity_usd=liquidity,
        last_price=fill.fill_price,
        peak_price=fill.fill_price,
        creator=creator,
        creator_pct_entry=creator_pct,
        creator_pct_now=creator_pct,
        creator_checked_ms=epoch_ms,
        realized_pnl_usd=Decimal(0),
        last_reason="gates_passed",
        stages_done=1,
        entry_top_holder_pct=facts.largest_holder_pct or Decimal(0),
        entry_lp_locked_pct=facts.lp_locked_pct or Decimal(0),
        config_version=cfg.config_version,
        entry_quote_reserve_sol=facts.quote_reserve_sol or Decimal(0),
        last_liquidity_usd=liquidity,
        last_quote_reserve_sol=facts.quote_reserve_sol or Decimal(0),
        sample_ms=epoch_ms,
    )
    trade = Trade(
        position_id=position_id,
        mint=facts.mint,
        symbol=facts.symbol,
        side="buy",
        ts=ts,
        epoch_ms=epoch_ms,
        size_usd=fill.cost_usd,
        fill_price=fill.fill_price,
        token_amount=fill.tokens,
        fee_usd=fill.fee_usd,
        slippage_usd=fill.slippage_usd,
        pnl_usd=None,
        reason="gates_passed",
    )
    return pos, trade


def add_tranche(
    pos: Position,
    facts: TokenFacts,
    cfg: FunnelConfig,
    *,
    ts: str,
    epoch_ms: int,
) -> Trade:
    """Buy the next configured fraction of the fixed ticket."""
    price = facts.price_usd
    if price is None or pos.stages_done >= len(cfg.entry_stages):
        raise RuntimeError("tranche requires a price and a remaining stage")
    portion = cfg.ticket_usd * cfg.entry_stages[pos.stages_done]
    fill = buy_fill(portion, price, cfg.fee_bps_per_side, cfg.slippage_bps)
    total = pos.tokens_remaining + fill.tokens
    pos.entry_price = (
        pos.entry_price * pos.tokens_remaining + fill.fill_price * fill.tokens
    ) / total
    pos.tokens_original += fill.tokens
    pos.tokens_remaining = total
    pos.cost_usd_original += fill.cost_usd
    pos.cost_usd_remaining += fill.cost_usd
    pos.last_price = fill.fill_price
    pos.peak_price = max(pos.peak_price, fill.fill_price)
    pos.stages_done += 1
    pos.last_reason = f"stage_{pos.stages_done}"
    return Trade(
        position_id=pos.position_id,
        mint=pos.mint,
        symbol=pos.symbol,
        side="buy",
        ts=ts,
        epoch_ms=epoch_ms,
        size_usd=fill.cost_usd,
        fill_price=fill.fill_price,
        token_amount=fill.tokens,
        fee_usd=fill.fee_usd,
        slippage_usd=fill.slippage_usd,
        pnl_usd=None,
        reason=pos.last_reason,
    )


def apply_exit(
    pos: Position,
    order: ExitOrder,
    cfg: FunnelConfig,
    *,
    ts: str,
    epoch_ms: int,
) -> Trade:
    """Sell ``order.tokens`` and update the position in place."""
    tokens = min(order.tokens, pos.tokens_remaining)
    before = pos.tokens_remaining
    cost = pos.cost_usd_remaining * (tokens / before)
    slippage = cfg.slippage_bps if order.slippage_bps is None else order.slippage_bps
    fill = sell_fill(tokens, order.mid_price, cost, cfg.fee_bps_per_side, slippage)
    pos.tokens_remaining = before - tokens
    pos.cost_usd_remaining -= cost
    pos.realized_pnl_usd += fill.pnl_usd
    pos.last_reason = order.reason
    if pos.tokens_remaining <= Decimal("0.000000000001"):
        pos.tokens_remaining = Decimal(0)
        pos.cost_usd_remaining = Decimal(0)
        pos.status = "closed"
        pos.closed_ts = ts
    return Trade(
        position_id=pos.position_id,
        mint=pos.mint,
        symbol=pos.symbol,
        side="sell",
        ts=ts,
        epoch_ms=epoch_ms,
        size_usd=fill.proceeds_usd,
        fill_price=fill.fill_price,
        token_amount=fill.tokens,
        fee_usd=fill.fee_usd,
        slippage_usd=fill.slippage_usd,
        pnl_usd=fill.pnl_usd,
        reason=order.reason,
    )


def book_at_zero(pos: Position, *, ts: str, epoch_ms: int) -> Trade:
    """Close the remainder at a zero fill. The loss is the remaining cost."""
    tokens = pos.tokens_remaining
    loss = pos.cost_usd_remaining
    pos.tokens_remaining = Decimal(0)
    pos.cost_usd_remaining = Decimal(0)
    pos.realized_pnl_usd -= loss
    pos.last_price = Decimal(0)
    pos.last_reason = "no_price"
    pos.status = "closed"
    pos.closed_ts = ts
    return Trade(
        position_id=pos.position_id,
        mint=pos.mint,
        symbol=pos.symbol,
        side="sell",
        ts=ts,
        epoch_ms=epoch_ms,
        size_usd=Decimal(0),
        fill_price=Decimal(0),
        token_amount=tokens,
        fee_usd=Decimal(0),
        slippage_usd=Decimal(0),
        pnl_usd=-loss,
        reason="no_price",
    )


def unrealized_pnl(pos: Position, cfg: FunnelConfig) -> Decimal:
    """Mark-to-market pnl of the remainder, using the last price and the fee model."""
    if pos.tokens_remaining <= 0 or pos.last_price <= 0:
        return Decimal(0)
    fill = sell_fill(
        pos.tokens_remaining,
        pos.last_price,
        pos.cost_usd_remaining,
        cfg.fee_bps_per_side,
        cfg.slippage_bps,
    )
    return fill.pnl_usd


def consider_mark(
    pos: Position, mark: Mark, cfg: FunnelConfig, now_ms: int, *, kill: bool
) -> ExitOrder | None:
    """Ask the exit rules against the previous sample, then store this mark."""
    order = plan_exit_for(pos, mark, cfg, now_ms, kill=kill)
    note_fresh_mark(pos, mark, now_ms)
    _remember_sample(pos, mark, now_ms)
    return order


def _remember_sample(pos: Position, mark: Mark, now_ms: int) -> None:
    """Keep the last positive liquidity and quote so the next poll can see velocity."""
    if mark.liquidity_usd is not None and mark.liquidity_usd > 0:
        pos.last_liquidity_usd = mark.liquidity_usd
    if mark.quote_reserve_sol is not None and mark.quote_reserve_sol > 0:
        pos.last_quote_reserve_sol = mark.quote_reserve_sol
    priced = mark.price_usd is not None and mark.price_usd > 0
    pooled = mark.liquidity_usd is not None and mark.liquidity_usd > 0
    if priced or pooled:
        pos.sample_ms = now_ms


def _weight(signal: SignalSource, mint: str) -> Decimal:
    try:
        raw: object = signal.weight(mint)
    except Exception as exc:
        log.info("signal weight failed mint=%s error=%s", mint, type(exc).__name__)
        return Decimal(0)
    if isinstance(raw, Decimal):
        return raw
    return Decimal(0)
