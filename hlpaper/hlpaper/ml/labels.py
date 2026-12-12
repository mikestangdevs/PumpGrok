"""Triple barrier matched to the paper stop, trail, and max-hold.

The path is the bars after the signal bar. The stop in force at the start of a
bar is the one that can exit that bar. The trail updates after the bar, so the
same high cannot both arm the trail and stop the trade out.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..decimals import ZERO

HOUR_MS = 3_600_000


@dataclass(frozen=True)
class BarrierSpec:
    stop_atr: Decimal
    trail_atr: Decimal
    trail_arm_atr: Decimal
    max_hold_bars: int
    taker_rate: Decimal


@dataclass(frozen=True)
class Outcome:
    net_return: Decimal
    label: int
    barrier: str
    held: int
    exit_px: Decimal


def barrier_outcome(
    side: int,
    entry: Decimal,
    atr: Decimal,
    bars: tuple[tuple[Decimal, Decimal, Decimal], ...],
    rates: tuple[Decimal, ...],
    spec: BarrierSpec,
) -> Outcome | None:
    """`bars` are `(high, low, close)` after entry. `rates` are hourly funding."""
    if side not in (1, -1) or entry <= 0 or atr <= 0 or spec.max_hold_bars < 1:
        return None
    window = bars[: spec.max_hold_bars]
    if not window:
        return None
    initial = entry - Decimal(side) * atr * spec.stop_atr
    if initial <= 0:
        return None
    stop = initial
    extreme = entry
    armed = spec.trail_arm_atr <= 0
    exit_px = window[-1][2]
    reason = "vertical"
    held = 0
    for high, low, close in window:
        held += 1
        exit_px = close
        if _through_stop(side, low, high, stop):
            exit_px = stop
            reason = "stop" if stop == initial else "trail"
            break
        extreme, armed, stop = _trail(side, high, low, entry, extreme, armed, stop, atr, spec)
    net = _net(side, entry, exit_px, rates[:held], spec.taker_rate)
    label = 1 if net > 0 else 0
    return Outcome(net, label, reason, held, exit_px)


def _net(
    side: int,
    entry: Decimal,
    exit_px: Decimal,
    rates: tuple[Decimal, ...],
    taker_rate: Decimal,
) -> Decimal:
    price = Decimal(side) * (exit_px - entry) / entry
    funding = sum((Decimal(side) * rate for rate in rates), ZERO)
    return price - taker_rate * 2 - funding


def _through_stop(side: int, low: Decimal, high: Decimal, stop: Decimal) -> bool:
    if side == 1:
        return low <= stop
    return high >= stop


def _trail(
    side: int,
    high: Decimal,
    low: Decimal,
    entry: Decimal,
    extreme: Decimal,
    armed: bool,
    stop: Decimal,
    atr: Decimal,
    spec: BarrierSpec,
) -> tuple[Decimal, bool, Decimal]:
    if side == 1:
        extreme = max(extreme, high)
        favor = extreme - entry
        if favor >= atr * spec.trail_arm_atr:
            armed = True
        if armed:
            candidate = extreme - atr * spec.trail_atr
            if candidate > stop:
                stop = candidate
        return extreme, armed, stop
    extreme = min(extreme, low)
    favor = entry - extreme
    if favor >= atr * spec.trail_arm_atr:
        armed = True
    if armed:
        candidate = extreme + atr * spec.trail_atr
        if candidate < stop:
            stop = candidate
    return extreme, armed, stop
