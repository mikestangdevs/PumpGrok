"""Open a sqlite ledger so the connection cannot commit a write."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

from deskeval.errors import LedgerError

_PROBE = "CREATE TABLE deskeval_write_probe (id INTEGER)"
_REFUSAL = "refusing to open a ledger writable"

_PRAGMA = {
    "alerts": "PRAGMA table_info(alerts)",
    "candles": "PRAGMA table_info(candles)",
    "decisions": "PRAGMA table_info(decisions)",
    "evaluations": "PRAGMA table_info(evaluations)",
    "positions": "PRAGMA table_info(positions)",
    "price_ticks": "PRAGMA table_info(price_ticks)",
    "sleeve_books": "PRAGMA table_info(sleeve_books)",
    "tape_candles": "PRAGMA table_info(tape_candles)",
    "trades": "PRAGMA table_info(trades)",
}


def open_readonly(path: Path) -> sqlite3.Connection:
    """Open ``path`` with a ``mode=ro`` URI and refuse the handle if a write succeeds.

    A write probe runs inside a transaction that is always rolled back. A read-only
    file rejects the probe. A writable file accepts it, the transaction is undone,
    and this function raises ``PermissionError`` without leaving the probe table.
    """
    resolved = _plain_file(path)
    uri = "file:" + quote(resolved.as_posix(), safe="/") + "?mode=ro"
    if "mode=ro" not in uri:
        raise PermissionError(_REFUSAL)
    conn = sqlite3.connect(uri, uri=True)
    try:
        _refuse_if_writable(conn)
        conn.execute("PRAGMA query_only = ON")
        locked = conn.execute("PRAGMA query_only").fetchone()
        if locked is None or int(locked[0]) != 1:
            raise PermissionError(_REFUSAL)
        conn.row_factory = sqlite3.Row
    except Exception:
        conn.close()
        raise
    return conn


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    """True when ``name`` is a table in this file."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Column names for a known paper-ledger table."""
    sql = _PRAGMA.get(table)
    if sql is None:
        raise KeyError(table)
    return {str(row[1]) for row in conn.execute(sql)}


def require_columns(cols: set[str], *names: str, ledger: str) -> None:
    """Raise ``LedgerError`` naming every required column that is absent."""
    missing = [name for name in names if name not in cols]
    if not missing:
        return
    joined = ", ".join(missing)
    raise LedgerError(f"schema does not match the {ledger} paper ledger: missing {joined}")


def _plain_file(path: Path) -> Path:
    text = str(path)
    if text.startswith("file:"):
        raise PermissionError(_REFUSAL)
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    return resolved


def _refuse_if_writable(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN")
    try:
        conn.execute(_PROBE)
    except sqlite3.OperationalError:
        conn.execute("ROLLBACK")
        return
    conn.execute("ROLLBACK")
    raise PermissionError(_REFUSAL)
