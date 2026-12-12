"""Per-sleeve promotion bar for ``pumpgrok paper report``.

A sleeve is eligible when it has at least 14 days and 100 closes, expectancy
above zero with and without the top 3 trades, realized max drawdown under
$150 on the $1,000 paper book, and a better expectancy than S0 on the same
close window.

The s0 line counts only ``cfg.config_version``. The headline go-live clock in
``report.py`` still pools ``cfg.count_versions``.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.lab import concentration
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Position
from pumpgrok.quant.formulas import cvar, deflated_sharpe, probabilistic_sharpe, sortino

__all__ = ["Promotion", "promotion_for", "sleeve_report"]

MIN_DAYS = 14
MIN_CLOSES = 100
MAX_DD_USD = Decimal("150")
_TRIALS = 6


@dataclass(frozen=True)
class Promotion:
    """One sleeve against the bar. ``reasons`` lists the checks that failed."""

    days: int
    closes: int
    expectancy: Decimal | None
    expectancy_without_top3: Decimal | None
    max_dd_usd: Decimal | None
    beats_baseline: bool
    eligible: bool
    reasons: tuple[str, ...]
    psr: float | None
    dsr: float | None
    cvar_5: float | None
    sortino: float | None


def sleeve_report(cfg: FunnelConfig) -> list[str]:
    """ASCII block. The s0 line counts only ``cfg.config_version``."""
    if not cfg.ledger_path.is_file():
        return []
    lines = ["sleeves:", "  live_trading: off"]
    baseline = _closed(cfg.ledger_path, cfg.config_version, ())
    lines.append(
        _one(
            cfg,
            "s0",
            cfg.config_version,
            baseline,
            baseline,
            control=True,
            versions=(),
        )
    )
    for sleeve in cfg.sleeves:
        closed = _closed(cfg.ledger_path, sleeve.config_version, ())
        lines.append(_one(cfg, sleeve.sleeve_id, sleeve.config_version, closed, baseline))
        state = "on" if sleeve.enabled else "off"
        lines.append(f"    {sleeve.sleeve_id} entry={sleeve.entry} exits={sleeve.exits} {state}")
    return lines


def promotion_for(
    closed: list[Position],
    baseline: list[Position],
    *,
    equity: Decimal,
    days: int,
    ticket: Decimal,
    control: bool = False,
) -> Promotion:
    """Score one sleeve. The baseline list is S0 closes inside the same window."""
    window = _window(closed)
    scoped_base = [pos for pos in baseline if window[0] <= (pos.closed_ts or "") <= window[1]]
    pnls = [pos.realized_pnl_usd for pos in closed]
    base_pnls = [pos.realized_pnl_usd for pos in scoped_base]
    stats = concentration(pnls)
    expectancy = _dec(stats.get("expectancy"))
    without = _dec(stats.get("without_best_3"))
    drawdown = _max_dd(pnls, equity) if pnls else None
    beats = _beats(expectancy, base_pnls)
    reasons = _reasons(
        days,
        len(closed),
        expectancy,
        without,
        drawdown,
        beats=beats,
        has_baseline=bool(base_pnls),
        control=control,
    )
    returns = _returns(pnls, ticket)
    return Promotion(
        days=days,
        closes=len(closed),
        expectancy=expectancy,
        expectancy_without_top3=without,
        max_dd_usd=drawdown,
        beats_baseline=beats,
        eligible=not reasons,
        reasons=tuple(reasons),
        psr=probabilistic_sharpe(returns) if len(returns) >= 2 else None,
        dsr=deflated_sharpe(returns, n_trials=_TRIALS) if len(returns) >= 2 else None,
        cvar_5=cvar(returns) if returns else None,
        sortino=sortino(returns) if len(returns) >= 2 else None,
    )


def _one(
    cfg: FunnelConfig,
    sleeve_id: str,
    version: str,
    closed: list[Position],
    baseline: list[Position],
    *,
    control: bool = False,
    versions: tuple[str, ...] = (),
) -> str:
    days = _days(cfg.ledger_path, version, versions)
    bar = promotion_for(
        closed,
        baseline,
        equity=cfg.paper_equity_usd,
        days=days,
        ticket=cfg.ticket_usd,
        control=control,
    )
    state = "eligible" if bar.eligible else "ineligible"
    failed = ",".join(bar.reasons) if bar.reasons else "-"
    return (
        f"  {sleeve_id} {version} closed={bar.closes} days={bar.days} "
        f"expectancy={_money(bar.expectancy)} "
        f"without_top3={_money(bar.expectancy_without_top3)} "
        f"max_dd_usd={_money(bar.max_dd_usd)} "
        f"psr={_num(bar.psr)} dsr={_num(bar.dsr)} "
        f"cvar5={_num(bar.cvar_5)} sortino={_num(bar.sortino)} "
        f"promotion={state} failed={failed}"
    )


def _reasons(
    days: int,
    closes: int,
    expectancy: Decimal | None,
    without: Decimal | None,
    drawdown: Decimal | None,
    *,
    beats: bool,
    has_baseline: bool,
    control: bool,
) -> list[str]:
    reasons: list[str] = []
    if days < MIN_DAYS:
        reasons.append("days")
    if closes < MIN_CLOSES:
        reasons.append("closes")
    if expectancy is None or expectancy <= 0:
        reasons.append("expectancy")
    if without is None or without <= 0:
        reasons.append("expectancy_without_top3")
    if drawdown is None or drawdown >= MAX_DD_USD:
        reasons.append("max_dd")
    if not control and (not has_baseline or not beats):
        reasons.append("beats_s0")
    return reasons


def _beats(expectancy: Decimal | None, baseline: list[Decimal]) -> bool:
    if expectancy is None or not baseline:
        return False
    base = sum(baseline, start=Decimal(0)) / Decimal(len(baseline))
    return expectancy > base


def _window(closed: list[Position]) -> tuple[str, str]:
    stamps = sorted(pos.closed_ts for pos in closed if pos.closed_ts)
    if not stamps:
        return ("", "")
    return stamps[0], stamps[-1]


def _closed(path: Path, version: str, count_versions: tuple[str, ...]) -> list[Position]:
    ledger = Ledger.read(path, config_version=version, count_versions=count_versions)
    try:
        return ledger.closed_positions()
    finally:
        ledger.close()


def _days(path: Path, version: str, count_versions: tuple[str, ...]) -> int:
    ledger = Ledger.read(path, config_version=version, count_versions=count_versions)
    try:
        first, last = ledger.version_bounds()
    finally:
        ledger.close()
    if first is None or last is None:
        return 0
    return (last - first) // 86_400_000


def _max_dd(pnls: list[Decimal], equity: Decimal) -> Decimal:
    cursor = equity
    peak = equity
    worst = Decimal(0)
    for pnl in pnls:
        cursor += pnl
        peak = max(peak, cursor)
        worst = max(worst, peak - cursor)
    return worst


def _returns(pnls: list[Decimal], ticket: Decimal) -> list[float]:
    if ticket <= 0:
        return []
    return [float(pnl / ticket) for pnl in pnls]


def _dec(value: object) -> Decimal | None:
    if isinstance(value, Decimal):
        return value
    return None


def _money(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return format(value.quantize(Decimal("0.00000001")), "f")


def _num(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.4f}"
