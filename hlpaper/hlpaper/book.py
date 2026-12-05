"""Walk l2 levels. The fill price is the size-weighted book price."""

from __future__ import annotations

from decimal import Decimal

from .decimals import ZERO
from .models import Level, Walk


def sort_bids(levels: tuple[Level, ...]) -> tuple[Level, ...]:
    return tuple(sorted(levels, key=lambda level: level.px, reverse=True))


def sort_asks(levels: tuple[Level, ...]) -> tuple[Level, ...]:
    return tuple(sorted(levels, key=lambda level: level.px))


def _within_slip(
    levels: tuple[Level, ...],
    touch: Decimal,
    max_slippage_bps: Decimal,
    force: bool,
) -> tuple[Level, ...]:
    if force or touch <= 0:
        return levels
    kept: list[Level] = []
    for level in levels:
        slip = abs(level.px - touch) / touch * Decimal(10000)
        if slip > max_slippage_bps:
            break
        kept.append(level)
    return tuple(kept)


def _consume(levels: tuple[Level, ...], qty: Decimal) -> tuple[Decimal, Decimal]:
    filled = ZERO
    cost = ZERO
    for level in levels:
        if filled >= qty:
            break
        take = min(level.sz, qty - filled)
        if take <= 0 or level.px <= 0:
            continue
        filled += take
        cost += take * level.px
    return filled, cost


def walk_book(
    levels: tuple[Level, ...],
    qty: Decimal,
    touch: Decimal,
    max_slippage_bps: Decimal,
    min_fill_ratio: Decimal,
    *,
    force: bool,
) -> Walk | None:
    """Consume `qty` from best to worse.

    Entries stop at `max_slippage_bps` and require `min_fill_ratio`.
    Stops, liquidations, and the kill switch pass `force` and price any
    remainder at the worst shown level. An empty book returns None.
    """
    if qty <= 0:
        return None
    usable = _within_slip(levels, touch, max_slippage_bps, force)
    filled, cost = _consume(usable, qty)
    remainder = qty - filled
    priced_at_worst = ZERO
    if remainder > 0 and force and usable:
        priced_at_worst = remainder
        cost += remainder * usable[-1].px
        filled = qty
    elif filled <= 0 or filled / qty < min_fill_ratio:
        return None
    if filled <= 0:
        return None
    return Walk(qty=filled, vwap=cost / filled, notional=cost, remainder=priced_at_worst)
