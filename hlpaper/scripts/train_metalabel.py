#!/usr/bin/env python3
"""Offline CPU meta-labeler over hlpaper.sqlite.

LightGBM is used when the optional `ml` extra is installed. Otherwise the same
walk-forward report is produced by the pure-Python logistic fit. This script
does not download weights and does not place orders.
"""

from __future__ import annotations

from hlpaper.ml.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
