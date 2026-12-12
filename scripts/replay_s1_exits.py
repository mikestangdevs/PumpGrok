"""Replay S1 exits against a paper-funnel ledger and print S1 versus S0.

    uv run python scripts/replay_s1_exits.py --ledger var/paper_funnel.sqlite

The baseline rows are not rewritten. Only positions with ``position_marks``
are replayed. The default counts ``cfg.config_version``. ``--include-legacy``
adds ``cfg.count_versions``.
"""

from __future__ import annotations

import sys

from pumpgrok.funnel.replay_s1 import run_replay


def main(argv: list[str] | None = None) -> int:
    code, text = run_replay(argv)
    print(text, end="", file=sys.stderr if code == 2 else sys.stdout)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
