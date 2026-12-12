"""Exit rules. First match wins. Thresholds come from the funnel config."""

from __future__ import annotations

from decimal import Decimal

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.fills import drain_slippage_bps, protective_mid
from pumpgrok.funnel.models import ExitOrder, Mark, Position

__all__ = ["hazard_exit", "note_fresh_mark", "plan_exit"]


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
    return ExitOrder(_label(reason, stale), pos.tokens_remaining, mid, stale)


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
    forced = _forced(pos, mark, cfg, mid, stale=stale, now_ms=now_ms)
    if forced is not None:
        return forced
    if fresh is None:
        return _time_stop(pos, cfg, now_ms, mid, stale=True)
    return _profit(pos, cfg, fresh) or _time_stop(pos, cfg, now_ms, fresh, stale=False)


def hazard_exit(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    now_ms: int,
    *,
    kill: bool,
    include_price_stop: bool = True,
) -> ExitOrder | None:
    """Kill switch and rug-style exits. Profit and time rules stay with the caller.

    ``include_price_stop`` defaults on, which is the baseline path. A sleeve that
    replaces the hard stop after its first scale-out passes False.
    """
    fresh = mark.price_usd if mark.price_usd is not None and mark.price_usd > 0 else None
    mid = fresh if fresh is not None else pos.last_price
    if not (pos.status == "open" and pos.tokens_remaining > 0 and mid > 0):
        return None
    stale = fresh is None
    if kill:
        return _all(pos, "kill_switch", mid, stale)
    return _forced(
        pos,
        mark,
        cfg,
        mid,
        stale=stale,
        now_ms=now_ms,
        include_price_stop=include_price_stop,
    )


def _forced(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    mid: Decimal,
    *,
    stale: bool,
    now_ms: int,
    include_price_stop: bool = True,
) -> ExitOrder | None:
    order: ExitOrder | None = None
    if mark.rugged is True:
        order = _all(pos, "rugged", mid, stale)
    elif _liquidity_down(pos, mark, cfg, now_ms):
        order = _protective(pos, "liquidity_drop", mid, mark, cfg, now_ms=now_ms, stale=stale)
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
    elif include_price_stop and not stale and pos.entry_price > 0:
        order = _price_stop(pos, mark, cfg, mid, now_ms)
    return order


def _price_stop(
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    mid: Decimal,
    now_ms: int,
) -> ExitOrder | None:
    order: ExitOrder | None = None
    if _velocity_stop(pos, cfg, mid, now_ms) or _past_hard_stop(pos, cfg, mid, now_ms):
        order = _protective(pos, "hard_stop", mid, mark, cfg, now_ms=now_ms, stale=False)
    elif _flyer(pos, cfg) and mid <= pos.peak_price * (Decimal(1) - cfg.trail_drawdown_pct):
        order = _all(pos, "trailing_stop", mid, False)
    return order


def _protective(
    pos: Position,
    reason: str,
    observed: Decimal,
    mark: Mark,
    cfg: FunnelConfig,
    *,
    now_ms: int,
    stale: bool,
) -> ExitOrder:
    """Stop and liquidity exits. A fresh intact pool fills at the stop, not the wick."""
    mid = observed
    slip: int | None = None
    if not stale:
        mid = protective_mid(
            observed,
            pos.entry_price,
            _active_hard_stop(pos, cfg, now_ms),
            fresh=_sample_fresh(pos, cfg, now_ms),
            entry_liquidity=pos.entry_liquidity_usd,
            observed_liquidity=mark.liquidity_usd,
        )
        slip = drain_slippage_bps(
            cfg.slippage_bps,
            mark.liquidity_usd,
            below_usd=cfg.slippage_scales_below_usd,
            cap_bps=cfg.max_scaled_slippage_bps,
        )
    return ExitOrder(_label(reason, stale), pos.tokens_remaining, mid, stale, slip)


def _label(reason: str, stale: bool) -> str:
    if stale:
        return f"{reason}_stale_mark"
    return reason


def _flyer(pos: Position, cfg: FunnelConfig) -> bool:
    if pos.tokens_original <= 0:
        return False
    return pos.tokens_remaining <= pos.tokens_original * cfg.trail_remainder_fraction


def _in_fast_window(pos: Position, cfg: FunnelConfig, now_ms: int) -> bool:
    return now_ms - pos.opened_ms < cfg.fast_rug_window_seconds * 1000


def _sample_age_ms(pos: Position, now_ms: int) -> int:
    baseline = pos.sample_ms if pos.sample_ms > 0 else pos.opened_ms
    return max(0, now_ms - baseline)


def _sample_fresh(pos: Position, cfg: FunnelConfig, now_ms: int) -> bool:
    return _sample_age_ms(pos, now_ms) <= cfg.fast_rug_fresh_ms


def _trail_armed(pos: Position, cfg: FunnelConfig) -> bool:
    if pos.entry_price <= 0:
        return False
    peak_gain = (pos.peak_price - pos.entry_price) / pos.entry_price
    return peak_gain >= cfg.trail_activate_gain_pct


def _active_hard_stop(pos: Position, cfg: FunnelConfig, now_ms: int) -> Decimal:
    """Tighter stop during the first minutes, until the trail has armed."""
    if _in_fast_window(pos, cfg, now_ms) and not _trail_armed(pos, cfg):
        return cfg.fast_rug_hard_stop_pct
    return cfg.hard_stop_pct


def _past_hard_stop(pos: Position, cfg: FunnelConfig, mid: Decimal, now_ms: int) -> bool:
    if pos.entry_price <= 0:
        return False
    gain = (mid - pos.entry_price) / pos.entry_price
    return gain <= _active_hard_stop(pos, cfg, now_ms)


def _velocity_stop(pos: Position, cfg: FunnelConfig, mid: Decimal, now_ms: int) -> bool:
    """A fast drop from the previous fresh price, before the trail arms."""
    if not _in_fast_window(pos, cfg, now_ms) or _trail_armed(pos, cfg):
        return False
    age = _sample_age_ms(pos, now_ms)
    if age <= 0 or age > cfg.liquidity_velocity_window_ms:
        return False
    prev = pos.last_price if pos.last_price > 0 else pos.entry_price
    if prev <= 0:
        return False
    return (mid - prev) / prev <= -cfg.price_velocity_pct


def _liquidity_down(pos: Position, mark: Mark, cfg: FunnelConfig, now_ms: int) -> bool:
    observed = mark.liquidity_usd
    if observed is None or pos.entry_liquidity_usd <= 0:
        return False
    return (
        _liquidity_level(pos, observed, cfg, now_ms)
        or _liquidity_velocity(pos, observed, cfg, now_ms)
        or _quote_drain(pos, mark, cfg)
    )


def _liquidity_level(pos: Position, observed: Decimal, cfg: FunnelConfig, now_ms: int) -> bool:
    if observed <= 0:
        return True
    drop = cfg.liquidity_drop_pct
    if _in_fast_window(pos, cfg, now_ms):
        drop = cfg.fast_rug_liquidity_drop_pct
    floor = pos.entry_liquidity_usd * (Decimal(1) - drop)
    return observed < floor


def _liquidity_velocity(pos: Position, observed: Decimal, cfg: FunnelConfig, now_ms: int) -> bool:
    """A sharp drop from the previous liquidity sample, at any hold age."""
    age = _sample_age_ms(pos, now_ms)
    if age <= 0 or age > cfg.liquidity_velocity_window_ms:
        return False
    prev = pos.last_liquidity_usd if pos.last_liquidity_usd > 0 else pos.entry_liquidity_usd
    if prev <= 0:
        return False
    return observed < prev * (Decimal(1) - cfg.liquidity_velocity_pct)


def _quote_drain(pos: Position, mark: Mark, cfg: FunnelConfig) -> bool:
    """SOL reserve pulled versus the reserve captured at entry. Not an entry gate."""
    observed = mark.quote_reserve_sol
    if observed is None or pos.entry_quote_reserve_sol <= 0:
        return False
    floor = pos.entry_quote_reserve_sol * (Decimal(1) - cfg.quote_drain_pct)
    return observed < floor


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
