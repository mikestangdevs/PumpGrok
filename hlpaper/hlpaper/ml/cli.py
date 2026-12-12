"""Command line for the offline meta-labeler. Reads a ledger. Places no orders."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..decimals import d
from ..ledger import Ledger
from .labels import BarrierSpec
from .train import evaluate_ledger


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    path = Path(args.ledger)
    if not path.is_file():
        sys.stderr.write("hlpaper ml: ledger is missing\n")
        return 2
    thresholds = tuple(float(part) for part in str(args.thresholds).split(",") if part)
    if not thresholds:
        sys.stderr.write("hlpaper ml: thresholds are empty\n")
        return 2
    spec = BarrierSpec(
        stop_atr=d(args.stop_atr),
        trail_atr=d(args.trail_atr),
        trail_arm_atr=d(args.trail_arm_atr),
        max_hold_bars=int(args.max_hold_hours),
        taker_rate=d(args.taker_rate),
    )
    candles = Path(args.candles) if args.candles else None
    ledger = Ledger(path, "ml", "ml")
    try:
        report = evaluate_ledger(
            ledger,
            spec=spec,
            candles_csv=candles,
            n_splits=int(args.folds),
            embargo_bars=int(args.embargo_bars),
            thresholds=thresholds,
        )
    finally:
        ledger.close()
    if report.samples == 0:
        sys.stderr.write("hlpaper ml: no labeled samples\n")
        return 2
    sys.stdout.write("\n".join(report.lines()) + "\n")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hlpaper-ml")
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--candles", default="")
    parser.add_argument("--folds", type=int, default=4)
    parser.add_argument("--embargo-bars", type=int, default=48)
    parser.add_argument("--stop-atr", default="1.5")
    parser.add_argument("--trail-atr", default="1.5")
    parser.add_argument("--trail-arm-atr", default="1.0")
    parser.add_argument("--max-hold-hours", type=int, default=48)
    parser.add_argument("--taker-rate", default="0.00045")
    parser.add_argument("--thresholds", default="0.5,0.55,0.6")
    return parser
