"""Text report and status. Meeting the promotion bar does not enable live trading."""

from __future__ import annotations

import bisect
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .config import Settings
from .decimals import ZERO, d, s
from .ledger import Ledger
from .macro import status_lines
from .models import CONFIRM_VARIANT, MAKER_VARIANT, WIDE_VARIANT, XSMOM_VARIANT

_US_NOTE = (
    "Hyperliquid's terms likely exclude US persons. Any live step needs a separate "
    "eligibility and legal review. This process has no live mode."
)


def doctor_text(cfg: Settings, kill_file: Path) -> str:
    levers = ", ".join(str(item) for item in cfg.leverages)
    lines = [
        f"config_version: {cfg.config_version}",
        f"config_hash: {cfg.config_hash}",
        "mode: paper",
        f"taker_rate: {s(cfg.taker_rate)}",
        f"maker_rate: {s(cfg.maker_rate)}",
        f"fee_source: {cfg.fee_source}",
        f"universe: {', '.join(cfg.universe)}",
        f"leverages: {levers}",
        "active_books: 3x, wide, 4h, xsmom, maker_3x",
        "retired_books: 5x, 10x",
        f"starting_equity_usd: {s(cfg.starting_equity)}",
        f"kill_file: {'present' if kill_file.is_file() else 'absent'}",
        "levels_orders: off",
        f"place_stop_beyond: {'on' if cfg.levels.place_stop_beyond else 'off'}",
        f"block_into_level: {'on' if cfg.levels.block_into_level else 'off'}",
        f"hold_estimate: {cfg.levels.estimated_hold} {cfg.levels.hold_class_name}",
        "live_trading: off",
    ]
    return "\n".join(lines) + "\n"


def render_report(ledger: Ledger, cfg: Settings) -> str:
    lines = [
        f"hlpaper report config_version={cfg.config_version}",
        "Unrealized marks use the venue mark. Fills are l2 book walks.",
        _US_NOTE,
        "",
    ]
    versions = {
        str(row["config_version"])
        for row in ledger.query("SELECT DISTINCT config_version FROM trades")
    }
    extra = sorted(versions - {cfg.config_version})
    if extra:
        lines.append("other config versions in the trade ledger: " + ", ".join(extra))
        lines.append("")
    prior = _prior_variants(ledger, cfg)
    if prior:
        listed = ", ".join(f"{variant}x" for variant in prior)
        lines.append("prior-version variants kept in the ledger: " + listed)
        lines.append("")
    for key, label in _book_labels(cfg, ledger):
        lines.extend(_variant_section(ledger, cfg, key, label))
        lines.append("")
    lines.extend(_exposure_lines(ledger))
    lines.append("")
    lines.extend(_whale_section(ledger, cfg))
    lines.append("")
    lines.extend(_level_section(ledger, cfg))
    lines.append("")
    lines.append("live_trading: off")
    return "\n".join(lines) + "\n"


def render_status(
    ledger: Ledger,
    cfg: Settings,
    kill_file: Path,
    today: str,
    now: datetime | None = None,
) -> str:
    lines = [
        f"config_version: {cfg.config_version}",
        f"kill_file: {'present' if kill_file.is_file() else 'absent'}",
        f"today: {today}",
    ]
    total_realized = ZERO
    total_unreal = ZERO
    total_today = 0
    for key, label in _book_labels(cfg, ledger):
        realized, unreal, today_n, halt, positions = _status_variant(ledger, key, today)
        total_realized += realized
        total_unreal += unreal
        total_today += today_n
        lines.append(label.replace(" isolated", "") + ":")
        lines.append(f"  today_trades: {today_n}")
        lines.append(f"  realized_pnl_usd: {s(realized)}")
        lines.append(f"  unrealized_pnl_usd: {s(unreal)}")
        lines.append(f"  halt: {halt or 'clear'}")
        lines.append("  open_positions: " + (positions or "none"))
    lines.extend(_exposure_lines(ledger))
    lines.append(f"today_trades: {total_today}")
    lines.append(f"realized_pnl_usd: {s(total_realized)}")
    lines.append(f"unrealized_pnl_usd: {s(total_unreal)}")
    moment = now if now is not None else datetime.now(UTC)
    lines.extend(status_lines(cfg.macro_events, moment))
    lines.append("live_trading: off")
    return "\n".join(lines) + "\n"


def _book_labels(cfg: Settings, ledger: Ledger | None = None) -> list[tuple[int | str, str]]:
    rows: list[tuple[int | str, str]] = [(lev, f"variant {lev}x isolated") for lev in cfg.leverages]
    rows.append((WIDE_VARIANT, f"variant wide {cfg.wide_leverage}x isolated"))
    rows.append((CONFIRM_VARIANT, f"variant 4h {cfg.confirm_leverage}x isolated"))
    rows.append((XSMOM_VARIANT, "variant xsmom dollar-neutral"))
    rows.append((MAKER_VARIANT, f"variant maker {cfg.maker_leverage}x isolated"))
    if ledger is not None:
        for variant in _retired_variants(ledger, cfg):
            rows.append((variant, f"variant {variant}x retired"))
    return rows


def _prior_variants(ledger: Ledger, cfg: Settings) -> list[int]:
    """Leverage books that traded on an older config_version and are not active now."""
    known = set(cfg.leverages) | {WIDE_VARIANT, CONFIRM_VARIANT}
    rows = ledger.query(
        "SELECT DISTINCT variant FROM trades WHERE config_version != ?",
        (cfg.config_version,),
    )
    found: list[int] = []
    for row in rows:
        variant = int(row["variant"])
        if variant in known or variant >= 100:
            continue
        found.append(variant)
    return sorted(found)


def _retired_variants(ledger: Ledger, cfg: Settings) -> list[int]:
    """Variants dropped from config that still have opens or closes on this version.

    Older config versions stay in the ledger and are named on the report header.
    They are not given an empty section.
    """
    known = set(cfg.leverages) | {WIDE_VARIANT, CONFIRM_VARIANT}
    rows = ledger.query(
        """
        SELECT DISTINCT variant FROM positions WHERE status = 'open'
        UNION
        SELECT DISTINCT variant FROM trades WHERE config_version = ?
        """,
        (cfg.config_version,),
    )
    found: list[int] = []
    for row in rows:
        variant = int(row["variant"])
        if variant in known or variant >= 100:
            continue
        found.append(variant)
    return sorted(found)


def _status_variant(
    ledger: Ledger, leverage: int | str, today: str
) -> tuple[Decimal, Decimal, int, str, str]:
    realized = _sum_pnl(ledger, leverage, None)
    unreal = _open_unrealized(ledger, leverage)
    today_n = _count_trades(ledger, leverage, today + "%")
    state = ledger.variant_row(leverage)
    halt = str(state["halt_reason"]) if state is not None else ""
    text = _position_text(ledger, leverage)
    return realized, unreal, today_n, halt, text


def _variant_section(ledger: Ledger, cfg: Settings, leverage: int | str, label: str) -> list[str]:
    closes = _closes(ledger, cfg.config_version, leverage)
    pnls = [d(row["realized_pnl"]) for row in closes]
    snaps = ledger.query(
        """
        SELECT ts_ms, equity FROM equity_snapshots
        WHERE variant = ? AND config_version = ?
        ORDER BY ts_ms
        """,
        (leverage, cfg.config_version),
    )
    equities = [d(row["equity"]) for row in snaps]
    drawdown = _max_drawdown(equities)
    span_days = _span_days(snaps)
    expectancy = _mean(pnls)
    ex1 = _mean_drop_top(pnls, 1)
    ex3 = _mean_drop_top(pnls, 3)
    wins = sum(1 for pnl in pnls if pnl > 0)
    halt = ""
    state = ledger.variant_row(leverage)
    if state is not None:
        halt = str(state["halt_reason"])
    lines = [label + ":"]
    lines.append(f"  closed_trades: {len(pnls)}")
    lines.append(f"  realized_pnl_usd: {s(sum(pnls, ZERO))}")
    lines.append(f"  unrealized_pnl_usd: {s(_open_unrealized(ledger, leverage))}")
    lines.append(f"  expectancy_usd: {_fmt_opt(expectancy)}")
    lines.append(f"  expectancy_ex_top1_usd: {_fmt_opt(ex1)}")
    lines.append(f"  expectancy_ex_top3_usd: {_fmt_opt(ex3)}")
    lines.append(f"  max_drawdown_usd: {s(drawdown)}")
    lines.append(f"  win_rate: {_win_rate(wins, len(pnls))}")
    lines.append("  open_positions: " + (_position_text(ledger, leverage) or "none"))
    lines.append(f"  halt: {halt or 'clear'}")
    lines.append(f"  span_days: {s(span_days)}")
    lines.extend(_promotion(cfg, len(pnls), expectancy, drawdown, span_days))
    if leverage == MAKER_VARIANT:
        lines.extend(_maker_lines(ledger, cfg, leverage))
    return lines


def _maker_lines(ledger: Ledger, cfg: Settings, variant: int) -> list[str]:
    rows = ledger.query(
        """
        SELECT notional, fee, liquidity FROM trades
        WHERE action = 'open' AND variant = ? AND config_version = ?
        """,
        (variant, cfg.config_version),
    )
    maker_n = 0
    taker_n = 0
    savings = ZERO
    for row in rows:
        kind = str(row["liquidity"])
        if kind == "maker":
            maker_n += 1
            savings += d(row["notional"]) * cfg.taker_rate - d(row["fee"])
        elif kind == "taker":
            taker_n += 1
    return [
        f"  maker_entries: {maker_n}",
        f"  taker_entries: {taker_n}",
        f"  maker_fee_savings_usd: {s(savings)}",
    ]


def _exposure_lines(ledger: Ledger) -> list[str]:
    marks = {
        str(row["coin"]): d(row["mark"]) for row in ledger.query("SELECT coin, mark FROM marks")
    }
    rows = ledger.query("SELECT coin, side, qty, entry_px FROM positions WHERE status = 'open'")
    by_coin: dict[str, Decimal] = {}
    for row in rows:
        mark = marks.get(str(row["coin"]), d(row["entry_px"]))
        sign = Decimal(1) if row["side"] == "long" else Decimal(-1)
        coin = str(row["coin"])
        by_coin[coin] = by_coin.get(coin, ZERO) + sign * d(row["qty"]) * mark
    net = sum(by_coin.values(), ZERO)
    gross_long = sum((value for value in by_coin.values() if value > 0), ZERO)
    gross_short = sum((-value for value in by_coin.values() if value < 0), ZERO)
    lines = [
        "cross_book_net_exposure:",
        f"  net_usd: {s(net)}",
        f"  gross_long_usd: {s(gross_long)}",
        f"  gross_short_usd: {s(gross_short)}",
    ]
    for coin in sorted(by_coin):
        lines.append(f"  {coin}: {s(by_coin[coin])}")
    return lines


def _promotion(
    cfg: Settings,
    count: int,
    expectancy: Decimal | None,
    drawdown: Decimal,
    span_days: Decimal,
) -> list[str]:
    fraction = drawdown / cfg.starting_equity if cfg.starting_equity > 0 else ZERO
    positive = expectancy is not None and expectancy > 0
    checks = (
        ("days_on_version", span_days >= Decimal(cfg.promotion_min_days)),
        ("closed_trades", count >= cfg.promotion_min_trades),
        ("expectancy_after_costs", positive),
        ("max_drawdown_vs_start", fraction < cfg.promotion_max_drawdown),
    )
    lines = ["  promotion:"]
    for name, ok in checks:
        lines.append(f"    {name}: {'pass' if ok else 'fail'}")
    lines.append("    live_trading: off")
    return lines


def _whale_section(ledger: Ledger, cfg: Settings) -> list[str]:
    snaps = ledger.query(
        """
        SELECT ts_ms, coin, net_notional, mark FROM whale_snapshots
        WHERE config_version = ?
        """,
        (cfg.config_version,),
    )
    ticks = ledger.query(
        "SELECT ts_ms, coin, mark FROM price_ticks WHERE config_version = ?",
        (cfg.config_version,),
    )
    horizon = cfg.whale_forward_hours * 3_600_000
    samples = _forward_samples(snaps, ticks, horizon, cfg.whale_flat_notional_usd)
    lines = [
        "whale shadow (not a gate, not a copy of any account):",
        f"  forward_hours: {cfg.whale_forward_hours}",
        f"  samples: {len(samples)}",
    ]
    if not samples:
        lines.append(f"  no forward samples yet; too_thin n<{cfg.whale_thin_n}")
        return lines
    buckets: dict[str, list[Decimal]] = {"net_long": [], "net_short": [], "flat": []}
    for bucket, ret in samples:
        buckets[bucket].append(ret)
    for name in ("net_long", "net_short", "flat"):
        rows = buckets[name]
        thin = " too_thin" if len(rows) < cfg.whale_thin_n else ""
        mean = _fmt_opt(_mean(rows))
        lines.append(f"  {name}: n={len(rows)} mean_forward_return={mean}{thin}")
    return lines


def _forward_samples(
    snaps: list[object],
    ticks: list[object],
    horizon_ms: int,
    flat: Decimal,
) -> list[tuple[str, Decimal]]:
    series: dict[str, list[tuple[int, Decimal]]] = {}
    for row in ticks:
        series.setdefault(str(row["coin"]), []).append((int(row["ts_ms"]), d(row["mark"])))
    for coin in series:
        series[coin].sort()
    out: list[tuple[str, Decimal]] = []
    for row in snaps:
        coin = str(row["coin"])
        points = series.get(coin)
        if not points:
            continue
        start = d(row["mark"])
        if start <= 0:
            continue
        times = [item[0] for item in points]
        index = bisect.bisect_left(times, int(row["ts_ms"]) + horizon_ms)
        if index >= len(points):
            continue
        future = points[index][1]
        out.append((_bucket(d(row["net_notional"]), flat), (future - start) / start))
    return out


def _level_section(ledger: Ledger, cfg: Settings) -> list[str]:
    rows = ledger.query(
        """
        SELECT coin, timeframe, level_type, outcome, COUNT(*) AS n
        FROM level_outcomes
        WHERE config_version = ?
        GROUP BY coin, timeframe, level_type, outcome
        """,
        (cfg.config_version,),
    )
    lines = [
        "level lab (context only; EMA taps and round levels are not entry triggers):",
        f"  levels_version: {cfg.levels.levels_version}",
        f"  hold: {cfg.levels.estimated_hold} {cfg.levels.hold_class_name}",
        f"  lookahead_bars: {cfg.levels.lookahead_bars}",
    ]
    if not rows:
        lines.append(f"  no resolved outcomes; too_thin n<{cfg.levels.thin_n}")
        return lines
    buckets: dict[tuple[str, str, str], dict[str, int]] = {}
    for row in rows:
        key = (str(row["coin"]), str(row["timeframe"]), str(row["level_type"]))
        counts = buckets.setdefault(key, {})
        counts[str(row["outcome"])] = int(row["n"])
    for coin, timeframe, kind in sorted(buckets):
        counts = buckets[(coin, timeframe, kind)]
        total = sum(counts.values())
        bounce = Decimal(counts.get("pump", 0)) / Decimal(total)
        broke = Decimal(counts.get("dump", 0)) / Decimal(total)
        thin = " too_thin" if total < cfg.levels.thin_n else ""
        lines.append(
            f"  {coin} {timeframe} {kind}: n={total} bounce={s(bounce)} break={s(broke)}{thin}"
        )
    return lines


def _bucket(net: Decimal, flat: Decimal) -> str:
    if net >= flat:
        return "net_long"
    if net <= -flat:
        return "net_short"
    return "flat"


def _closes(ledger: Ledger, version: str, leverage: int) -> list[object]:
    return ledger.query(
        """
        SELECT realized_pnl FROM trades
        WHERE action = 'close' AND config_version = ? AND variant = ?
        """,
        (version, leverage),
    )


def _sum_pnl(ledger: Ledger, leverage: int, today_like: str | None) -> Decimal:
    if today_like is None:
        rows = ledger.query(
            "SELECT realized_pnl FROM trades WHERE action = 'close' AND variant = ?",
            (leverage,),
        )
    else:
        rows = ledger.query(
            """
            SELECT realized_pnl FROM trades
            WHERE action = 'close' AND variant = ? AND ts LIKE ?
            """,
            (leverage, today_like),
        )
    return sum((d(row["realized_pnl"]) for row in rows), ZERO)


def _count_trades(ledger: Ledger, leverage: int, today_like: str) -> int:
    rows = ledger.query(
        "SELECT COUNT(*) AS n FROM trades WHERE variant = ? AND ts LIKE ?",
        (leverage, today_like),
    )
    return int(rows[0]["n"]) if rows else 0


def _open_unrealized(ledger: Ledger, leverage: int) -> Decimal:
    marks = {
        str(row["coin"]): d(row["mark"]) for row in ledger.query("SELECT coin, mark FROM marks")
    }
    total = ZERO
    rows = ledger.query(
        "SELECT * FROM positions WHERE status = 'open' AND variant = ?",
        (leverage,),
    )
    for row in rows:
        mark = marks.get(str(row["coin"]))
        if mark is None:
            continue
        side = Decimal(1) if row["side"] == "long" else Decimal(-1)
        total += side * (mark - d(row["entry_px"])) * d(row["qty"])
    return total


def _position_text(ledger: Ledger, leverage: int) -> str:
    rows = ledger.query(
        """
        SELECT coin, side, qty, entry_px, stop_px, liq_px
        FROM positions WHERE status = 'open' AND variant = ?
        ORDER BY coin
        """,
        (leverage,),
    )
    parts = [
        f"{row['coin']} {row['side']} qty={row['qty']} entry={row['entry_px']} "
        f"stop={row['stop_px']} liq={row['liq_px']}"
        for row in rows
    ]
    return "; ".join(parts)


def _max_drawdown(equities: list[Decimal]) -> Decimal:
    peak = equities[0] if equities else ZERO
    worst = ZERO
    for equity in equities:
        if equity > peak:
            peak = equity
        drop = peak - equity
        if drop > worst:
            worst = drop
    return worst


def _span_days(snaps: list[object]) -> Decimal:
    if len(snaps) < 2:
        return ZERO
    first = int(snaps[0]["ts_ms"])
    last = int(snaps[-1]["ts_ms"])
    return Decimal(last - first) / Decimal(86_400_000)


def _mean(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum(values, ZERO) / Decimal(len(values))


def _mean_drop_top(values: list[Decimal], drop: int) -> Decimal | None:
    if len(values) <= drop:
        return None
    kept = sorted(values, reverse=True)[drop:]
    return sum(kept, ZERO) / Decimal(len(kept))


def _fmt_opt(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return s(value)


def _win_rate(wins: int, count: int) -> str:
    if count == 0:
        return "n/a"
    return s(Decimal(wins) / Decimal(count))
