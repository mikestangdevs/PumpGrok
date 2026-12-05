"""Optional closed-question judge. Off by default. Never sizes a ticket.

Questions are fixed: organic, late, exit_risk, and take. Each answer is a
probability from 0 to 1. A weekly calibration table compares those
probabilities with later paper outcomes. This module does not call a model.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

__all__ = [
    "JudgeView",
    "PaperJudge",
    "current_judge",
    "install_judge",
    "note_judgement",
]

_RUG_EXITS = frozenset(
    {
        "hard_stop",
        "hard_stop_stale_mark",
        "liquidity_drop",
        "liquidity_drop_stale_mark",
        "dev_sell",
        "dev_sell_stale_mark",
        "rugged",
        "rugged_stale_mark",
    }
)


@dataclass(frozen=True)
class JudgeView:
    """Four probabilities. Values outside 0..1 are rejected by the logger."""

    organic: Decimal
    late: Decimal
    exit_risk: Decimal
    take: Decimal


class PaperJudge:
    """Queue of assessments. ``assess`` pops one for a mint that passed the gates."""

    def __init__(self) -> None:
        self._queue: list[tuple[str, JudgeView]] = []

    def submit(self, mint: str, view: JudgeView) -> None:
        token = _label(mint, 64)
        if token and _in_unit(view):
            self._queue.append((token, view))

    def assess(self, mint: str) -> JudgeView | None:
        for index, (token, view) in enumerate(self._queue):
            if token == mint:
                del self._queue[index]
                return view
        return None


_installed: dict[str, PaperJudge] = {"judge": PaperJudge()}


def install_judge(judge: PaperJudge) -> None:
    """Replace the process-wide judge. The session reads it when enabled."""
    _installed["judge"] = judge


def current_judge() -> PaperJudge:
    """The judge consulted only after the code gates pass, and only if enabled."""
    return _installed["judge"]


def note_judgement(
    mint: str,
    *,
    organic: Decimal,
    late: Decimal,
    exit_risk: Decimal,
    take: Decimal,
) -> None:
    """Queue one assessment. The session logs it only for a gated pass."""
    current_judge().submit(
        mint,
        JudgeView(organic=organic, late=late, exit_risk=exit_risk, take=take),
    )


def realized_flags(pnl: Decimal, reason: str) -> tuple[int, int, int, int]:
    """Realized take, exit_risk, late, organic. 1 means the outcome happened."""
    take_hit = 1 if pnl > 0 else 0
    exit_hit = 1 if reason in _RUG_EXITS else 0
    late_hit = 1 if pnl < 0 else 0
    organic_hit = 0 if exit_hit else 1
    return take_hit, exit_hit, late_hit, organic_hit


def _in_unit(view: JudgeView) -> bool:
    return all(
        Decimal(0) <= value <= Decimal(1)
        for value in (
            view.organic,
            view.late,
            view.exit_risk,
            view.take,
        )
    )


def _label(value: str, limit: int) -> str:
    cleaned = "".join(char if 32 <= ord(char) < 127 else "" for char in value)
    return " ".join(cleaned.split())[:limit]
