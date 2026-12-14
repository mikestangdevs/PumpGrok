"""Text reports. Gross bps are the hypothetical short. Study-signed bps are separate."""

from __future__ import annotations

import sqlite3
import statistics

from oishadow.config import Settings
from oishadow.store import Store
from oishadow.timing import round_trip_fee_bps

_BUCKETS = ("fade_green", "cont_red")
_HEAD = (
    f"{'bucket':<12} {'hold':<5} {'n':>6} {'n_skip':>6} {'n_funded':>8} {'median':>10} "
    f"{'mean':>10} {'hit%':>8} {'net_fund_med':>12} {'worst_mae':>10} "
    f"{'tier_pnl':>12} {'flat_pnl':>12}"
)


def render_report(store: Store, cfg: Settings) -> str:
    lines = [_preamble(store, cfg), "", *_equity_lines(store, cfg), "", "all settled trades", _HEAD]
    lines.extend(_table(store, cfg, first_only=False))
    lines.extend(["", "first_per_coin_day only", _HEAD])
    lines.extend(_table(store, cfg, first_only=True))
    lines.extend(["", _study_note(), _STUDY_HEAD])
    lines.extend(_study_table(store, cfg, first_only=False))
    lines.append("")
    return "\n".join(lines)


def render_status(store: Store, cfg: Settings) -> str:
    conn = store.conn
    alerts = _scalar(conn, "SELECT COUNT(*) FROM alerts")
    mapped = _scalar(conn, "SELECT COUNT(*) FROM alerts WHERE hl_coin IS NOT NULL")
    fade = _scalar(conn, "SELECT COUNT(*) FROM alerts WHERE bucket='fade_green'")
    red = _scalar(conn, "SELECT COUNT(*) FROM alerts WHERE bucket='cont_red'")
    settled = _scalar(conn, "SELECT COUNT(*) FROM trades WHERE status='settled'")
    opened = _scalar(conn, "SELECT COUNT(*) FROM trades WHERE status='open'")
    pending = _scalar(conn, "SELECT COUNT(*) FROM trades WHERE status='pending'")
    last = conn.execute("SELECT MAX(ts_utc) FROM alerts").fetchone()
    last_ts = "-" if last is None or last[0] is None else str(last[0])
    tier = _sum_pnl(conn, "tier_pnl")
    flat = _sum_pnl(conn, "flat_pnl")
    return "\n".join(
        [
            "oishadow status",
            f"config_version: {cfg.config_version}",
            f"db: {store.path}",
            f"alerts: {alerts}",
            f"hl_mapped: {mapped}",
            f"fade_green: {fade}",
            f"cont_red: {red}",
            f"trades_pending: {pending}",
            f"trades_open: {opened}",
            f"trades_settled: {settled}",
            f"last_alert_ts: {last_ts}",
            f"tier_pnl_usd: {tier:.2f}",
            f"flat_pnl_usd: {flat:.2f}",
            *_equity_lines(store, cfg),
            "",
        ]
    )


_STUDY_HEAD = f"{'bucket':<12} {'hold':<5} {'n':>6} {'median':>10} {'mean':>10} {'hit%':>8}"


def _preamble(store: Store, cfg: Settings) -> str:
    conn = store.conn
    alerts = _scalar(conn, "SELECT COUNT(*) FROM alerts")
    mapped = _scalar(conn, "SELECT COUNT(*) FROM alerts WHERE hl_coin IS NOT NULL")
    fade = _scalar(conn, "SELECT COUNT(*) FROM alerts WHERE bucket='fade_green'")
    red = _scalar(conn, "SELECT COUNT(*) FROM alerts WHERE bucket='cont_red'")
    fee = round_trip_fee_bps(cfg.taker_fee_rate)
    return "\n".join(
        [
            "oishadow report",
            f"config_version: {cfg.config_version}",
            f"db: {store.path}",
            f"book_equity_usd: {cfg.book_equity_usd:.2f} per hold",
            f"open_notional_cap_usd: {cfg.open_notional_cap_usd:.2f} per hold",
            f"flat_notional_usd: {cfg.flat_notional_usd:.2f}",
            f"tier_fade_green_both_usd: {cfg.tier_fade_green_both_usd:.2f}",
            f"tier_fade_green_single_usd: {cfg.tier_fade_green_single_usd:.2f}",
            f"tier_cont_red_usd: {cfg.tier_cont_red_usd:.2f}",
            "4h and 24h are independent sub-books, each with its own equity and cap.",
            f"taker_fee_rate: {cfg.taker_fee_rate}",
            f"round_trip_fee_bps: {fee:.1f}",
            "side: short",
            "entry: open of the next 15m candle after the alert",
            "exit: open of the candle at entry + hold",
            "gross bps: short price return, (entry - exit) / entry * 10000",
            "funding bps: sum of hourly funding rates * 10000; a positive rate credits the short",
            "net_fund_med: median of gross_bps + funding_bps, fees excluded, funded rows only",
            "hit%: share of settled rows with gross_bps > 0",
            "worst_mae: largest short adverse move from 15m highs during the hold",
            "tier_pnl: sum of tiered paper pnl. Cap skips contribute 0.",
            "flat_pnl: sum of uncapped flat_notional pnl, including cap skips.",
            "n_skip: trades skipped because the hold's open notional cap would be exceeded.",
            "book_equity_<hold>: book_equity_usd plus realized tier_pnl for that hold.",
            f"alerts: {alerts}",
            f"hl_mapped: {mapped}",
            f"fade_green_alerts: {fade}",
            f"cont_red_alerts: {red}",
        ]
    )


def _study_note() -> str:
    return "\n".join(
        [
            "study_sign raw price bps",
            "study_sign is long on green and short on red, before funding and fees.",
            "fade_green study_sign = -gross_bps, because this book shorts the green alert.",
            "cont_red study_sign = gross_bps.",
            "This series is not net of the cross-coin median.",
            "Published study medians are market-excess: green streak 3+ 24h -598.3 (n 340),",
            "green 10-star 24h -463.6 (n 394), red streak 3+ 24h +503.4 (n 85).",
        ]
    )


def _table(store: Store, cfg: Settings, *, first_only: bool) -> list[str]:
    rows = _settled(store, first_only=first_only)
    lines = []
    tier_total = 0.0
    flat_total = 0.0
    any_pnl = False
    for bucket in _BUCKETS:
        for hold in cfg.holds:
            chosen = [row for row in rows if row["bucket"] == bucket and row["hold"] == hold]
            stat = _stats(chosen, _skip_count(store, bucket, hold, first_only=first_only))
            lines.append(_format(bucket, hold, stat))
            if stat.tier_pnl is not None:
                tier_total += stat.tier_pnl
                any_pnl = True
            if stat.flat_pnl is not None:
                flat_total += stat.flat_pnl
                any_pnl = True
    if any_pnl:
        lines.append(f"tier_pnl_usd: {tier_total:.2f}")
        lines.append(f"flat_pnl_usd: {flat_total:.2f}")
    else:
        lines.append("tier_pnl_usd: -")
        lines.append("flat_pnl_usd: -")
    return lines


def _study_table(store: Store, cfg: Settings, *, first_only: bool) -> list[str]:
    rows = _settled(store, first_only=first_only)
    lines = []
    for bucket in _BUCKETS:
        for hold in cfg.holds:
            values = [
                _study_bps(bucket, float(row["gross_bps"]))
                for row in rows
                if row["bucket"] == bucket and row["hold"] == hold and row["gross_bps"] is not None
            ]
            lines.append(_format_study(bucket, hold, values))
    return lines


def _study_bps(bucket: str, gross: float) -> float:
    if bucket == "fade_green":
        return -gross
    return gross


def _settled(store: Store, *, first_only: bool) -> list[sqlite3.Row]:
    sql = "SELECT * FROM trades WHERE status='settled'"
    if first_only:
        sql += " AND first_per_coin_day=1"
    return list(store.conn.execute(sql))


def _stats(rows: list[sqlite3.Row], n_skip: int) -> _Stats:
    gross = [float(row["gross_bps"]) for row in rows if row["gross_bps"] is not None]
    funded = [row for row in rows if int(row["funding_complete"] or 0) == 1]
    nets = [float(row["net_funding_bps"]) for row in funded if row["net_funding_bps"] is not None]
    maes = [float(row["mae_bps"]) for row in rows if row["mae_bps"] is not None]
    tiers = [float(row["tier_pnl"]) for row in rows if row["tier_pnl"] is not None]
    flats = [float(row["flat_pnl"]) for row in rows if row["flat_pnl"] is not None]
    return _Stats(
        n=len(gross),
        n_skip=n_skip,
        n_funded=len(nets),
        median=_median(gross),
        mean=_mean(gross),
        hit=_hit(gross),
        net_med=_median(nets),
        worst_mae=max(maes) if maes else None,
        tier_pnl=sum(tiers) if tiers else None,
        flat_pnl=sum(flats) if flats else None,
    )


class _Stats:
    def __init__(
        self,
        n: int,
        n_skip: int,
        n_funded: int,
        median: float | None,
        mean: float | None,
        hit: float | None,
        net_med: float | None,
        worst_mae: float | None,
        tier_pnl: float | None,
        flat_pnl: float | None,
    ) -> None:
        self.n = n
        self.n_skip = n_skip
        self.n_funded = n_funded
        self.median = median
        self.mean = mean
        self.hit = hit
        self.net_med = net_med
        self.worst_mae = worst_mae
        self.tier_pnl = tier_pnl
        self.flat_pnl = flat_pnl


def _format(bucket: str, hold: str, stat: _Stats) -> str:
    return (
        f"{bucket:<12} {hold:<5} {stat.n:>6} {stat.n_skip:>6} {stat.n_funded:>8} "
        f"{_num(stat.median):>10} {_num(stat.mean):>10} {_num(stat.hit):>8} "
        f"{_num(stat.net_med):>12} {_num(stat.worst_mae):>10} "
        f"{_num(stat.tier_pnl, 2):>12} {_num(stat.flat_pnl, 2):>12}"
    )


def _format_study(bucket: str, hold: str, values: list[float]) -> str:
    return (
        f"{bucket:<12} {hold:<5} {len(values):>6} {_num(_median(values)):>10} "
        f"{_num(_mean(values)):>10} {_num(_hit(values)):>8}"
    )


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    return float(statistics.median(values))


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return float(statistics.fmean(values))


def _hit(values: list[float]) -> float | None:
    if not values:
        return None
    return 100.0 * sum(value > 0 for value in values) / len(values)


def _num(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "-"
    return f"{value:.{digits}f}"


def _equity_lines(store: Store, cfg: Settings) -> list[str]:
    lines = [
        "Each hold is its own sub-book with its own open-notional cap.",
    ]
    for hold in cfg.holds:
        row = store.conn.execute(
            "SELECT COALESCE(SUM(tier_pnl), 0) FROM trades WHERE hold=? AND status='settled'",
            (hold,),
        ).fetchone()
        realized = 0.0 if row is None or row[0] is None else float(row[0])
        equity = cfg.book_equity_usd + realized
        lines.append(f"book_equity_{hold}: {equity:.2f}")
    return lines


def _skip_count(store: Store, bucket: str, hold: str, *, first_only: bool) -> int:
    sql = "SELECT COUNT(*) FROM trades WHERE bucket=? AND hold=? AND skip_reason='cap'"
    args: list[object] = [bucket, hold]
    if first_only:
        sql += " AND first_per_coin_day=1"
    row = store.conn.execute(sql, args).fetchone()
    if row is None or row[0] is None:
        return 0
    return int(row[0])


def _sum_pnl(conn: sqlite3.Connection, column: str) -> float:
    if column not in {"tier_pnl", "flat_pnl"}:
        raise ValueError(column)
    row = conn.execute(
        f"SELECT COALESCE(SUM({column}), 0) FROM trades WHERE status='settled'"
    ).fetchone()
    if row is None or row[0] is None:
        return 0.0
    return float(row[0])


def _scalar(conn: sqlite3.Connection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    if row is None or row[0] is None:
        return 0
    return int(row[0])
