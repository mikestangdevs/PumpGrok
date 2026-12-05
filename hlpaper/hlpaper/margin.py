"""Isolated maintenance margin and liquidation price.

Rules, checked against the Hyperliquid docs on 2026-12-05:

- maintenance_margin_rate = 1 / (2 * tier max leverage)
- maintenance_deduction(0) = 0
- maintenance_deduction(n) = deduction(n-1)
  + lower_bound(n) * (rate(n) - rate(n-1))
- margin table ids below 50 are one tier whose max leverage is the id
- isolated liq_price = price - side * margin_available / size / (1 - l * side)
  with l = maintenance_margin_rate of the tier at the liquidation notional
  and margin_available = isolated_margin - maintenance_margin_required
  evaluated at the current price

https://hyperliquid.gitbook.io/hyperliquid-docs/trading/margin-tiers
https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations
"""

from __future__ import annotations

from decimal import Decimal

from .decimals import ONE, ZERO, d
from .models import Tier

_MAX_TIER_PASSES = 5


def maintenance_rate(max_leverage: int) -> Decimal:
    if max_leverage < 1:
        raise ValueError("max leverage must be at least 1")
    return ONE / (Decimal(2) * Decimal(max_leverage))


def sorted_tiers(tiers: tuple[Tier, ...]) -> tuple[Tier, ...]:
    ordered = tuple(sorted(tiers, key=lambda tier: tier.lower_bound))
    if not ordered:
        raise ValueError("margin tiers are empty")
    if any(tier.max_leverage < 1 for tier in ordered):
        raise ValueError("tier max leverage must be at least 1")
    return ordered


def deductions(tiers: tuple[Tier, ...]) -> tuple[Decimal, ...]:
    """Deduction per tier so maintenance is continuous across bounds."""
    ordered = sorted_tiers(tiers)
    out: list[Decimal] = []
    previous_rate = ZERO
    previous = ZERO
    for index, tier in enumerate(ordered):
        rate = maintenance_rate(tier.max_leverage)
        deduction = previous + tier.lower_bound * (rate - previous_rate)
        if index == 0:
            deduction = ZERO
        out.append(deduction)
        previous_rate = rate
        previous = deduction
    return tuple(out)


def tier_index(tiers: tuple[Tier, ...], notional: Decimal) -> int:
    ordered = sorted_tiers(tiers)
    chosen = 0
    for index, tier in enumerate(ordered):
        if notional >= tier.lower_bound:
            chosen = index
    return chosen


def tiers_from_asset(
    asset: dict[str, object], tables: dict[int, dict[str, object]]
) -> tuple[Tier, ...]:
    """Build tiers from meta. Ids under 50 are a single tier equal to the id."""
    raw_id = asset.get("marginTableId")
    table_id = int(str(raw_id)) if raw_id is not None else 0
    body = tables.get(table_id)
    raw_tiers = body.get("marginTiers") if isinstance(body, dict) else None
    if isinstance(raw_tiers, list) and raw_tiers:
        parsed = tuple(
            Tier(d(item["lowerBound"]), int(str(item["maxLeverage"])))
            for item in raw_tiers
            if isinstance(item, dict)
        )
        return sorted_tiers(parsed)
    if 0 < table_id < 50:
        return (Tier(ZERO, table_id),)
    return (Tier(ZERO, int(str(asset["maxLeverage"]))),)


def maintenance_required(price: Decimal, qty: Decimal, tiers: tuple[Tier, ...]) -> Decimal:
    notional = price * qty
    index = tier_index(tiers, notional)
    ordered = sorted_tiers(tiers)
    rate = maintenance_rate(ordered[index].max_leverage)
    deduction = deductions(ordered)[index]
    required = notional * rate - deduction
    return required if required > ZERO else ZERO


def liquidation_price(
    side: int,
    price: Decimal,
    qty: Decimal,
    isolated_margin: Decimal,
    tiers: tuple[Tier, ...],
) -> Decimal:
    """Isolated liquidation price. `side` is +1 long and -1 short."""
    if side not in (1, -1):
        raise ValueError("side")
    if price <= 0 or qty <= 0:
        raise ValueError("price and qty")
    ordered = sorted_tiers(tiers)
    ded_table = deductions(ordered)
    guess = price * qty
    liq = price
    for _ in range(_MAX_TIER_PASSES):
        index = tier_index(ordered, guess)
        rate = maintenance_rate(ordered[index].max_leverage)
        required = price * qty * rate - ded_table[index]
        available = isolated_margin - required
        denom = ONE - rate * Decimal(side)
        if denom == 0:
            return liq
        liq = price - Decimal(side) * available / qty / denom
        guess = abs(liq) * qty
    return liq


def tier_max_leverage(tiers: tuple[Tier, ...], notional: Decimal) -> int:
    ordered = sorted_tiers(tiers)
    return ordered[tier_index(ordered, notional)].max_leverage
