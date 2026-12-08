"""Values for EMA features, key levels, and tagged outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class EmaSnapshot:
    timeframe: str
    price: Decimal
    atr: Decimal | None
    ema9: Decimal | None
    ema20: Decimal | None
    ema200: Decimal | None
    dist9_pct: Decimal | None
    dist20_pct: Decimal | None
    dist200_pct: Decimal | None
    dist9_atr: Decimal | None
    dist20_atr: Decimal | None
    dist200_atr: Decimal | None
    stack: str
    slope9: Decimal | None
    slope20: Decimal | None
    slope200: Decimal | None


@dataclass(frozen=True)
class KeyLevel:
    kind: str
    price: Decimal
    timeframe: str


@dataclass(frozen=True)
class Touch:
    timeframe: str
    level_type: str
    level_px: Decimal
    kind: str
    side: str
    bar_t: int
    close_px: Decimal


@dataclass(frozen=True)
class TaggedOutcome:
    timeframe: str
    level_type: str
    level_px: Decimal
    side: str
    bar_t: int
    outcome: str
    lookahead_bars: int
