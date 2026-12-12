"""Size one variant from stop distance, then apply the liquidation-distance rule."""

from __future__ import annotations

from decimal import Decimal

from .book import walk_book
from .config import Settings
from .decimals import ZERO, floor_size
from .margin import liquidation_price, maintenance_required, tier_max_leverage
from .models import Level, Plan, Tier


def _sized_qty(
    equity: Decimal,
    cash: Decimal,
    atr_value: Decimal,
    sz_decimals: int,
    levels: tuple[Level, ...],
    cfg: Settings,
    stop_atr_multiple: Decimal | None = None,
) -> tuple[Decimal, Decimal] | str:
    if atr_value <= 0 or equity <= 0 or cash <= 0:
        return "no_risk_budget"
    multiple = cfg.stop_atr_multiple if stop_atr_multiple is None else stop_atr_multiple
    stop_dist = atr_value * multiple
    if stop_dist <= 0:
        return "stop_distance"
    qty = floor_size(equity * cfg.risk_per_trade / stop_dist, sz_decimals)
    if qty <= 0:
        return "size_below_increment"
    if not levels:
        return "empty_book"
    return qty, stop_dist


def _stop(side: int, vwap: Decimal, stop_dist: Decimal) -> Decimal | None:
    stop = vwap - Decimal(side) * stop_dist
    if stop <= 0:
        return None
    return stop


def liq_far_enough(
    side: int,
    entry: Decimal,
    stop: Decimal,
    liq: Decimal,
    multiple: Decimal,
) -> bool:
    stop_dist = abs(entry - stop)
    if stop_dist <= 0:
        return False
    if side == 1 and liq >= entry:
        return False
    if side == -1 and liq <= entry:
        return False
    if side == 1 and liq <= 0:
        return True
    return abs(entry - liq) >= multiple * stop_dist


def build_plan(
    side: int,
    vwap: Decimal,
    qty: Decimal,
    stop: Decimal,
    leverage: int,
    tiers: tuple[Tier, ...],
    cash: Decimal,
    cfg: Settings,
    fee_rate: Decimal | None = None,
) -> tuple[Plan | None, str]:
    notional = vwap * qty
    cap = tier_max_leverage(tiers, notional)
    if leverage > cap:
        return None, "leverage_above_asset_max"
    margin = notional / Decimal(leverage)
    rate = cfg.taker_rate if fee_rate is None else fee_rate
    fee = notional * rate
    if margin + fee > cash:
        return None, "margin_exceeds_cash"
    if margin <= ZERO:
        return None, "margin"
    liq = liquidation_price(side, vwap, qty, margin, tiers)
    if maintenance_required(vwap, qty, tiers) >= margin:
        return None, "margin_inside_maintenance"
    if not liq_far_enough(side, vwap, stop, liq, cfg.liq_distance_multiple):
        return None, "liq_distance"
    plan = Plan(
        qty=qty,
        vwap=vwap,
        stop=stop,
        liq=liq,
        margin=margin,
        fee=fee,
        notional=notional,
    )
    return plan, "open"


def plan_entry(
    *,
    side: int,
    equity: Decimal,
    cash: Decimal,
    atr_value: Decimal,
    tiers: tuple[Tier, ...],
    leverage: int,
    sz_decimals: int,
    levels: tuple[Level, ...],
    cfg: Settings,
    stop_atr_multiple: Decimal | None = None,
    fee_rate: Decimal | None = None,
) -> tuple[Plan | None, str]:
    """Return a book-priced plan, or `(None, reason)`.

    Quantity is `risk_per_trade * equity / stop_distance`, rounded down to the
    asset size increment. The fill is the book walk, not a mark. Liquidation
    price is computed from that fill, not from a later mark.
    """
    sized = _sized_qty(equity, cash, atr_value, sz_decimals, levels, cfg, stop_atr_multiple)
    if isinstance(sized, str):
        return None, sized
    qty, stop_dist = sized
    touch = levels[0].px
    walked = walk_book(
        levels,
        qty,
        touch,
        cfg.max_slippage_bps,
        cfg.min_fill_ratio,
        force=False,
    )
    if walked is None:
        return None, "book_depth"
    filled = floor_size(walked.qty, sz_decimals)
    if filled <= 0:
        return None, "size_below_increment"
    stop = _stop(side, walked.vwap, stop_dist)
    if stop is None:
        return None, "stop_non_positive"
    return build_plan(
        side, walked.vwap, filled, stop, leverage, tiers, cash, cfg, fee_rate=fee_rate
    )
