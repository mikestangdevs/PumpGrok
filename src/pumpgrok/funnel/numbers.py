"""Decimal helpers for the paper funnel. Prices and ratios stay Decimal."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

__all__ = ["clean_symbol", "parse_decimal"]


def parse_decimal(value: object) -> Decimal | None:
    """Parse a JSON string, int, or Decimal. Floats are refused."""
    parsed: Decimal | None = None
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, int) and not isinstance(value, bool):
        parsed = Decimal(value)
    elif isinstance(value, str):
        parsed = _decimal_text(value)
    return parsed


def _decimal_text(value: str) -> Decimal | None:
    text = value.strip().rstrip("%")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def clean_symbol(value: object) -> str:
    """ASCII symbol, capped, so reports stay plain text."""
    raw = value if isinstance(value, str) else ""
    cleaned = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in raw)
    cleaned = " ".join(cleaned.split())
    return (cleaned or "?")[:32]
