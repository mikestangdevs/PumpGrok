"""Kill switch for the paper funnel.

The env name is the desk's existing ``PUMPGROK_KILLSWITCH`` (unknown
``PUMPGROK_*`` names are refused at startup). The file is the same latch
the rest of the desk reads, ``var/desk/KILLSWITCH``, unless the threshold
file points somewhere else. Either source stops new entries and flattens.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

__all__ = ["kill_switch_engaged"]


def kill_switch_engaged(path: Path, environ: Mapping[str, str] | None = None) -> bool:
    """True when the env latch or the file latch is set."""
    env: Mapping[str, str] = os.environ if environ is None else environ
    if _env_on(env.get("PUMPGROK_KILLSWITCH")):
        return True
    return path.is_file()


def _env_on(raw: str | None) -> bool:
    # Same rule as pumpgrok.risk.killswitch.env_engaged.
    return raw is not None and raw.strip() not in ("", "0", "false")
