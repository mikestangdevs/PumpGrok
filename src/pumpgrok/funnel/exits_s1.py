"""S1 asymmetric runner exits. The baseline ``plan_exit`` path is untouched.

Same safety exits as S0 (kill, rug, liquidity, dev, whale, panic, lp). The
profit ladder is replaced:

1. At 10 minutes, flatten when the peak gain is still under +15%.
2. After the first scale-out, the stop moves to breakeven including round-trip
   fees and slippage.
3. Sell one third at +100% (2x), one third at +200% (3x), and trail the last
   third with a 40% stop from the peak.
"""

from __future__ import annotations

from decimal import Decimal

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.exits import (
    _past_hard_stop,
    _protective,
    _velocity_stop,
    hazard_exit,
    plan_exit,
)
from pumpgrok.funnel.fills import protective_mid
from pumpgrok.funnel.models import ExitOrder, Mark, Position

__all__ = [
    "S1_RUNNER_TRAIL",
    "S1_SCALE",
    "S1_TIME_STOP_PEAK",
    "S1_TIME_STOP_S",
    "S1_TP1_GAIN",
    "S1_TP2_GAIN",
    "breakeven_mid",
    "plan_exit_for",
    "plan_s1_exit",
    "tp1_done",
    "uses_s1_exits",
]

S1_TIME_STOP_S = 600
S1_TIME_STOP_PEAK = Decimal("0.15")
S1_TP1_GAIN = Decimal("1")
S1_TP2_GAIN = Decimal("2")
S1_SCALE = Decimal(1) / Decimal(3)
S1_RUNNER_TRAIL = Decimal("0.40")
_DUST = Decimal("0.0000001")


def uses_s1_exits(cfg: FunnelConfig, config_version: str) -> bool:
    """True when this position's sleeve trades the S1 ladder."""
    for sleeve in cfg.sleeves:
        if sleeve.config_version == config_version and sleeve.exits == "s1":
            return True
    return False


def plan_exit_for(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    now_ms: int,
    *,
    kill: bool,
) -> ExitOrder | None:
    """Baseline positions keep ``plan_exit``. S1 sleeves use the runner ladder."""
    if uses_s1_exits(cfg, pos.config_version):
        return plan_s1_exit(pos, mark, cfg, now_ms, kill=kill)
    return plan_exit(pos, mark, cfg, now_ms, kill=kill)


def plan_s1_exit(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    now_ms: int,
    *,
    kill: bool,
) -> ExitOrder | None:
    """Choose an S1 sell, or None to keep the position."""
    fresh = mark.price_usd if mark.price_usd is not None and mark.price_usd > 0 else None
    mid = fresh if fresh is not None else pos.last_price
    if not (pos.status == "open" and pos.tokens_remaining > 0 and mid > 0):
        return None
    hazard = hazard_exit(pos, mark, cfg, now_ms, kill=kill, include_price_stop=False)
    if hazard is not None:
        return hazard
    if fresh is None:
        return _time_stop(pos, cfg, now_ms, mid, stale=True)
    return _live(pos, mark, cfg, fresh, now_ms)


def breakeven_mid(entry_price: Decimal, fee_bps: int, slippage_bps: int) -> Decimal:
    """Mid that covers the buy fee already in the fill plus the sell fee and slip."""
    fee = Decimal(fee_bps) / Decimal(10_000)
    slip = Decimal(slippage_bps) / Decimal(10_000)
    denominator = (Decimal(1) - fee) ** 2 * (Decimal(1) - slip)
    if entry_price <= 0 or denominator <= 0:
        return entry_price
    return entry_price / denominator


def tp1_done(pos: Position) -> bool:
    """True once at least one third of the original bag has been sold."""
    if pos.tokens_original <= 0:
        return False
    sold = (pos.tokens_original - pos.tokens_remaining) / pos.tokens_original
    return sold + _DUST >= S1_SCALE


def _live(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    price: Decimal,
    now_ms: int,
) -> ExitOrder | None:
    if not tp1_done(pos) and (
        _velocity_stop(pos, cfg, price, now_ms) or _past_hard_stop(pos, cfg, price, now_ms)
    ):
        return _protective(pos, "hard_stop", price, mark, cfg, now_ms=now_ms, stale=False)
    timed = _time_stop(pos, cfg, now_ms, price, stale=False)
    if timed is not None:
        return timed
    even = _breakeven(pos, mark, cfg, price, now_ms)
    if even is not None:
        return even
    scaled = _scale(pos, price)
    if scaled is not None:
        return scaled
    return _trail(pos, price)


def _time_stop(
    pos: Position,
    cfg: FunnelConfig,
    now_ms: int,
    mid: Decimal,
    *,
    stale: bool,
) -> ExitOrder | None:
    del cfg
    if tp1_done(pos) or pos.entry_price <= 0:
        return None
    if now_ms - pos.opened_ms < S1_TIME_STOP_S * 1000:
        return None
    peak_gain = (pos.peak_price - pos.entry_price) / pos.entry_price
    if peak_gain >= S1_TIME_STOP_PEAK:
        return None
    return _flatten(pos, "time_stop", mid, stale)


def _breakeven(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    price: Decimal,
    now_ms: int,
) -> ExitOrder | None:
    if not tp1_done(pos) or pos.entry_price <= 0:
        return None
    stop = breakeven_mid(pos.entry_price, cfg.fee_bps_per_side, cfg.slippage_bps)
    if price > stop:
        return None
    ratio = (stop / pos.entry_price) - Decimal(1)
    mid = protective_mid(
        price,
        pos.entry_price,
        ratio,
        fresh=True,
        entry_liquidity=pos.entry_liquidity_usd,
        observed_liquidity=mark.liquidity_usd,
    )
    return ExitOrder("breakeven", pos.tokens_remaining, mid, False)


def _scale(pos: Position, price: Decimal) -> ExitOrder | None:
    if pos.entry_price <= 0 or pos.tokens_original <= 0:
        return None
    gain = (price - pos.entry_price) / pos.entry_price
    sold = pos.tokens_original - pos.tokens_remaining
    steps = (
        (S1_TP1_GAIN, S1_SCALE),
        (S1_TP2_GAIN, S1_SCALE * 2),
    )
    chosen: ExitOrder | None = None
    for target_gain, fraction in steps:
        if gain < target_gain:
            continue
        tokens = min(pos.tokens_remaining, pos.tokens_original * fraction - sold)
        if tokens > 0:
            chosen = ExitOrder(f"take_profit_{target_gain}", tokens, price, False)
    return chosen


def _trail(pos: Position, price: Decimal) -> ExitOrder | None:
    if pos.tokens_original <= 0 or pos.peak_price <= 0:
        return None
    if pos.tokens_remaining > pos.tokens_original * (S1_SCALE + _DUST):
        return None
    if price > pos.peak_price * (Decimal(1) - S1_RUNNER_TRAIL):
        return None
    return _flatten(pos, "trailing_stop", price, False)


def _flatten(pos: Position, reason: str, mid: Decimal, stale: bool) -> ExitOrder:
    label = f"{reason}_stale_mark" if stale else reason
    return ExitOrder(label, pos.tokens_remaining, mid, stale)
