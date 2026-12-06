"""Read-only measurement report. It does not open a write connection and does not trade."""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

__all__ = ["render_measure_report"]


def render_measure_report(path: Path) -> str:
    """ASCII summary of mark lag, websocket gaps, and flat-versus-shadow slippage."""
    if not path.is_file():
        return f"measure report: no ledger at {path}\n"
    uri = "file:" + quote(path.resolve().as_posix()) + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return _render(connection)
    finally:
        connection.close()


def _render(connection: sqlite3.Connection) -> str:
    names = _tables(connection)
    lines = ["PumpGrok measurement report", "read only"]
    lines.extend(_mark_lines(connection, names))
    lines.extend(_gap_lines(connection, names))
    lines.extend(_shadow_lines(connection, names))
    return "\n".join(lines) + "\n"


def _tables(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(row[0]) for row in rows}


def _mark_lines(connection: sqlite3.Connection, names: set[str]) -> list[str]:
    lines = ["position marks:"]
    if "position_marks" not in names or "trades" not in names:
        lines.append("  table not created")
        return lines
    sells = connection.execute(
        """
        SELECT id, position_id, mint, symbol, reason, epoch_ms, fill_price
        FROM trades WHERE side = 'sell' ORDER BY epoch_ms, id
        """
    ).fetchall()
    latencies: list[int] = []
    gaps: list[int] = []
    lags: list[int] = []
    if not sells:
        lines.append("  closes: 0")
    for sell in sells:
        lines.append(_close_line(connection, sell, latencies, gaps, lags))
    mark_count = connection.execute("SELECT COUNT(*) AS n FROM position_marks").fetchone()
    total = int(mark_count["n"]) if mark_count is not None else 0
    lines.append(
        f"  marks: {total} median_latency_ms: {_median(latencies)}"
        f" median_poll_gap_ms: {_median(gaps)} median_close_lag_ms: {_median(lags)}"
    )
    return lines


def _close_line(
    connection: sqlite3.Connection,
    sell: sqlite3.Row,
    latencies: list[int],
    gaps: list[int],
    lags: list[int],
) -> str:
    close_ms = int(sell["epoch_ms"])
    marks = connection.execute(
        """
        SELECT poll_ms, poll_ts, price_usd, latency_ms, price_change
        FROM position_marks
        WHERE position_id = ? AND poll_ms <= ?
        ORDER BY poll_ms DESC
        LIMIT 2
        """,
        (str(sell["position_id"]), close_ms),
    ).fetchall()
    if not marks:
        return (
            f"  {sell['position_id']} {sell['symbol']} {sell['reason']}"
            f" close_ms={close_ms} mark=none"
        )
    last = marks[0]
    lag = close_ms - int(last["poll_ms"])
    lags.append(lag)
    latency = last["latency_ms"]
    if latency is not None:
        latencies.append(int(latency))
    cadence = "n/a"
    prev_price = "n/a"
    if len(marks) == 2:
        cadence_ms = int(last["poll_ms"]) - int(marks[1]["poll_ms"])
        gaps.append(cadence_ms)
        cadence = str(cadence_ms)
        prev_price = _cell(marks[1]["price_usd"])
    return (
        f"  {sell['position_id']} {sell['symbol']} {sell['reason']}"
        f" close_ms={close_ms} lag_ms={lag} latency_ms={_cell(latency)}"
        f" price={_cell(last['price_usd'])} prev_price={prev_price}"
        f" poll_gap_ms={cadence} price_change={_cell(last['price_change'])}"
    )


def _gap_lines(connection: sqlite3.Connection, names: set[str]) -> list[str]:
    lines = ["websocket gaps:"]
    if "ws_gaps" not in names:
        lines.append("  table not created")
        return lines
    row = connection.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(duration_ms), 0) AS total FROM ws_gaps"
    ).fetchone()
    count = int(row["n"]) if row is not None else 0
    total = int(row["total"]) if row is not None else 0
    missed = 0
    if "missed_migrations" in names:
        found = connection.execute("SELECT COUNT(*) AS n FROM missed_migrations").fetchone()
        missed = int(found["n"]) if found is not None else 0
    lines.append(f"  gaps: {count} total_duration_ms: {total} missed_migrations: {missed}")
    return lines


def _shadow_lines(connection: sqlite3.Connection, names: set[str]) -> list[str]:
    lines = ["shadow exits:"]
    if "shadow_exits" not in names:
        lines.append("  table not created")
        return lines
    rows = connection.execute(
        """
        SELECT flat_slippage_bps, quote_out_amount, quote_impact_bps, delta_bps,
               delta_price, delta_proceeds_usd
        FROM shadow_exits
        """
    ).fetchall()
    quoted = [row for row in rows if row["quote_out_amount"] or row["quote_impact_bps"]]
    impacts = _numbers(quoted, "quote_impact_bps")
    deltas = _numbers(quoted, "delta_bps")
    prices = _numbers(rows, "delta_price")
    proceeds = _numbers(rows, "delta_proceeds_usd")
    flat_values = _numbers(rows, "flat_slippage_bps")
    lines.append(
        f"  exits: {len(rows)} quoted: {len(quoted)} null_quote: {len(rows) - len(quoted)}"
    )
    lines.append(
        f"  mean_flat_slippage_bps: {_mean(flat_values)} mean_quote_impact_bps: {_mean(impacts)}"
    )
    lines.append(
        f"  mean_delta_bps: {_mean(deltas)} mean_delta_price: {_mean(prices)}"
        f" mean_delta_proceeds_usd: {_mean(proceeds)}"
    )
    return lines


def _cell(value: object) -> str:
    if value is None or value == "":
        return "null"
    return str(value)


def _numbers(rows: list[sqlite3.Row], key: str) -> list[Decimal]:
    found: list[Decimal] = []
    for row in rows:
        value = _dec(row[key])
        if value is not None:
            found.append(value)
    return found


def _dec(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _median(values: list[int]) -> str:
    if not values:
        return "n/a"
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return str(ordered[mid])
    return str((ordered[mid - 1] + ordered[mid]) // 2)


def _mean(values: list[Decimal]) -> str:
    if not values:
        return "n/a"
    return format(sum(values, start=Decimal(0)) / Decimal(len(values)), "f")
