"""Conviction tiers and the per-hold open-notional cap.

Dollar amounts come from config. A position is open on ``[entry_ms, exit_ms)``,
so an exit at the same timestamp as a new entry releases its notional first.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CapSlot:
    msg_id: int
    entry_ms: int
    exit_ms: int
    alert_ts: str
    proposed_usd: float


@dataclass(frozen=True)
class CapResult:
    msg_id: int
    tier_notional: float
    skip_reason: str | None


def tier_usd(
    bucket: str,
    alert_count: int | None,
    stars: int | None,
    *,
    both_usd: float,
    single_usd: float,
    red_usd: float,
) -> float:
    """Notional for one qualifying alert before the cap."""
    count = alert_count or 0
    star = stars if stars is not None else -1
    if bucket == "fade_green":
        if count >= 3 and star == 10:
            return both_usd
        return single_usd
    if bucket == "cont_red":
        return red_usd
    return 0.0


def allocate_cap(slots: list[CapSlot], cap_usd: float) -> list[CapResult]:
    """Accept or skip each slot. A fill that would exceed ``cap_usd`` is ``cap``."""
    ordered = sorted(slots, key=lambda slot: (slot.entry_ms, slot.alert_ts, slot.msg_id))
    open_book: list[tuple[int, float]] = []
    results: list[CapResult] = []
    for slot in ordered:
        open_book = [(exit_ms, size) for exit_ms, size in open_book if exit_ms > slot.entry_ms]
        used = sum(size for _, size in open_book)
        if used + slot.proposed_usd > cap_usd:
            results.append(CapResult(slot.msg_id, 0.0, "cap"))
            continue
        results.append(CapResult(slot.msg_id, slot.proposed_usd, None))
        open_book.append((slot.exit_ms, slot.proposed_usd))
    return results
