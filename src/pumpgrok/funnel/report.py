"""ASCII performance report from the paper-funnel blotter."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from pumpgrok.funnel.config import FunnelConfig, counts_version
from pumpgrok.funnel.cycle import unrealized_pnl
from pumpgrok.funnel.lab import (
    classify_path,
    concentration,
    dead_money_flags,
    group_pnl,
    path_events,
)
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Position
from pumpgrok.funnel.promotion_bar import sleeve_report

__all__ = ["render_report"]


def render_report(cfg: FunnelConfig, *, day: str | None = None) -> str:
    """Daily and all-time paper numbers. Read-only: a missing file is an empty report."""
    if not cfg.ledger_path.is_file():
        return f"paper funnel ledger: no file yet at {cfg.ledger_path}\n"
    body = _report_body(cfg, day)
    return body


def _report_body(cfg: FunnelConfig, day: str | None) -> str:
    ledger = _read(cfg)
    try:
        closed = ledger.closed_positions()
        opened = [pos for pos in ledger.open_positions() if counts_version(cfg, pos.config_version)]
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
    counts = ledger_counts(cfg.ledger_path, cfg.config_version, count_versions=cfg.count_versions)
    if not counts:
        lines.append("  (none)")
    else:
        lines.extend(f"  {name} {count}" for name, count in counts[:12])
    lines.append("signal calls:")
    lines.extend(_signal_lines(cfg.ledger_path, cfg.signal_min_calls))
    lines.append("judge calibration:")
    lines.extend(_calibration_lines(cfg.ledger_path, cfg.judge_enabled))
    lines.append("concentration:")
    lines.extend(_concentration_lines(scoped))
    lines.extend(_go_live_lines(closed, cfg, _paper_days(cfg)))
    lines.append("pnl by exit reason:")
    lines.extend(_grouped_lines([(pos.last_reason, pos.realized_pnl_usd) for pos in scoped]))
    lines.append("pnl by utc hour:")
    hours = [(pos.closed_ts[11:13] or "?", pos.realized_pnl_usd) for pos in scoped]
    lines.extend(_grouped_lines(hours))
    lines.append("lab:")
    lines.extend(_lab_lines(cfg))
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
    lines.extend(sleeve_report(cfg))
    return "\n".join(lines) + "\n"


def _read(cfg: FunnelConfig) -> Ledger:
    return Ledger.read(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )


def _version_lines(cfg: FunnelConfig) -> list[str]:
    ledger = _read(cfg)
    try:
        first, last = ledger.version_bounds()
    finally:
        ledger.close()
    names = " ".join(cfg.count_versions) if cfg.count_versions else cfg.config_version
    if first is None or last is None:
        return [
            "version first row: none",
            f"count versions: {names}",
            "paper days on counted versions: 0",
            "promotion clock starts at the first row of a counted config version",
        ]
    days = (last - first) // 86_400_000
    return [
        f"version first row: {_stamp(first)}",
        f"count versions: {names}",
        f"paper days on counted versions: {days}",
        "promotion clock starts at the first row of a counted config version",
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


def _concentration_lines(closed: list[Position]) -> list[str]:
    stats = concentration([pos.realized_pnl_usd for pos in closed])
    if stats["n"] == 0:
        return ["  (no closed positions)"]
    lines = [
        f"  expectancy usd: {_fmt_maybe(stats['expectancy'])}",
        f"  expectancy without best usd: {_fmt_maybe(stats['without_best'])}",
        f"  expectancy without best 3 usd: {_fmt_maybe(stats['without_best_3'])}",
        "  expectancy without top 3 winning trades usd: "
        f"{_fmt_maybe(stats['without_top3_winners'])}",
        f"  best trade share of net: {_fmt_maybe(stats['best_share'])}",
        f"  median pnl usd: {_fmt_maybe(stats['median'])}",
    ]
    if stats["flag_best"] or stats["flag_best_3"]:
        lines.append("  flag: expectancy positive only because of the top trades")
    return lines


def _grouped_lines(pairs: list[tuple[str, Decimal]]) -> list[str]:
    grouped = group_pnl(pairs)
    if not grouped:
        return ["  (none)"]
    return [f"  {label} n={count} pnl={_fmt(total)}" for label, count, total in grouped]


def _lab_lines(cfg: FunnelConfig) -> list[str]:
    if not cfg.ledger_path.is_file():
        return ["  (none)"]
    ledger = Ledger.read(cfg.ledger_path, config_version=cfg.config_version)
    try:
        rows = ledger.lab_rows()
        marks = ledger.forward_rows()
    finally:
        ledger.close()
    if not rows:
        return ["  (none)"]
    by_eval: dict[tuple[str, int], list[tuple[int, Decimal]]] = {}
    scheduled = 0
    filled = 0
    for mark in marks:
        scheduled += 1
        text = str(mark["price_usd"])
        if not text:
            continue
        filled += 1
        key = (str(mark["mint"]), int(mark["eval_ms"]))
        by_eval.setdefault(key, []).append((int(mark["horizon_s"]), Decimal(text)))
    lines = [f"  observations: {len(rows)} forward_scheduled: {scheduled} forward_filled: {filled}"]
    for row in rows[:8]:
        lines.append(
            "  "
            f"{row['symbol']} insider={_cell(row, 'insider_state')} "
            f"pool_usd={_cell(row, 'deepest_pool_usd') or '-'} "
            f"sol={_cell(row, 'onchain_quote_sol') or '-'} "
            f"top10={_cell(row, 'top10_without_pool') or '-'} "
            f"top10_with_pool={_cell(row, 'top10_with_pool') or '-'}"
        )
    lines.extend(_rule_lines(rows, by_eval, cfg.lab_min_n))
    dips = tp = dead3 = dead6 = 0
    for row in rows:
        entry = Decimal(str(row["price_usd"])) if str(row["price_usd"]) else None
        path = by_eval.get((str(row["mint"]), int(row["epoch_ms"])), [])
        dip, even = path_events(entry, path)
        dips += int(dip)
        tp += int(even)
        price_3h = _horizon_price(path, 10800)
        price_6h = _horizon_price(path, 21600)
        early, late = dead_money_flags(entry, price_3h, price_6h)
        dead3 += int(early)
        dead6 += int(late)
    lines.append(
        f"  what-if dip_entry={dips} breakeven_after_tp1={tp} "
        f"dead_money_3h={dead3} dead_money_6h={dead6}"
    )
    return lines


def _cell(row: sqlite3.Row, name: str) -> str:
    if name not in set(row.keys()):
        return ""
    return str(row[name])


def _rule_lines(
    rows: list[sqlite3.Row],
    by_eval: dict[tuple[str, int], list[tuple[int, Decimal]]],
    minimum: int,
) -> list[str]:
    rules: dict[str, list[str]] = {}
    for row in rows:
        outcome = _outcome(row, by_eval)
        for name in str(row["reasons"]).split(";"):
            if name:
                rules.setdefault(name, []).append(outcome)
        if str(row["holders_growth"]).startswith("-"):
            rules.setdefault("holders_growth_negative", []).append(outcome)
        if int(row["clone_name"]):
            rules.setdefault("clone_name", []).append(outcome)
        largest = str(row["largest_holder_pct"])
        if largest and Decimal(largest) > 8:
            rules.setdefault("largest_holder_over_8", []).append(outcome)
        insider = str(row["insider_network_pct"])
        group = str(row["insider_group_size"])
        if insider and group and Decimal(insider) > 15 and int(group) >= 5:
            rules.setdefault("insider_cluster", []).append(outcome)
    lines: list[str] = []
    for name, outcomes in sorted(rules.items()):
        n = len(outcomes)
        losers = sum(1 for item in outcomes if item == "loser")
        winners = sum(1 for item in outcomes if item == "winner")
        thin = " too_thin" if n < minimum else ""
        lines.append(f"  {name} n={n} losers_avoided={losers} winners_missed={winners}{thin}")
    return lines


def _outcome(row: sqlite3.Row, by_eval: dict[tuple[str, int], list[tuple[int, Decimal]]]) -> str:
    price = str(row["price_usd"])
    entry = Decimal(price) if price else None
    path = by_eval.get((str(row["mint"]), int(row["epoch_ms"])), [])
    return classify_path(entry, path)


def _horizon_price(path: list[tuple[int, Decimal]], horizon: int) -> Decimal | None:
    for stamp, price in path:
        if stamp == horizon:
            return price
    return None


def _paper_days(cfg: FunnelConfig) -> int:
    ledger = _read(cfg)
    try:
        first, last = ledger.version_bounds()
    finally:
        ledger.close()
    if first is None or last is None:
        return 0
    return (last - first) // 86_400_000


def _go_live_lines(closed: list[Position], cfg: FunnelConfig, days: int) -> list[str]:
    """The five PROMOTION.md checks, plus the retire-candidate flag.

    Expectancy is mean realized pnl per close after the fill's fees and
    slippage. The fifth check drops the three largest winning trades first.
    Live trading stays off either way.
    """
    pnls = [pos.realized_pnl_usd for pos in closed]
    stats = concentration(pnls)
    expectancy = stats["expectancy"]
    trimmed = stats["without_top3_winners"]
    drawdown = _drawdown(pnls, cfg.paper_equity_usd)[1] if pnls else None
    cap = cfg.paper_equity_usd * Decimal("0.15")
    checks = (
        ("days", days >= 14, f"{days}/14"),
        ("closes", len(closed) >= 100, f"{len(closed)}/100"),
        (
            "expectancy",
            isinstance(expectancy, Decimal) and expectancy > 0,
            _fmt_maybe(expectancy),
        ),
        (
            "expectancy_without_top3_winners",
            isinstance(trimmed, Decimal) and trimmed > 0,
            _fmt_maybe(trimmed),
        ),
        (
            "max_dd_usd",
            isinstance(drawdown, Decimal) and drawdown < cap,
            _fmt_maybe(drawdown) if isinstance(drawdown, Decimal) else "n/a",
        ),
    )
    lines = ["go-live bar:"]
    for name, ok, detail in checks:
        state = "pass" if ok else "fail"
        lines.append(f"  {name}: {detail} {state}")
    retire = len(closed) >= 50 and isinstance(trimmed, Decimal) and trimmed < 0
    lines.append(f"  retire candidate: {'yes' if retire else 'no'}")
    lines.append("  live_trading: off")
    return lines


def _fmt_maybe(value: object) -> str:
    if not isinstance(value, Decimal):
        return "n/a"
    return _fmt(value)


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


def ledger_counts(
    path: Path, config_version: str = "", count_versions: tuple[str, ...] = ()
) -> list[tuple[str, int]]:
    ledger = Ledger.read(path, config_version=config_version, count_versions=count_versions)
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
