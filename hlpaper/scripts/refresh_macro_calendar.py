#!/usr/bin/env python3
"""Refresh config/macro_calendar.yaml from official public feeds.

A source that fails to fetch or parse keeps the rows already in the YAML file.
If every source fails, the file is not rewritten. This does not scrape MarketWatch.
"""

from __future__ import annotations

import sys
from pathlib import Path

from hlpaper.macro_fetch import main

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    if len(sys.argv) == 1:
        raise SystemExit(main([str(root / "config" / "macro_calendar.yaml")]))
    raise SystemExit(main(sys.argv[1:]))
