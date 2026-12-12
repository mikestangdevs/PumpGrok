"""S4 and S5 scaffolds. Both stay off until S3 has a calibrated sample.

S4 would enter with the S2 pullback and the S1 ladder only after organic
caller breadth, a shadow judge take at or above the cutoff, and a budget
check for a Grok x_search on the finalist. The search itself is not sent.

S5 would add a tiebreak from the best forward return already stored on
``signal_calls``. It does not change the S0 rank while the sleeve is off.
"""

from __future__ import annotations

import os
from decimal import Decimal

__all__ = ["ct_gate_allows", "smart_tiebreak", "x_search_status"]


def ct_gate_allows(
    *,
    enabled: bool,
    caller_count: int,
    judge_take: Decimal | None,
    cutoff: Decimal,
    breadth_min: int,
) -> bool:
    """True only when the sleeve is on and both CT checks pass."""
    if not enabled or caller_count < breadth_min:
        return False
    return judge_take is not None and judge_take >= cutoff


def x_search_status(*, enabled: bool) -> str:
    """Report whether a finalist x_search could be spent. Never calls the network.

    ``PUMPGROK_GROK__API_KEY`` is read and not logged. A ready sleeve still
    returns ``ready_not_sent`` until a later phase performs the search.
    """
    if not enabled:
        return "disabled"
    if not os.environ.get("PUMPGROK_GROK__API_KEY", "").strip():
        return "no_key"
    return "ready_not_sent"


def smart_tiebreak(
    means: tuple[Decimal | None, ...],
    *,
    enabled: bool,
    cap: Decimal,
) -> Decimal:
    """Weight from the best positive forward return. Zero while the sleeve is off."""
    if not enabled:
        return Decimal(0)
    positive = [item for item in means if item is not None and item > 0]
    if not positive:
        return Decimal(0)
    best = max(positive)
    if best > cap:
        return cap
    return best
