"""ASCII performance report from the paper-funnel blotter."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.cycle import unrealized_pnl
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Position

__all__ = ["render_report"]


def render_report(cfg: FunnelConfig, *, day: str | None = None) -> str:
    """Daily and all-time paper numbers. Read-only: a missing file is an empty report."""
    if not cfg.ledger_path.is_file():
        return f"paper funnel ledger: no file yet at {cfg.ledger_path}\n"
    ledger = Ledger.read(cfg.ledger_path, config_version=cfg.config_version)
    try:
        closed = ledger.closed_positions()
        opened = [
            pos for pos in ledger.open_positions() if pos.config_version == cfg.config_version
        ]
    finally:
        ledger.close()
    scoped = [pos for pos in closed if day is None or pos.closed_ts.startswith(day)]
    lines = [
        "PumpGrok paper funnel",
        f"ledger: {cfg.ledger_path}",
        f"config version: {cfg.config_version}",
        f"scope: {day or 'all closed positions'}",
        f"paper equity usd: {_fmt(cfg.paper_equity_usd)}",
        f"closed positions: {len(scoped)}",
    ]
    lines.extend(_version_lines(cfg))
    lines.extend(_outcome_lines(scoped, cfg.paper_equity_usd))
    lines.append("daily realized pnl usd:")
    daily = _daily(closed)
    if not daily:
        lines.append("  (none)")
    else:
        lines.extend(f"  {stamp} {_fmt(pnl)}" for stamp, pnl in daily)
    lines.append(f"open positions: {len(opened)}")
    unrealized = sum((unrealized_pnl(pos, cfg) for pos in opened), start=Decimal(0))
    lines.append(f"open unrealized usd (last mark, after fees and slippage): {_fmt(unrealized)}")
    for pos in opened:
        lines.append(
            f"  {pos.position_id} {pos.symbol} {pos.mint} cost {_fmt(pos.cost_usd_remaining)}"
            f" last {_fmt(pos.last_price)} reason {pos.last_reason}"
        )
    lines.append("gate rejections:")
    counts = ledger_counts(cfg.ledger_path, cfg.config_version)
    if not counts:
        lines.append("  (none)")
    else:
        lines.extend(f"  {name} {count}" for name, count in counts[:12])
    lines.append("signal calls:")
    lines.extend(_signal_lines(cfg.ledger_path, cfg.signal_min_calls))
    lines.append("judge calibration:")
    lines.extend(_calibration_lines(cfg.ledger_path, cfg.judge_enabled))
    lines.append("rate limit observations:")
    rates = ledger_rates(cfg.ledger_path)
    if not rates:
        lines.append("  (none)")
    else:
        for host, status, count, remaining in rates:
            lines.append(f"  {host} status={status} count={count} remaining_min={remaining or '-'}")
    lines.append(
        "fees: "
        f"{cfg.fee_bps_per_side} bps each side "
        f"({cfg.fee_bps_per_side * 2} bps round trip) "
        f"plus {cfg.slippage_bps} bps slippage each side"
    )
    return "\n".join(lines) + "\n"


def _version_lines(cfg: FunnelConfig) -> list[str]:
    ledger = Ledger.read(cfg.ledger_path, config_version=cfg.config_version)
    try:
        first, last = ledger.version_bounds()
    finally:
        ledger.close()
    if first is None or last is None:
        return [
            "version first row: none",
            "paper days on this version: 0",
            "promotion clock starts at the first row of this config version",
        ]
    days = (last - first) // 86_400_000
    return [
        f"version first row: {_stamp(first)}",
        f"paper days on this version: {days}",
        "promotion clock starts at the first row of this config version",
    ]


def _stamp(epoch_ms: int) -> str:
    return datetime.fromtimestamp(epoch_ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _outcome_lines(closed: list[Position], equity: Decimal) -> list[str]:
    if not closed:
        return [
            "win rate: n/a",
            "avg win usd: n/a",
            "avg loss usd: n/a",
            "expectancy usd: n/a",
            "max drawdown fraction: n/a",
            "max drawdown usd: n/a",
        ]
    pnls = [pos.realized_pnl_usd for pos in closed]
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    count = Decimal(len(pnls))
    win_rate = Decimal(len(wins)) / count
    avg_win = _mean(wins)
    avg_loss = _mean([-pnl for pnl in losses])
    expectancy = sum(pnls, start=Decimal(0)) / count
    fraction, dollars = _drawdown(pnls, equity)
    return [
        f"win rate: {_fmt(win_rate)}",
        f"avg win usd: {_fmt(avg_win)}",
        f"avg loss usd: {_fmt(avg_loss)}",
        f"expectancy usd: {_fmt(expectancy)}",
        f"max drawdown fraction: {_fmt(fraction)}",
        f"max drawdown usd: {_fmt(dollars)}",
    ]


def _daily(closed: list[Position]) -> list[tuple[str, Decimal]]:
    buckets: dict[str, Decimal] = {}
    for pos in closed:
        day = (pos.closed_ts or "")[:10]
        if len(day) != 10:
            continue
        buckets[day] = buckets.get(day, Decimal(0)) + pos.realized_pnl_usd
    return sorted(buckets.items())


def _drawdown(pnls: list[Decimal], equity: Decimal) -> tuple[Decimal, Decimal]:
    cursor = equity
    peak = equity
    worst_fraction = Decimal(0)
    worst_usd = Decimal(0)
    for pnl in pnls:
        cursor += pnl
        peak = max(peak, cursor)
        if peak <= 0:
            continue
        drop = peak - cursor
        fraction = drop / peak
        if fraction > worst_fraction:
            worst_fraction = fraction
            worst_usd = drop
    return worst_fraction, worst_usd


def _mean(values: list[Decimal]) -> Decimal:
    if not values:
        return Decimal(0)
    return sum(values, start=Decimal(0)) / Decimal(len(values))


def _fmt(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.00000001")), "f")


def _calibration_lines(path: Path, enabled: bool) -> list[str]:
    ledger = Ledger.read(path)
    try:
        rows = ledger.judge_notes()
    finally:
        ledger.close()
    if not rows and not enabled:
        return ["  off"]
    if not rows:
        return ["  (none)"]
    grouped: dict[tuple[str, str], list[tuple[Decimal, int]]] = {}
    for row in rows:
        if str(row["realized_take"]) == "":
            continue
        week = _week(str(row["called_ts"]))
        _collect(grouped, week, row)
    if not grouped:
        return ["  waiting for closed outcomes"]
    lines: list[str] = []
    for key in sorted(grouped):
        week, question = key
        lines.append(f"  {week} {question}")
        lines.extend(_bins(grouped[key]))
    return lines


def _collect(
    grouped: dict[tuple[str, str], list[tuple[Decimal, int]]],
    week: str,
    row: object,
) -> None:
    record = row
    pairs = (
        ("organic", "organic", "realized_organic"),
        ("late", "late", "realized_late"),
        ("exit_risk", "exit_risk", "realized_exit_risk"),
        ("take", "take", "realized_take"),
    )
    for question, pred, realized in pairs:
        grouped.setdefault((week, question), []).append(
            (Decimal(str(record[pred])), int(record[realized]))  # type: ignore[index]
        )


def _bins(pairs: list[tuple[Decimal, int]]) -> list[str]:
    edges = (
        Decimal(0),
        Decimal("0.2"),
        Decimal("0.4"),
        Decimal("0.6"),
        Decimal("0.8"),
        Decimal("1.01"),
    )
    lines: list[str] = []
    for index, low in enumerate(edges[:-1]):
        high = edges[index + 1]
        chosen = [hit for pred, hit in pairs if low <= pred < high]
        if not chosen:
            continue
        rate = Decimal(sum(chosen)) / Decimal(len(chosen))
        lines.append(f"    predicted {low}-{high} n={len(chosen)} realized={_fmt(rate)}")
    return lines


def _week(ts: str) -> str:
    parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    year, week, _day = parsed.isocalendar()
    return f"{year}-W{week:02d}"


def _signal_lines(path: Path, minimum: int) -> list[str]:
    ledger = Ledger.read(path)
    try:
        stats = ledger.signal_caller_stats()
    finally:
        ledger.close()
    if not stats:
        return ["  (none)"]
    lines: list[str] = []
    for caller, weight, count, priced, mean in stats:
        forward = "n/a" if mean is None else _fmt(mean)
        state = "rescore_ready" if count >= minimum else "config_weight_held"
        lines.append(
            f"  {caller} weight={_fmt(weight)} calls={count} priced={priced} "
            f"mean_forward_return={forward} {state}"
        )
    return lines


def ledger_counts(path: Path, config_version: str = "") -> list[tuple[str, int]]:
    ledger = Ledger.read(path, config_version=config_version)
    try:
        return ledger.rejection_counts()
    finally:
        ledger.close()


def ledger_rates(path: Path) -> list[tuple[str, int, int, str]]:
    ledger = Ledger.read(path)
    try:
        return ledger.rate_summary()
    finally:
        ledger.close()
