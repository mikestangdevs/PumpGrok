"""Refresh ``sleeve_books.halted`` for one UTC day. Paper blotter only.

Does not place an order, read a key, or change the baseline book. The session
does the same write on its next poll. This entry point sets the flag now.

    .venv/bin/python -m pumpgrok.funnel.sleeve_halt --day 2026-12-13
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import replace
from pathlib import Path

from pumpgrok.cli.errors import _say
from pumpgrok.funnel.config import FunnelConfigError, load_funnel_config
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.sleeve_runner import note_sleeve_book

__all__ = ["main"]

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def main(argv: list[str] | None = None) -> int:
    """Write each enabled sleeve's day pnl and halt flag. Returns a process code."""
    parser = argparse.ArgumentParser(description="Refresh paper sleeve halt flags for one UTC day.")
    parser.add_argument("--day", required=True, help="UTC bot day YYYY-MM-DD")
    parser.add_argument("--ledger", default="", help="blotter path, default from the config")
    parser.add_argument("--config", default=None, help="threshold file, default the packaged one")
    args = parser.parse_args(argv)
    day = str(args.day)
    if _DAY.fullmatch(day) is None:
        _say(sys.stderr, "usage error: --day must be YYYY-MM-DD")
        return 1
    try:
        cfg = load_funnel_config(args.config)
    except FunnelConfigError as exc:
        _say(sys.stderr, f"config error: {exc}")
        return 1
    if args.ledger:
        cfg = replace(cfg, ledger_path=Path(str(args.ledger)))
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    try:
        positions = ledger.open_positions()
        for sleeve in cfg.sleeves:
            if not sleeve.enabled:
                continue
            halted = note_sleeve_book(ledger, cfg, sleeve, positions, day)
            pnl = ledger.realized_for(day, sleeve.config_version)
            flag = "1" if halted else "0"
            _say(
                sys.stdout,
                f"{sleeve.sleeve_id} {sleeve.config_version} day_pnl={pnl} halted={flag}",
            )
    finally:
        ledger.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
