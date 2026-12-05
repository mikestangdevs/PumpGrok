"""Decimal helpers. Prices, sizes, fees, and equity stay Decimal."""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal

ZERO = Decimal(0)
ONE = Decimal(1)


def d(value: object) -> Decimal:
    """Parse a JSON or config value without accepting a binary float."""
    if isinstance(value, float):
        raise TypeError("float is not a price or money type")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or value is None:
        raise TypeError("missing decimal value")
    return Decimal(str(value))


def s(value: Decimal) -> str:
    """Fixed-point text for logs and the ledger."""
    return format(value, "f")


def floor_size(qty: Decimal, sz_decimals: int) -> Decimal:
    """Round a size down to the asset size increment."""
    if sz_decimals < 0:
        raise ValueError("sz_decimals")
    quantum = ONE.scaleb(-sz_decimals)
    return qty.quantize(quantum, rounding=ROUND_DOWN)
