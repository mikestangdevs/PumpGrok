"""Post-only entry at the touch. A fill requires a later trade through the limit.

The resting buy sits on the best bid and the resting sell on the best ask.
The same cycle that places the order cannot fill it. A later mark or touch
strictly through the limit is a maker fill. Anything short of that stays open
until the timeout.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .decimals import d
from .ledger import Ledger
from .models import Level, Plan

MAKER = "maker"
TAKER = "taker"
RESTING = "resting"
CANCELLED = "cancelled"


@dataclass
class RestingOrder:
    row_id: int
    variant: int
    coin: str
    side: int
    limit_px: Decimal
    qty: Decimal
    stop: Decimal
    liq: Decimal
    margin: Decimal
    fee: Decimal
    notional: Decimal
    placed_ms: int
    cycles_waited: int


def touch_limit(side: int, bids: tuple[Level, ...], asks: tuple[Level, ...]) -> Decimal | None:
    """Best bid for a buy, best ask for a sell."""
    if side == 1:
        return bids[0].px if bids else None
    if side == -1:
        return asks[0].px if asks else None
    return None


def traded_through(
    side: int,
    limit_px: Decimal,
    mark: Decimal,
    best_bid: Decimal,
    best_ask: Decimal,
) -> bool:
    """True only when a later observed price trades strictly through the limit."""
    if limit_px <= 0:
        return False
    if side == 1:
        return mark < limit_px or best_bid < limit_px
    if side == -1:
        return mark > limit_px or best_ask > limit_px
    return False


def order_plan(order: RestingOrder) -> Plan:
    return Plan(
        qty=order.qty,
        vwap=order.limit_px,
        stop=order.stop,
        liq=order.liq,
        margin=order.margin,
        fee=order.fee,
        notional=order.notional,
    )


def load_resting(ledger: Ledger) -> dict[tuple[int, str], RestingOrder]:
    rows = ledger.query("SELECT * FROM resting_orders WHERE status = ?", (RESTING,))
    found: dict[tuple[int, str], RestingOrder] = {}
    for row in rows:
        side = 1 if row["side"] == "long" else -1
        order = RestingOrder(
            row_id=int(row["id"]),
            variant=int(row["variant"]),
            coin=str(row["coin"]),
            side=side,
            limit_px=d(row["limit_px"]),
            qty=d(row["qty"]),
            stop=d(row["stop_px"]),
            liq=d(row["liq_px"]),
            margin=d(row["margin"]),
            fee=d(row["fee"]),
            notional=d(row["notional"]),
            placed_ms=int(row["placed_ms"]),
            cycles_waited=int(row["cycles_waited"]),
        )
        found[(order.variant, order.coin)] = order
    return found
