"""Map an explicit hold-duration estimate onto timeframe weights."""

from __future__ import annotations

from decimal import Decimal

SCALP = "scalp"
SWING = "swing"
ORDERS_BASELINE_VERSION = "2026-12-05.1"


def parse_duration(text: str) -> int:
    """Parse `15m`, `4h`, `1d`, or `1w` into seconds."""
    raw = text.strip().lower()
    if len(raw) < 2 or not raw[:-1].isdigit():
        raise ValueError(f"duration {text!r}")
    count = int(raw[:-1])
    mult = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
    unit = raw[-1]
    if count < 1 or unit not in mult:
        raise ValueError(f"duration {text!r}")
    return count * mult[unit]


def hold_class(hold_seconds: int, scalp_max_seconds: int) -> str:
    """Scalps are holds of `scalp_max_seconds` or less. Longer holds are swings."""
    if hold_seconds <= scalp_max_seconds:
        return SCALP
    return SWING


def timeframe_weight(
    timeframe: str,
    klass: str,
    scalp: dict[str, Decimal],
    swing: dict[str, Decimal],
) -> Decimal:
    table = scalp if klass == SCALP else swing
    return table.get(timeframe, Decimal(0))
