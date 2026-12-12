"""Plain values shared by the paper engine."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Tier:
    lower_bound: Decimal
    max_leverage: int


@dataclass(frozen=True)
class Candle:
    t: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass(frozen=True)
class Level:
    px: Decimal
    sz: Decimal


@dataclass(frozen=True)
class Asset:
    name: str
    sz_decimals: int
    tiers: tuple[Tier, ...]
    mark: Decimal
    oracle: Decimal
    funding: Decimal
    open_interest: Decimal


@dataclass(frozen=True)
class Walk:
    qty: Decimal
    vwap: Decimal
    notional: Decimal
    remainder: Decimal


@dataclass(frozen=True)
class Plan:
    qty: Decimal
    vwap: Decimal
    stop: Decimal
    liq: Decimal
    margin: Decimal
    fee: Decimal
    notional: Decimal


@dataclass(frozen=True)
class Assessment:
    trend: str
    entry: str
    quiet: bool
    crowded: str
    extended: str
    atr: Decimal | None
    range_pos: Decimal | None
    reasons: tuple[str, ...]
    event_tag: str = ""
    macro_gate: str = ""


@dataclass
class Position:
    coin: str
    side: int
    qty: Decimal
    entry: Decimal
    stop: Decimal
    liq: Decimal
    leverage: int
    isolated_margin: Decimal
    initial_margin: Decimal
    fees: Decimal
    funding: Decimal
    opened_ts: str
    opened_ms: int
    last_funding_hour: int
    config_version: str
    config_hash: str
    row_id: int | None = None


# Ledger ids for the extra books. They are not leverage.
WIDE_VARIANT = 103
CONFIRM_VARIANT = 104
XSMOM_VARIANT = 105
MAKER_VARIANT = 106


@dataclass
class Book:
    leverage: int
    cash: Decimal
    realized: Decimal
    positions: dict[str, Position]
    day_key: str
    day_start_equity: Decimal
    halt_reason: str
    tag: str = ""
    strategy: str = "baseline"
    book_id: int = 0
    stop_multiple: Decimal | None = None
    trail: bool = False
    confirm_4h: bool = False
    trail_multiple: Decimal | None = None
    trail_arm: Decimal = Decimal(0)
    entries_enabled: bool = True
    reserved: Decimal = Decimal(0)
    # Signal books use the EMA entry. The momentum book rebalances instead.
    signal_entries: bool = True
    # False keeps liquidation and the kill switch, and skips regime, trail, and stale.
    signal_exits: bool = True
    maker_first: bool = False
    allow_same_side_replace: bool = True

    def variant_key(self) -> int:
        """Ledger id. Baseline books keep the leverage integer."""
        return self.book_id or self.leverage
