"""Replay the S1 exit ladder over stored marks and compare it with S0.

The baseline position is not rewritten. The simulation starts from the same
entry fill and walks ``position_marks``, falling back to ``forward_marks``
when a position has no mark path.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.cycle import apply_exit, unrealized_pnl
from pumpgrok.funnel.exits import note_fresh_mark
from pumpgrok.funnel.exits_s1 import plan_s1_exit
from pumpgrok.funnel.lab import concentration
from pumpgrok.funnel.models import Mark, Position

__all__ = ["BookStats", "ReplayRow", "book_stats", "render_comparison", "simulate_s1"]

_S1_VERSION = "2026-12-12-s1-exits-v2"


@dataclass(frozen=True)
class BookStats:
    """Closed-trade summary for one sleeve on one replay set."""

    n: int
    realized: Decimal
    expectancy: Decimal | None
    expectancy_without_top3: Decimal | None
    max_drawdown_usd: Decimal | None
    win_rate: Decimal | None


@dataclass(frozen=True)
class ReplayRow:
    """One position, actual S0 pnl against the S1 counterfactual."""

    position_id: str
    mint: str
    s0_pnl: Decimal
    s1_pnl: Decimal
    marks: int


def simulate_s1(
    pos: Position,
    marks: list[tuple[int, Decimal]],
    cfg: FunnelConfig,
    *,
    liquidity: Decimal | None = None,
) -> Decimal:
    """Realized pnl if this entry had been managed with the S1 ladder."""
    sim = replace(
        pos,
        status="open",
        closed_ts="",
        tokens_remaining=pos.tokens_original,
        cost_usd_remaining=pos.cost_usd_original,
        realized_pnl_usd=Decimal(0),
        last_price=pos.entry_price,
        peak_price=pos.entry_price,
        last_reason="replay",
        config_version=_S1_VERSION,
        sample_ms=pos.opened_ms,
    )
    for poll_ms, price in marks:
        if price <= 0:
            continue
        mark = Mark(price, liquidity, None, False)
        order = plan_s1_exit(sim, mark, cfg, poll_ms, kill=False)
        note_fresh_mark(sim, mark, poll_ms)
        if order is None:
            continue
        apply_exit(sim, order, cfg, ts="", epoch_ms=poll_ms)
        if sim.status == "closed":
            break
    if sim.status != "closed":
        sim.realized_pnl_usd += unrealized_pnl(sim, cfg)
    return sim.realized_pnl_usd


def book_stats(pnls: list[Decimal], equity: Decimal) -> BookStats:
    """Expectancy, win rate, and dollar drawdown on a $1,000-style paper book."""
    if not pnls:
        return BookStats(0, Decimal(0), None, None, None, None)
    stats = concentration(pnls)
    expectancy = stats["expectancy"]
    without = stats["without_best_3"]
    wins = sum(1 for item in pnls if item > 0)
    return BookStats(
        n=len(pnls),
        realized=sum(pnls, start=Decimal(0)),
        expectancy=expectancy if isinstance(expectancy, Decimal) else None,
        expectancy_without_top3=without if isinstance(without, Decimal) else None,
        max_drawdown_usd=_max_dd(pnls, equity),
        win_rate=Decimal(wins) / Decimal(len(pnls)),
    )


def render_comparison(rows: list[ReplayRow], *, equity: Decimal) -> str:
    """ASCII S1-versus-S0 block for the replay CLI and the tests."""
    s0 = book_stats([row.s0_pnl for row in rows], equity)
    s1 = book_stats([row.s1_pnl for row in rows], equity)
    lines = [
        "S1 exit replay",
        f"positions: {len(rows)}",
        _block("S0", s0),
        _block("S1", s1),
    ]
    return "\n".join(lines) + "\n"


def _block(label: str, stats: BookStats) -> str:
    return " ".join(
        (
            f"{label}",
            f"n={stats.n}",
            f"realized={_fmt(stats.realized)}",
            f"expectancy={_fmt_opt(stats.expectancy)}",
            f"expectancy_without_top3={_fmt_opt(stats.expectancy_without_top3)}",
            f"max_dd_usd={_fmt_opt(stats.max_drawdown_usd)}",
            f"win_rate={_fmt_opt(stats.win_rate)}",
        )
    )


def _max_dd(pnls: list[Decimal], equity: Decimal) -> Decimal:
    cursor = equity
    peak = equity
    worst = Decimal(0)
    for pnl in pnls:
        cursor += pnl
        peak = max(peak, cursor)
        worst = max(worst, peak - cursor)
    return worst


def _fmt(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.00000001")), "f")


def _fmt_opt(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return _fmt(value)
