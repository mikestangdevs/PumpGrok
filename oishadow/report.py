"""Text reports. Gross bps are the hypothetical short. Study-signed bps are separate."""

from __future__ import annotations

import sqlite3
import statistics

from oishadow.config import Settings
from oishadow.store import Store
from oishadow.timing import round_trip_fee_bps

_BUCKETS = ("fade_green", "cont_red")
_HEAD = (
    f"{'bucket':<12} {'hold':<5} {'n':>6} {'n_funded':>8} {'median':>10} {'mean':>10} "
    f"{'hit%':>8} {'net_fund_med':>12} {'worst_mae':>10} {'paper_pnl':>12}"
)


def render_report(store: Store, cfg: Settings) -> str:
    lines = [_preamble(store, cfg), "", "all settled trades", _HEAD]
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
    pnl_row = conn.execute(
        "SELECT COALESCE(SUM(pnl_usd), 0) FROM trades "
        "WHERE status='settled' AND pnl_usd IS NOT NULL"
    ).fetchone()
    pnl = 0.0 if pnl_row is None else float(pnl_row[0])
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
            f"paper_pnl_usd: {pnl:.2f}",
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
            f"notional_usd: {cfg.notional_usd:.2f}",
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
            "paper_pnl: sum of notional * (gross + funding - fee) / 10000 on funded rows",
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
    pnl_total = 0.0
    funded_any = False
    for bucket in _BUCKETS:
        for hold in cfg.holds:
            chosen = [row for row in rows if row["bucket"] == bucket and row["hold"] == hold]
            stat = _stats(chosen)
            lines.append(_format(bucket, hold, stat))
            if stat.pnl is not None:
                pnl_total += stat.pnl
                funded_any = True
    total = f"{pnl_total:.2f}" if funded_any else "-"
    lines.append(f"paper_pnl_usd: {total}")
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


def _stats(rows: list[sqlite3.Row]) -> _Stats:
    gross = [float(row["gross_bps"]) for row in rows if row["gross_bps"] is not None]
    funded = [row for row in rows if int(row["funding_complete"] or 0) == 1]
    nets = [float(row["net_funding_bps"]) for row in funded if row["net_funding_bps"] is not None]
    maes = [float(row["mae_bps"]) for row in rows if row["mae_bps"] is not None]
    pnls = [float(row["pnl_usd"]) for row in funded if row["pnl_usd"] is not None]
    return _Stats(
        n=len(gross),
        n_funded=len(nets),
        median=_median(gross),
        mean=_mean(gross),
        hit=_hit(gross),
        net_med=_median(nets),
        worst_mae=max(maes) if maes else None,
        pnl=sum(pnls) if pnls else None,
    )


class _Stats:
    def __init__(
        self,
        n: int,
        n_funded: int,
        median: float | None,
        mean: float | None,
        hit: float | None,
        net_med: float | None,
        worst_mae: float | None,
        pnl: float | None,
    ) -> None:
        self.n = n
        self.n_funded = n_funded
        self.median = median
        self.mean = mean
        self.hit = hit
        self.net_med = net_med
        self.worst_mae = worst_mae
        self.pnl = pnl


def _format(bucket: str, hold: str, stat: _Stats) -> str:
    return (
        f"{bucket:<12} {hold:<5} {stat.n:>6} {stat.n_funded:>8} {_num(stat.median):>10} "
        f"{_num(stat.mean):>10} {_num(stat.hit):>8} {_num(stat.net_med):>12} "
        f"{_num(stat.worst_mae):>10} {_num(stat.pnl, 2):>12}"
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


def _scalar(conn: sqlite3.Connection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    if row is None or row[0] is None:
        return 0
    return int(row[0])
