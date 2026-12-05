"""Decide entries and apply exits. No network in this module."""

from __future__ import annotations

import logging
from decimal import Decimal

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.exits import note_fresh_mark, plan_exit
from pumpgrok.funnel.fills import buy_fill, sell_fill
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
    fill = buy_fill(cfg.ticket_usd, price, cfg.fee_bps_per_side, cfg.slippage_bps)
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
    fill = sell_fill(tokens, order.mid_price, cost, cfg.fee_bps_per_side, cfg.slippage_bps)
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
    """Update the peak, then ask the exit rules."""
    note_fresh_mark(pos, mark, now_ms)
    return plan_exit(pos, mark, cfg, now_ms, kill=kill)


def _weight(signal: SignalSource, mint: str) -> Decimal:
    try:
        value = signal.weight(mint)
    except Exception as exc:
        log.info("signal weight failed mint=%s error=%s", mint, type(exc).__name__)
        return Decimal(0)
    if not isinstance(value, Decimal) or value < 0:
        return Decimal(0)
    return value
