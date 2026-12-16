"""``python -m deskeval`` entry point."""

from __future__ import annotations

import sys

from deskeval.cli import main

if __name__ == "__main__":
    sys.exit(main())
