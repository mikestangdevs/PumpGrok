"""Rows the readers hand to the statistics, and the printed report."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class Close:
    """One closed paper trade, net of the fees and slippage the ledger stored."""

    pnl: Decimal
    fee: Decimal
    slippage: Decimal
    basis: Decimal
    closed_at: datetime
    config_version: str


@dataclass(frozen=True)
class BookSample:
    """One sleeve, variant, or hold sub-book, still unsummarized."""

    desk: str
    book: str
    closes: tuple[Close, ...]
    configured_version: str | None
    benchmark: Decimal | None
    benchmark_note: str
    reconciliation: str
    mismatches: tuple[str, ...]


@dataclass(frozen=True)
class DeskData:
    """Every book found in one ledger, plus the trial versions that apply to all of them."""

    desk: str
    path: str
    books: tuple[BookSample, ...]
    versions: frozenset[str]


@dataclass(frozen=True)
class BookReport:
    """Metrics for one book. Money stays ``Decimal``. Probabilities stay ``float``."""

    desk: str
    book: str
    closes: int
    expectancy: Decimal | None
    expectancy_without_top3: Decimal | None
    max_drawdown: Decimal | None
    sharpe_per_close: float | None
    trials: int
    dsr: float | None
    survives_trials: str
    expectancy_cost_2x: Decimal | None
    expectancy_cost_3x: Decimal | None
    cost_stress_2x: str
    cost_stress_3x: str
    drift: str
    drift_p: float | None
    benchmark_note: str
    benchmark: Decimal | None
    reconciliation: str
    mismatches: tuple[str, ...]


@dataclass(frozen=True)
class DeskOutcome:
    """One ledger's contribution to the report, including a skip or a read error."""

    desk: str
    path: str | None
    status: str
    reason: str
    books: tuple[BookReport, ...]
