"""Replay S1 exits against a paper-funnel ledger and print S1 versus S0.

    uv run python scripts/replay_s1_exits.py --ledger var/paper_funnel.sqlite

The baseline rows are not rewritten. Positions without marks are skipped.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pumpgrok.funnel.config import FunnelConfig, FunnelConfigError, load_funnel_config
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.replay_s1 import ReplayRow, render_comparison, simulate_s1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay S1 exits against S0 marks")
    parser.add_argument("--ledger", default="var/paper_funnel.sqlite")
    parser.add_argument("--config", default=None)
    args = parser.parse_args(argv)
    try:
        cfg = load_funnel_config(args.config)
    except FunnelConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    path = Path(args.ledger)
    if not path.is_file():
        print(f"paper funnel ledger: no file yet at {path}")
        return 0
    print(render_ledger(path, cfg).rstrip("\n"))
    return 0


def render_ledger(path: Path, cfg: FunnelConfig) -> str:
    """Compare S0 closes that have a mark path with an S1 simulation."""
    ledger = Ledger.read(path, config_version=cfg.config_version, count_versions=cfg.count_versions)
    rows: list[ReplayRow] = []
    try:
        for pos in ledger.closed_positions():
            marks = ledger.price_path(pos.position_id, pos.mint, pos.opened_ms)
            if not marks:
                continue
            simulated = simulate_s1(pos, marks, cfg)
            rows.append(
                ReplayRow(pos.position_id, pos.mint, pos.realized_pnl_usd, simulated, len(marks))
            )
    finally:
        ledger.close()
    return render_comparison(rows, equity=cfg.paper_equity_usd)


if __name__ == "__main__":
    raise SystemExit(main())
