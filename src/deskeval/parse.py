"""Timestamps stored as ISO text or epoch milliseconds."""

from __future__ import annotations

from datetime import UTC, datetime

_MS_CUTOFF = 10**11


def parse_time(value: object) -> datetime:
    """Parse a ledger timestamp into an aware UTC datetime."""
    if isinstance(value, bool):
        raise TypeError("time is not a boolean")
    if isinstance(value, (int, float)):
        return _from_ms(int(value))
    text = str(value).strip()
    if not text:
        raise ValueError("empty time")
    if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
        return _from_ms(int(text))
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _from_ms(raw: int) -> datetime:
    ms = raw * 1000 if abs(raw) < _MS_CUTOFF else raw
    return datetime.fromtimestamp(ms / 1000, tz=UTC)
