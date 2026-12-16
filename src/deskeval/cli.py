"""``deskeval report`` command. Reads ledgers and writes a report to stdout."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from deskeval.errors import LedgerError
from deskeval.ledgers import read_hlpaper, read_oishadow, read_pumpgrok
from deskeval.metrics import evaluate_desk
from deskeval.models import DeskData, DeskOutcome
from deskeval.readonly import open_readonly
from deskeval.render import render_json, render_text

_READERS = {
    "pumpgrok": read_pumpgrok,
    "hlpaper": read_hlpaper,
    "oishadow": read_oishadow,
}


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, evaluate the ledgers that exist, and print the report."""
    args = _parser().parse_args(argv)
    outcomes = (
        _one("pumpgrok", args.pumpgrok),
        _one("hlpaper", args.hlpaper),
        _one("oishadow", args.oishadow),
    )
    text = render_json(outcomes) if args.json else render_text(outcomes)
    sys.stdout.write(text)
    if any(item.status == "error" for item in outcomes):
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deskeval",
        description=(
            "Read-only evaluation of paper ledgers. Does not trade and does not fetch prices."
        ),
    )
    report = parser.add_subparsers(dest="command", required=True).add_parser("report")
    report.add_argument("--pumpgrok", type=Path, default=None)
    report.add_argument("--hlpaper", type=Path, default=None)
    report.add_argument("--oishadow", type=Path, default=None)
    report.add_argument("--json", action="store_true")
    return parser


def _one(desk: str, path: Path | None) -> DeskOutcome:
    if path is None or not path.is_file():
        shown = None if path is None else str(path)
        return DeskOutcome(desk, shown, "skipped", "missing ledger", ())
    conn: sqlite3.Connection | None = None
    try:
        conn = open_readonly(path)
        data = _READERS[desk](conn, path)
    except (PermissionError, LedgerError, sqlite3.Error) as exc:
        return DeskOutcome(desk, str(path), "error", str(exc), ())
    except FileNotFoundError:
        return DeskOutcome(desk, str(path), "skipped", "missing ledger", ())
    finally:
        if conn is not None:
            conn.close()
    return _ok(data)


def _ok(data: DeskData) -> DeskOutcome:
    books = evaluate_desk(data)
    reason = "no books" if not books else "ok"
    return DeskOutcome(data.desk, data.path, "ok", reason, books)
