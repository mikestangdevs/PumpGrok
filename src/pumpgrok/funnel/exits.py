"""Exit rules. First match wins. Thresholds come from the funnel config."""

from __future__ import annotations

from decimal import Decimal

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.models import ExitOrder, Mark, Position

__all__ = ["note_fresh_mark", "plan_exit"]


def note_fresh_mark(pos: Position, mark: Mark, now_ms: int) -> None:
    """Remember a fresh price, peak, and creator reading. Missing fields stay."""
    price = mark.price_usd
    if price is not None and price > 0:
        pos.last_price = price
        pos.peak_price = max(pos.peak_price, price)
    if mark.creator_holder_pct is not None:
        pos.creator_pct_now = mark.creator_holder_pct
        pos.creator_checked_ms = now_ms


def plan_exit(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    now_ms: int,
    *,
    kill: bool,
) -> ExitOrder | None:
    """Choose a sell, or None to keep the position."""
    fresh = mark.price_usd if mark.price_usd is not None and mark.price_usd > 0 else None
    mid = fresh if fresh is not None else pos.last_price
    order: ExitOrder | None = None
    if pos.status == "open" and pos.tokens_remaining > 0 and mid > 0:
        order = _choose(pos, mark, cfg, now_ms=now_ms, fresh=fresh, mid=mid, kill=kill)
    return order


def _all(pos: Position, reason: str, mid: Decimal, stale: bool) -> ExitOrder:
    label = f"{reason}_stale_mark" if stale else reason
    return ExitOrder(label, pos.tokens_remaining, mid, stale)


def _choose(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    *,
    now_ms: int,
    fresh: Decimal | None,
    mid: Decimal,
    kill: bool,
) -> ExitOrder | None:
    stale = fresh is None
    if kill:
        return _all(pos, "kill_switch", mid, stale)
    forced = _forced(pos, mark, cfg, mid, stale)
    if forced is not None:
        return forced
    if fresh is None:
        return _time_stop(pos, cfg, now_ms, mid, stale=True)
    return _profit(pos, cfg, fresh) or _time_stop(pos, cfg, now_ms, fresh, stale=False)


def _forced(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    mid: Decimal,
    stale: bool,
) -> ExitOrder | None:
    order: ExitOrder | None = None
    if mark.rugged is True:
        order = _all(pos, "rugged", mid, stale)
    elif _liquidity_down(pos, mark, cfg):
        order = _all(pos, "liquidity_drop", mid, stale)
    elif _dev_sold(pos, mark, cfg):
        order = _all(pos, "dev_sell", mid, stale)
    elif _dev_heavy(mark, cfg):
        order = _all(pos, "dev_heavy", mid, stale)
    elif _whale_dump(pos, mark, cfg):
        order = _all(pos, "whale_dump", mid, stale)
    elif _panic(mark, cfg):
        order = _all(pos, "panic", mid, stale)
    elif _lp_unlock(pos, mark, cfg):
        order = _all(pos, "lp_unlock", mid, stale)
    elif not stale and pos.entry_price > 0:
        order = _price_stop(pos, cfg, mid)
    return order


def _price_stop(pos: Position, cfg: FunnelConfig, mid: Decimal) -> ExitOrder | None:
    gain = (mid - pos.entry_price) / pos.entry_price
    order: ExitOrder | None = None
    if gain <= cfg.hard_stop_pct:
        order = _all(pos, "hard_stop", mid, False)
    elif _flyer(pos, cfg) and mid <= pos.peak_price * (Decimal(1) - cfg.trail_drawdown_pct):
        order = _all(pos, "trailing_stop", mid, False)
    return order


def _flyer(pos: Position, cfg: FunnelConfig) -> bool:
    if pos.tokens_original <= 0:
        return False
    return pos.tokens_remaining <= pos.tokens_original * cfg.trail_remainder_fraction


def _liquidity_down(pos: Position, mark: Mark, cfg: FunnelConfig) -> bool:
    if mark.liquidity_usd is None or pos.entry_liquidity_usd <= 0:
        return False
    floor = pos.entry_liquidity_usd * (Decimal(1) - cfg.liquidity_drop_pct)
    return mark.liquidity_usd < floor


def _dev_sold(pos: Position, mark: Mark, cfg: FunnelConfig) -> bool:
    if mark.creator_holder_pct is None:
        return False
    return mark.creator_holder_pct < pos.creator_pct_entry - cfg.dev_sell_drop_pct_points


def _dev_heavy(mark: Mark, cfg: FunnelConfig) -> bool:
    if mark.creator_holder_pct is None:
        return False
    return mark.creator_holder_pct >= cfg.dev_abort_holder_pct


def _whale_dump(pos: Position, mark: Mark, cfg: FunnelConfig) -> bool:
    if mark.top_holder_pct is None or pos.entry_top_holder_pct <= 0:
        return False
    sold = pos.entry_top_holder_pct - mark.top_holder_pct
    return sold >= cfg.whale_dump_pct_points


def _panic(mark: Mark, cfg: FunnelConfig) -> bool:
    if mark.buys_m5 is None or mark.sells_m5 is None or mark.buys_m5 <= 0:
        return False
    return mark.sells_m5 > mark.buys_m5 * cfg.panic_sell_multiple


def _lp_unlock(pos: Position, mark: Mark, cfg: FunnelConfig) -> bool:
    if mark.lp_locked_pct is None or pos.entry_lp_locked_pct <= 0:
        return False
    return mark.lp_locked_pct < cfg.min_lp_locked_pct


def _profit(pos: Position, cfg: FunnelConfig, price: Decimal) -> ExitOrder | None:
    if pos.entry_price <= 0 or pos.tokens_original <= 0:
        return None
    gain = (price - pos.entry_price) / pos.entry_price
    sold = pos.tokens_original - pos.tokens_remaining
    chosen: ExitOrder | None = None
    for step in cfg.take_profit:
        if gain < step.gain_pct:
            continue
        target = pos.tokens_original * step.sell_fraction_of_original
        tokens = min(pos.tokens_remaining, target - sold)
        if tokens > 0:
            chosen = ExitOrder(f"take_profit_{step.gain_pct}", tokens, price, False)
    return chosen


def _time_stop(
    pos: Position,
    cfg: FunnelConfig,
    now_ms: int,
    mid: Decimal,
    *,
    stale: bool,
) -> ExitOrder | None:
    held_ms = now_ms - pos.opened_ms
    if held_ms < cfg.max_hold_seconds * 1000 or pos.entry_price <= 0:
        return None
    peak_gain = (pos.peak_price - pos.entry_price) / pos.entry_price
    if peak_gain >= cfg.trail_activate_gain_pct:
        return None
    return _all(pos, "time_stop", mid, stale)
