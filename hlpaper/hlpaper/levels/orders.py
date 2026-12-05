"""Optional risk context. Levels never open a trade and never set a target.

`place_stop_beyond` may move an ATR stop past the nearest level. It does not
choose the side. `block_into_level` may skip an entry that is already into a
level. Both default off and require a new config_version.
"""

from __future__ import annotations

from decimal import Decimal

from ..config import Settings
from ..decimals import floor_size
from ..models import Plan, Tier
from ..sizing import build_plan
from .types import KeyLevel


def stop_beyond(
    *,
    enabled: bool,
    side: int,
    entry: Decimal,
    atr_stop: Decimal,
    levels: tuple[KeyLevel, ...],
    buffer: Decimal,
) -> Decimal:
    """Place the stop beyond the nearest level, or keep the ATR stop.

    A long stop is below support. A short stop is above resistance. The ATR
    stop is kept when it is already past that level.
    """
    if not enabled or buffer <= 0 or side not in (1, -1):
        return atr_stop
    if side == 1:
        return _long_stop(entry, atr_stop, levels, buffer)
    return _short_stop(entry, atr_stop, levels, buffer)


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
) -> tuple[Plan | None, str]:
    """Resize so a wider stop still risks the same fraction of equity."""
    new_stop = stop_beyond(
        enabled=True,
        side=side,
        entry=plan.vwap,
        atr_stop=plan.stop,
        levels=levels,
        buffer=buffer,
    )
    if new_stop == plan.stop:
        return plan, "open"
    old = abs(plan.vwap - plan.stop)
    dist = abs(plan.vwap - new_stop)
    if old <= 0 or dist <= 0:
        return None, "level_stop"
    qty = floor_size(plan.qty * old / dist, sz_decimals)
    if qty <= 0:
        return None, "level_stop"
    return build_plan(side, plan.vwap, qty, new_stop, leverage, tiers, cash, cfg)


def _long_stop(
    entry: Decimal,
    atr_stop: Decimal,
    levels: tuple[KeyLevel, ...],
    buffer: Decimal,
) -> Decimal:
    supports = [level.price for level in levels if level.price < entry]
    if not supports:
        return atr_stop
    beyond = max(supports) - buffer
    if beyond <= 0 or atr_stop <= beyond:
        return atr_stop
    return beyond


def _short_stop(
    entry: Decimal,
    atr_stop: Decimal,
    levels: tuple[KeyLevel, ...],
    buffer: Decimal,
) -> Decimal:
    resistances = [level.price for level in levels if level.price > entry]
    if not resistances:
        return atr_stop
    beyond = min(resistances) + buffer
    if atr_stop >= beyond:
        return atr_stop
    return beyond
