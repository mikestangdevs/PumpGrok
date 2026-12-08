#!/usr/bin/env python3
"""Read-only paper measurement report.

Prints, from var/paper_funnel.sqlite (or --ledger):

- per close: poll-to-fill lag, DexScreener latency, and the previous mark
- websocket gap count, total gap time, and missed-migration count
- flat 100 bps fill versus the Jupiter shadow quote

The script opens the database read-only. It does not migrate, write, or trade.

Usage:
    uv run python scripts/measure_report.py
    uv run python scripts/measure_report.py --ledger var/paper_funnel.sqlite
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pumpgrok.funnel.measure_report import render_measure_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only paper measurement report")
    parser.add_argument(
        "--ledger",
        default="var/paper_funnel.sqlite",
        help="path to the paper funnel sqlite file",
    )
    args = parser.parse_args(argv)
    sys.stdout.write(render_measure_report(Path(args.ledger)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
