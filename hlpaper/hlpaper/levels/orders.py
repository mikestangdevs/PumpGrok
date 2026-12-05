"""Optional stop and target placement. Off unless levels.use_for_orders is set."""

from __future__ import annotations

from decimal import Decimal

from ..config import Settings
from ..decimals import floor_size
from ..models import Plan, Tier
from ..sizing import build_plan
from .types import KeyLevel


def stop_and_target(
    *,
    enabled: bool,
    side: int,
    entry: Decimal,
    atr_stop: Decimal,
    levels: tuple[KeyLevel, ...],
    buffer: Decimal,
) -> tuple[Decimal, Decimal | None]:
    """Return `(stop, target)`. Disabled calls return the ATR stop and no target.

    A long stop is placed below the nearest support, not on it. A short stop
    is placed above the nearest resistance. The ATR stop is kept when it is
    already beyond that level.
    """
    if not enabled or buffer <= 0 or side not in (1, -1):
        return atr_stop, None
    if side == 1:
        return _long(entry, atr_stop, levels, buffer)
    return _short(entry, atr_stop, levels, buffer)


def adjusted_plan(
    plan: Plan,
    *,
    side: int,
    levels: tuple[KeyLevel, ...],
    buffer: Decimal,
    sz_decimals: int,
    leverage: int,
    tiers: tuple[Tier, ...],
    cash: Decimal,
    cfg: Settings,
) -> tuple[Plan | None, Decimal | None, str]:
    """Resize a plan when the stop must sit beyond a key level."""
    new_stop, target = stop_and_target(
        enabled=True,
        side=side,
        entry=plan.vwap,
        atr_stop=plan.stop,
        levels=levels,
        buffer=buffer,
    )
    if new_stop == plan.stop:
        return plan, target, "open"
    old = abs(plan.vwap - plan.stop)
    dist = abs(plan.vwap - new_stop)
    if old <= 0 or dist <= 0:
        return None, None, "level_stop"
    qty = floor_size(plan.qty * old / dist, sz_decimals)
    if qty <= 0:
        return None, None, "level_stop"
    built, why = build_plan(side, plan.vwap, qty, new_stop, leverage, tiers, cash, cfg)
    return built, target, why


def _long(
    entry: Decimal,
    atr_stop: Decimal,
    levels: tuple[KeyLevel, ...],
    buffer: Decimal,
) -> tuple[Decimal, Decimal | None]:
    supports = [level.price for level in levels if level.price < entry]
    targets = [level.price for level in levels if level.price > entry]
    target = min(targets) if targets else None
    if not supports:
        return atr_stop, target
    beyond = max(supports) - buffer
    if beyond <= 0:
        return atr_stop, target
    if atr_stop > beyond:
        return beyond, target
    return atr_stop, target


def _short(
    entry: Decimal,
    atr_stop: Decimal,
    levels: tuple[KeyLevel, ...],
    buffer: Decimal,
) -> tuple[Decimal, Decimal | None]:
    resistances = [level.price for level in levels if level.price > entry]
    targets = [level.price for level in levels if level.price < entry]
    target = max(targets) if targets else None
    if not resistances:
        return atr_stop, target
    beyond = min(resistances) + buffer
    if atr_stop < beyond:
        return beyond, target
    return atr_stop, target
