"""Replay S0 and S1 exits over stored position marks.

The baseline position is not rewritten. The simulation starts from the same
entry fill and walks ``position_marks`` only. Coarse ``forward_marks`` (1h,
3h, 6h, 24h lab horizons) are not a price path. Each mark carries the
position's entry liquidity when the entry recorded one, and ``sample_ms``
advances the way the live cycle does, so a fresh intact pool fills a stop at
the protective mid and the velocity stop can see gaps after the first two
minutes.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pumpgrok.funnel.config import FunnelConfig, FunnelConfigError, load_funnel_config
from pumpgrok.funnel.cycle import _remember_sample, apply_exit, unrealized_pnl
from pumpgrok.funnel.exits import note_fresh_mark, plan_exit
from pumpgrok.funnel.exits_s1 import plan_s1_exit
from pumpgrok.funnel.lab import concentration
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import ExitOrder, Mark, Position

__all__ = [
    "BookStats",
    "ReplayRow",
    "book_stats",
    "compare_position",
    "render_comparison",
    "render_ledger",
    "run_replay",
    "simulate_s1",
]

_S1_VERSION = "2026-12-12-s1-exits-v2"
_Kind = Literal["s0", "s1"]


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
    """One position: actual S0 pnl, the S0 harness, and the S1 counterfactual.

    ``end_of_marks`` is true when ``position_marks`` ran out while the S1
    position was still open (the live path stops recording at the S0 close).
    """

    position_id: str
    mint: str
    s0_pnl: Decimal
    s1_pnl: Decimal
    marks: int
    s0_replayed_pnl: Decimal | None = None
    end_of_marks: bool = False


@dataclass(frozen=True)
class _Walk:
    pnl: Decimal
    closed_on_marks: bool


def simulate_s1(
    pos: Position,
    marks: list[tuple[int, Decimal]],
    cfg: FunnelConfig,
    *,
    liquidity: Decimal | None = None,
) -> Decimal:
    """Realized pnl if this entry had been managed with the S1 ladder."""
    return _walk(pos, marks, cfg, kind="s1", liquidity=liquidity).pnl


def compare_position(
    pos: Position,
    marks: list[tuple[int, Decimal]],
    cfg: FunnelConfig,
) -> ReplayRow:
    """Run S0 ``plan_exit`` and the S1 ladder on one shared mark path."""
    s0 = _walk(pos, marks, cfg, kind="s0", liquidity=None)
    s1 = _walk(pos, marks, cfg, kind="s1", liquidity=None)
    return ReplayRow(
        pos.position_id,
        pos.mint,
        pos.realized_pnl_usd,
        s1.pnl,
        len(marks),
        s0_replayed_pnl=s0.pnl,
        end_of_marks=not s1.closed_on_marks,
    )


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


def render_comparison(
    rows: list[ReplayRow],
    *,
    equity: Decimal,
    skipped_no_position_marks: int = 0,
) -> str:
    """ASCII block: actual S0, harness S0, and harness S1."""
    s0 = book_stats([row.s0_pnl for row in rows], equity)
    s0_replayed = book_stats([_replayed_pnl(row) for row in rows], equity)
    s1 = book_stats([row.s1_pnl for row in rows], equity)
    ended = sum(1 for row in rows if row.end_of_marks)
    lines = [
        "S1 exit replay",
        f"positions: {len(rows)}",
        f"skipped_no_position_marks={skipped_no_position_marks}",
        f"end_of_marks={ended}",
        _block("S0_actual", s0),
        _block("S0_replayed", s0_replayed),
        _block("S1_replayed", s1),
    ]
    return "\n".join(lines) + "\n"


def render_ledger(path: Path, cfg: FunnelConfig, *, include_legacy: bool = False) -> str:
    """Replay closed rows on ``config_version``, or on ``count_versions`` when asked.

    The default passes ``count_versions=()`` so legacy paper versions stay out
    of the comparison. ``include_legacy`` opts into ``cfg.count_versions``.
    """
    versions = cfg.count_versions if include_legacy else ()
    ledger = Ledger.read(path, config_version=cfg.config_version, count_versions=versions)
    rows: list[ReplayRow] = []
    skipped = 0
    try:
        for pos in ledger.closed_positions():
            marks = ledger.position_mark_path(pos.position_id)
            if not marks:
                skipped += 1
                continue
            rows.append(compare_position(pos, marks, cfg))
    finally:
        ledger.close()
    return render_comparison(rows, equity=cfg.paper_equity_usd, skipped_no_position_marks=skipped)


def run_replay(argv: list[str] | None = None) -> tuple[int, str]:
    """Parse the replay CLI. The caller prints the text. Exit 2 is a config error."""
    parser = argparse.ArgumentParser(description="Replay S1 exits against S0 marks")
    parser.add_argument("--ledger", default="var/paper_funnel.sqlite")
    parser.add_argument("--config", default=None)
    parser.add_argument(
        "--include-legacy",
        action="store_true",
        help="Count cfg.count_versions. The default counts only cfg.config_version.",
    )
    args = parser.parse_args(argv)
    try:
        cfg = load_funnel_config(args.config)
    except FunnelConfigError as exc:
        return 2, f"config error: {exc}\n"
    path = Path(args.ledger)
    if not path.is_file():
        return 0, f"paper funnel ledger: no file yet at {path}\n"
    text = render_ledger(path, cfg, include_legacy=bool(args.include_legacy))
    return 0, text


def _walk(
    pos: Position,
    marks: list[tuple[int, Decimal]],
    cfg: FunnelConfig,
    *,
    kind: _Kind,
    liquidity: Decimal | None,
) -> _Walk:
    version = pos.config_version if kind == "s0" else _S1_VERSION
    sim = _open_from_entry(pos, version)
    depth = _depth(pos, liquidity)
    for poll_ms, price in marks:
        priced = price if price > 0 else None
        mark = Mark(priced, depth, None, False)
        order = _choose(kind, sim, mark, cfg, poll_ms) if priced is not None else None
        note_fresh_mark(sim, mark, poll_ms)
        _remember_sample(sim, mark, poll_ms)
        if order is None:
            continue
        apply_exit(sim, order, cfg, ts="", epoch_ms=poll_ms)
        if sim.status == "closed":
            return _Walk(sim.realized_pnl_usd, True)
    if sim.status != "closed":
        sim.realized_pnl_usd += unrealized_pnl(sim, cfg)
    return _Walk(sim.realized_pnl_usd, False)


def _choose(
    kind: _Kind,
    pos: Position,
    mark: Mark,
    cfg: FunnelConfig,
    poll_ms: int,
) -> ExitOrder | None:
    if kind == "s0":
        return plan_exit(pos, mark, cfg, poll_ms, kill=False)
    return plan_s1_exit(pos, mark, cfg, poll_ms, kill=False)


def _open_from_entry(pos: Position, version: str) -> Position:
    """Same entry fill, with the sample clock back at the open."""
    depth = pos.entry_liquidity_usd if pos.entry_liquidity_usd > 0 else Decimal(0)
    return replace(
        pos,
        status="open",
        closed_ts="",
        tokens_remaining=pos.tokens_original,
        cost_usd_remaining=pos.cost_usd_original,
        realized_pnl_usd=Decimal(0),
        last_price=pos.entry_price,
        peak_price=pos.entry_price,
        last_reason="replay",
        config_version=version,
        sample_ms=pos.opened_ms,
        last_liquidity_usd=depth,
        last_quote_reserve_sol=pos.entry_quote_reserve_sol,
    )


def _depth(pos: Position, liquidity: Decimal | None) -> Decimal | None:
    """Caller override, otherwise the entry pool. A missing entry stays unset."""
    if liquidity is not None:
        return liquidity
    if pos.entry_liquidity_usd > 0:
        return pos.entry_liquidity_usd
    return None


def _replayed_pnl(row: ReplayRow) -> Decimal:
    if row.s0_replayed_pnl is None:
        return row.s0_pnl
    return row.s0_replayed_pnl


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
