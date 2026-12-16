"""Read the three paper ledgers. Every query is a SELECT."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from deskeval.benchmark import (
    btc_series,
    coin_series,
    epoch_ms,
    equal_weight,
    window_return,
)
from deskeval.confighist import hl_versions, oi_versions, pump_history
from deskeval.errors import LedgerError
from deskeval.models import BookSample, Close, DeskData
from deskeval.parse import parse_time
from deskeval.readonly import columns, has_table, require_columns

_DUST = Decimal("0.000000001")
_BPS = Decimal(10000)
_VERSION_SQL = {
    "alerts": "SELECT DISTINCT config_version FROM alerts",
    "decisions": "SELECT DISTINCT config_version FROM decisions",
    "evaluations": "SELECT DISTINCT config_version FROM evaluations",
    "positions": "SELECT DISTINCT config_version FROM positions",
    "sleeve_books": "SELECT DISTINCT config_version FROM sleeve_books",
    "trades": "SELECT DISTINCT config_version FROM trades",
}
_HL_NAMES = {103: "wide", 104: "4h", 105: "xsmom", 106: "maker"}


def read_pumpgrok(conn: sqlite3.Connection, path: Path) -> DeskData:
    """Sleeves S0, S1, ... from closed positions and the trade journal."""
    _require_pump(conn)
    file_versions, sleeves, s0_versions, s0_current = pump_history(path)
    sleeves = _merge_sleeve_books(conn, sleeves)
    versions = file_versions | _versions(
        conn, ("positions", "trades", "evaluations", "sleeve_books")
    )
    positions = list(conn.execute("SELECT * FROM positions"))
    trades = list(conn.execute("SELECT * FROM trades"))
    books = _pump_books(positions, trades, sleeves, s0_versions, s0_current)
    return DeskData("pumpgrok", str(path), books, frozenset(versions))


def read_hlpaper(conn: sqlite3.Connection, path: Path) -> DeskData:
    """One book per leverage or research variant."""
    _require_hl(conn)
    file_versions, current = hl_versions(path)
    versions = file_versions | _versions(conn, ("positions", "trades", "decisions"))
    positions = list(conn.execute("SELECT * FROM positions"))
    trades = list(conn.execute("SELECT * FROM trades"))
    series = btc_series(conn)
    books = _hl_books(positions, trades, current, series)
    return DeskData("hlpaper", str(path), books, frozenset(versions))


def read_oishadow(conn: sqlite3.Connection, path: Path) -> DeskData:
    """4h and 24h holds, each split into a tiered book and a flat book."""
    _require_oi(conn)
    file_versions, current = oi_versions(path)
    versions = file_versions | _versions(conn, ("trades", "alerts"))
    rows = list(conn.execute("SELECT * FROM trades"))
    books = _oi_books(conn, rows, current)
    return DeskData("oishadow", str(path), books, frozenset(versions))


def _require_pump(conn: sqlite3.Connection) -> None:
    if not has_table(conn, "positions") or not has_table(conn, "trades"):
        raise LedgerError("schema does not match the pumpgrok paper ledger")
    require_columns(
        columns(conn, "positions"),
        "position_id",
        "status",
        "realized_pnl_usd",
        "closed_ts",
        ledger="pumpgrok",
    )
    require_columns(
        columns(conn, "trades"),
        "position_id",
        "side",
        "fee_usd",
        "slippage_usd",
        "token_amount",
        ledger="pumpgrok",
    )


def _require_hl(conn: sqlite3.Connection) -> None:
    if not has_table(conn, "positions") or not has_table(conn, "trades"):
        raise LedgerError("schema does not match the hlpaper paper ledger")
    require_columns(
        columns(conn, "positions"),
        "variant",
        "coin",
        "status",
        "realized_pnl",
        "closed_ts",
        "fees",
        "qty",
        "entry_px",
        ledger="hlpaper",
    )
    require_columns(
        columns(conn, "trades"),
        "variant",
        "coin",
        "action",
        "fee",
        "ts",
        ledger="hlpaper",
    )


def _require_oi(conn: sqlite3.Connection) -> None:
    if not has_table(conn, "trades"):
        raise LedgerError("schema does not match the oishadow paper ledger")
    require_columns(
        columns(conn, "trades"),
        "hold",
        "status",
        "tier_pnl",
        "flat_pnl",
        "exit_ms",
        "hl_coin",
        ledger="oishadow",
    )


def _versions(conn: sqlite3.Connection, tables: tuple[str, ...]) -> set[str]:
    found: set[str] = set()
    for table in tables:
        if not has_table(conn, table) or "config_version" not in columns(conn, table):
            continue
        sql = _VERSION_SQL[table]
        found.update(_version(row[0]) for row in conn.execute(sql))
    return found


def _merge_sleeve_books(conn: sqlite3.Connection, sleeves: dict[str, str]) -> dict[str, str]:
    merged = dict(sleeves)
    if not has_table(conn, "sleeve_books"):
        return merged
    cols = columns(conn, "sleeve_books")
    if not {"config_version", "sleeve_id"} <= cols:
        return merged
    for row in conn.execute("SELECT config_version, sleeve_id FROM sleeve_books"):
        merged[_version(row["config_version"])] = str(row["sleeve_id"])
    return merged


def _pump_books(
    positions: list[sqlite3.Row],
    trades: list[sqlite3.Row],
    sleeves: dict[str, str],
    s0_versions: set[str],
    s0_current: str | None,
) -> tuple[BookSample, ...]:
    costs = _pump_costs(trades)
    journal = _pump_journal(trades)
    status: dict[str, str] = {}
    book_of: dict[str, str] = {}
    closes: dict[str, list[Close]] = {}
    for row in positions:
        pid = str(row["position_id"])
        version = _row_version(row)
        book = _pump_book_name(version, sleeves, s0_versions)
        status[pid] = str(row["status"])
        book_of[pid] = book
        if str(row["status"]) != "closed":
            continue
        fee, slip = costs.get(pid, (Decimal(0), Decimal(0)))
        basis = _decimal(row["cost_usd_original"]) if _has(row, "cost_usd_original") else Decimal(0)
        closes.setdefault(book, []).append(
            Close(
                pnl=_decimal(row["realized_pnl_usd"]),
                fee=fee,
                slippage=slip,
                basis=basis,
                closed_at=_time(row["closed_ts"], pid),
                config_version=version,
            )
        )
    for pid, version in journal.versions.items():
        book_of.setdefault(pid, _pump_book_name(version, sleeves, s0_versions))
    names = set(closes) | set(book_of.values())
    samples = [
        _pump_sample(
            name,
            found=closes.get(name, []),
            book_of=book_of,
            status=status,
            journal=journal,
            sleeves=sleeves,
            s0_current=s0_current,
        )
        for name in names
    ]
    return tuple(sorted(samples, key=lambda sample: _pump_sort(sample.book)))


def _pump_sample(
    name: str,
    *,
    found: list[Close],
    book_of: dict[str, str],
    status: dict[str, str],
    journal: _Journal,
    sleeves: dict[str, str],
    s0_current: str | None,
) -> BookSample:
    mismatches = _pump_mismatches(name, book_of, status, journal)
    note = "n/a"
    return BookSample(
        desk="pumpgrok",
        book=name,
        closes=tuple(found),
        configured_version=_pump_configured(name, sleeves, s0_current),
        benchmark=None,
        benchmark_note=note,
        reconciliation="mismatch" if mismatches else "ok",
        mismatches=tuple(mismatches),
    )


def _pump_costs(trades: list[sqlite3.Row]) -> dict[str, tuple[Decimal, Decimal]]:
    fees: dict[str, Decimal] = {}
    slips: dict[str, Decimal] = {}
    for row in trades:
        pid = str(row["position_id"])
        fees[pid] = fees.get(pid, Decimal(0)) + _decimal(row["fee_usd"])
        slips[pid] = slips.get(pid, Decimal(0)) + _decimal(row["slippage_usd"])
    return {pid: (fees[pid], slips[pid]) for pid in fees}


class _Journal:
    def __init__(self) -> None:
        self.bought: dict[str, Decimal] = {}
        self.sold: dict[str, Decimal] = {}
        self.versions: dict[str, str] = {}


def _pump_journal(trades: list[sqlite3.Row]) -> _Journal:
    journal = _Journal()
    for row in trades:
        pid = str(row["position_id"])
        side = str(row["side"])
        amount = _decimal(row["token_amount"])
        if side == "buy":
            journal.bought[pid] = journal.bought.get(pid, Decimal(0)) + amount
        elif side == "sell":
            journal.sold[pid] = journal.sold.get(pid, Decimal(0)) + amount
        journal.versions.setdefault(pid, _row_version(row))
    return journal


def _pump_mismatches(
    book: str,
    book_of: dict[str, str],
    status: dict[str, str],
    journal: _Journal,
) -> list[str]:
    ids = {pid for pid, owner in book_of.items() if owner == book}
    ids.update(
        pid for pid, version_book in _journal_books(journal, book_of) if version_book == book
    )
    found: list[str] = []
    for pid in sorted(ids):
        implied = _implied_open(journal, pid)
        listed = status.get(pid) == "open"
        if implied and not listed:
            found.append(f"journal open {pid} missing from open positions")
        elif listed and not implied:
            found.append(f"open position {pid} is flat in the journal")
    return found


def _journal_books(journal: _Journal, book_of: dict[str, str]) -> list[tuple[str, str]]:
    return [(pid, book_of[pid]) for pid in journal.versions if pid in book_of]


def _implied_open(journal: _Journal, pid: str) -> bool:
    bought = journal.bought.get(pid, Decimal(0))
    sold = journal.sold.get(pid, Decimal(0))
    return bought - sold > _DUST


def _pump_book_name(version: str, sleeves: dict[str, str], s0_versions: set[str]) -> str:
    mapped = sleeves.get(version)
    if mapped is not None:
        return mapped
    if version in s0_versions or version == "unversioned":
        return "s0"
    return version


def _pump_configured(book: str, sleeves: dict[str, str], s0_current: str | None) -> str | None:
    if book == "s0":
        return s0_current
    for version, sleeve in sleeves.items():
        if sleeve == book:
            return version
    return None


def _pump_sort(name: str) -> tuple[int, int, str]:
    if name.startswith("s") and name[1:].isdigit():
        return (0, int(name[1:]), name)
    return (1, 0, name)


def _hl_books(
    positions: list[sqlite3.Row],
    trades: list[sqlite3.Row],
    current: str | None,
    series: list[tuple[int, Decimal]],
) -> tuple[BookSample, ...]:
    exit_fees = _hl_exit_fees(trades)
    by_variant: dict[int, list[sqlite3.Row]] = {}
    for row in positions:
        by_variant.setdefault(int(row["variant"]), []).append(row)
    for row in trades:
        by_variant.setdefault(int(row["variant"]), [])
    samples: list[BookSample] = []
    for variant in sorted(by_variant):
        samples.append(
            _hl_sample(
                variant,
                positions=by_variant[variant],
                trades=trades,
                exit_fees=exit_fees,
                current=current,
                series=series,
            )
        )
    return tuple(samples)


def _hl_sample(
    variant: int,
    *,
    positions: list[sqlite3.Row],
    trades: list[sqlite3.Row],
    exit_fees: dict[tuple[int, str, str], Decimal],
    current: str | None,
    series: list[tuple[int, Decimal]],
) -> BookSample:
    closes = tuple(_hl_close(row, exit_fees) for row in positions if str(row["status"]) == "closed")
    note, benchmark = _hl_benchmark(closes, series)
    mismatches = _hl_mismatches(variant, positions, trades)
    return BookSample(
        desk="hlpaper",
        book=_hl_name(variant),
        closes=closes,
        configured_version=current,
        benchmark=benchmark,
        benchmark_note=note,
        reconciliation="mismatch" if mismatches else "ok",
        mismatches=tuple(mismatches),
    )


def _hl_close(row: sqlite3.Row, exit_fees: dict[tuple[int, str, str], Decimal]) -> Close:
    variant = int(row["variant"])
    coin = str(row["coin"])
    closed = str(row["closed_ts"])
    fee = _decimal(row["fees"]) + exit_fees.get((variant, coin, closed), Decimal(0))
    qty = _decimal(row["qty"])
    entry = _decimal(row["entry_px"])
    return Close(
        pnl=_decimal(row["realized_pnl"]),
        fee=fee,
        slippage=Decimal(0),
        basis=abs(qty * entry),
        closed_at=_time(closed, f"{variant}:{coin}"),
        config_version=_row_version(row),
    )


def _hl_exit_fees(trades: list[sqlite3.Row]) -> dict[tuple[int, str, str], Decimal]:
    fees: dict[tuple[int, str, str], Decimal] = {}
    for row in trades:
        if str(row["action"]) != "close":
            continue
        key = (int(row["variant"]), str(row["coin"]), str(row["ts"]))
        fees[key] = fees.get(key, Decimal(0)) + _decimal(row["fee"])
    return fees


def _hl_mismatches(
    variant: int,
    positions: list[sqlite3.Row],
    trades: list[sqlite3.Row],
) -> list[str]:
    net: dict[str, int] = {}
    for row in trades:
        if int(row["variant"]) != variant:
            continue
        action = str(row["action"])
        if action not in {"open", "close"}:
            continue
        coin = str(row["coin"])
        net[coin] = net.get(coin, 0) + (1 if action == "open" else -1)
    listed: dict[str, int] = {}
    for row in positions:
        if str(row["status"]) == "open":
            coin = str(row["coin"])
            listed[coin] = listed.get(coin, 0) + 1
    coins = sorted(set(net) | set(listed))
    found: list[str] = []
    for coin in coins:
        opens = net.get(coin, 0)
        count = listed.get(coin, 0)
        if opens != count:
            found.append(f"journal net {opens} for {coin} but open table has {count}")
    return found


def _hl_benchmark(
    closes: tuple[Close, ...],
    series: list[tuple[int, Decimal]],
) -> tuple[str, Decimal | None]:
    if len(closes) < 1:
        return "skipped (no price data)", None
    start = epoch_ms(min(close.closed_at for close in closes))
    end = epoch_ms(max(close.closed_at for close in closes))
    result = window_return(series, start, end)
    if result is None:
        return "skipped (no price data)", None
    return "btc buy-and-hold", result


def _hl_name(variant: int) -> str:
    named = _HL_NAMES.get(variant)
    if named is not None:
        return named
    return f"{variant}x"


def _oi_books(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    current: str | None,
) -> tuple[BookSample, ...]:
    holds = sorted({str(row["hold"]) for row in rows}, key=_hold_key)
    samples: list[BookSample] = []
    for hold in holds:
        group = [row for row in rows if str(row["hold"]) == hold]
        samples.append(_oi_sample(conn, hold, "tiered", group, current))
        samples.append(_oi_sample(conn, hold, "flat", group, current))
    return tuple(sample for sample in samples if sample.closes)


def _oi_sample(
    conn: sqlite3.Connection,
    hold: str,
    kind: str,
    rows: list[sqlite3.Row],
    current: str | None,
) -> BookSample:
    chosen = [row for row in rows if _oi_settled(row, kind)]
    closes = tuple(_oi_close(row, kind) for row in chosen)
    note, benchmark = _oi_benchmark(conn, chosen, closes)
    return BookSample(
        desk="oishadow",
        book=f"{hold}-{kind}",
        closes=closes,
        configured_version=current,
        benchmark=benchmark,
        benchmark_note=note,
        reconciliation="skipped (no open-positions table)",
        mismatches=(),
    )


def _oi_settled(row: sqlite3.Row, kind: str) -> bool:
    if str(row["status"]) != "settled":
        return False
    if kind == "tiered":
        if row["tier_pnl"] is None:
            return False
        reason = row["skip_reason"] if _has(row, "skip_reason") else None
        return reason is None or str(reason) == ""
    return row["flat_pnl"] is not None


def _oi_close(row: sqlite3.Row, kind: str) -> Close:
    notional_name = "tier_notional" if kind == "tiered" else "flat_notional"
    pnl_name = "tier_pnl" if kind == "tiered" else "flat_pnl"
    notional = _decimal(row[notional_name]) if _has(row, notional_name) else Decimal(0)
    fee_bps = _decimal(row["fee_bps"]) if _has(row, "fee_bps") else Decimal(0)
    return Close(
        pnl=_decimal(row[pnl_name]),
        fee=notional * fee_bps / _BPS,
        slippage=Decimal(0),
        basis=notional,
        closed_at=_time_ms(int(row["exit_ms"]), _oi_label(row)),
        config_version=_row_version(row),
    )


def _oi_label(row: sqlite3.Row) -> str:
    if _has(row, "msg_id") and row["msg_id"] is not None:
        return str(row["msg_id"])
    if _has(row, "hold"):
        return str(row["hold"])
    return "trade"


def _oi_benchmark(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    closes: tuple[Close, ...],
) -> tuple[str, Decimal | None]:
    if not closes:
        return "skipped (no price data)", None
    start = epoch_ms(min(close.closed_at for close in closes))
    end = epoch_ms(max(close.closed_at for close in closes))
    benchmark = equal_weight(_coin_returns(conn, rows, start, end))
    if benchmark is None:
        return "skipped (no price data)", None
    return "coins buy-and-hold", benchmark


def _coin_returns(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    start: int,
    end: int,
) -> list[Decimal]:
    found: list[Decimal] = []
    for coin in sorted({str(row["hl_coin"]) for row in rows}):
        result = window_return(coin_series(conn, coin), start, end)
        if result is not None:
            found.append(result)
    return found


def _hold_key(hold: str) -> tuple[int, str]:
    if hold.endswith("h") and hold[:-1].isdigit():
        return (int(hold[:-1]), hold)
    return (10**9, hold)


def _version(value: object) -> str:
    if value is None:
        return "unversioned"
    text = str(value).strip()
    return text or "unversioned"


def _has(row: sqlite3.Row, column: str) -> bool:
    return column in set(row.keys())


def _row_version(row: sqlite3.Row) -> str:
    if not _has(row, "config_version"):
        return "unversioned"
    return _version(row["config_version"])


def _decimal(value: object) -> Decimal:
    if value is None or value == "":
        return Decimal(0)
    return Decimal(str(value))


def _time(value: object, label: str) -> datetime:
    try:
        return parse_time(value)
    except (TypeError, ValueError) as exc:
        raise LedgerError(f"unreadable close time on {label}") from exc


def _time_ms(value: int, label: str) -> datetime:
    return _time(value, label)
