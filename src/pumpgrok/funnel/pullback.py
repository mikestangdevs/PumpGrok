"""Post-migration pullback watch for the S2 sleeve.

A mint that already passed the S0 gates is watched for up to 60 minutes. The
first dip of 25-40% off the post-migration high enters only when liquidity is
flat or higher than it was at that high.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

__all__ = ["PullbackView", "classify_pullback", "note_high"]

PULLBACK_MIN = Decimal("0.25")
PULLBACK_MAX = Decimal("0.40")
PULLBACK_WINDOW_S = 3600
_DRAIN = Decimal("0.70")


@dataclass(frozen=True)
class PullbackView:
    """One watch after this mark. ``action`` is watch, enter, too_deep, drain, or expired."""

    action: str
    high: Decimal
    liquidity_at_high: Decimal
    reason: str


def note_high(
    high: Decimal,
    liquidity_at_high: Decimal,
    price: Decimal,
    liquidity: Decimal | None,
) -> tuple[Decimal, Decimal]:
    """Raise the post-migration high when this print is a new high."""
    if price > high and price > 0:
        observed = liquidity if liquidity is not None and liquidity > 0 else liquidity_at_high
        return price, observed
    return high, liquidity_at_high


def classify_pullback(
    *,
    high: Decimal,
    price: Decimal | None,
    liquidity_at_high: Decimal,
    liquidity: Decimal | None,
    started_ms: int,
    now_ms: int,
    window_s: int = PULLBACK_WINDOW_S,
    low: Decimal = PULLBACK_MIN,
    high_band: Decimal = PULLBACK_MAX,
) -> PullbackView:
    """Decide whether the watch enters, expires, or keeps waiting."""
    if now_ms >= started_ms + window_s * 1000:
        return PullbackView("expired", high, liquidity_at_high, "window")
    if price is None or price <= 0 or high <= 0:
        return PullbackView("watch", high, liquidity_at_high, "blind")
    raised, liq_high = note_high(high, liquidity_at_high, price, liquidity)
    if liquidity is not None and liq_high > 0 and liquidity < liq_high * _DRAIN:
        return PullbackView("drain", raised, liq_high, "liquidity_drain")
    drop = (raised - price) / raised
    if drop > high_band:
        return PullbackView("too_deep", raised, liq_high, "pullback_too_deep")
    liquid_ok = liquidity is not None and liq_high > 0 and liquidity >= liq_high
    if drop >= low and liquid_ok:
        return PullbackView("enter", raised, liq_high, "pullback")
    return PullbackView("watch", raised, liq_high, "waiting")
