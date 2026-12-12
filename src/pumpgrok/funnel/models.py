"""Paper-funnel facts, positions, and marks. Money fields are Decimal."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

__all__ = [
    "ExitOrder",
    "GateResult",
    "Judgement",
    "Mark",
    "PollStats",
    "Position",
    "TokenFacts",
    "Trade",
]


@dataclass(frozen=True)
class TokenFacts:
    """One mint, as observed. None means the source did not say."""

    mint: str
    symbol: str
    mint_revoked: bool | None
    freeze_revoked: bool | None
    lp_locked_pct: Decimal | None
    lp_kind: str
    top10_holder_pct: Decimal | None
    insider_network_pct: Decimal | None
    volume_m5_usd: Decimal | None
    volume_h1_usd: Decimal | None
    liquidity_usd: Decimal | None
    price_usd: Decimal | None
    creator: str | None
    creator_holder_pct: Decimal | None
    rugged: bool | None
    danger_risks: tuple[str, ...]
    buys_m5: int | None = None
    sells_m5: int | None = None
    buys_h1: int | None = None
    sells_h1: int | None = None
    runup_pct: Decimal | None = None
    age_seconds: int | None = None
    pair_created_ms: int | None = None
    honeypot_flagged: bool | None = None
    largest_holder_pct: Decimal | None = None
    quote_reserve_sol: Decimal | None = None
    decimals: int | None = None
    total_holders: int | None = None
    insider_group_size: int | None = None
    creator_token_count: int | None = None
    token_flags: str = ""
    h24_pct: Decimal | None = None
    lp_issue: str = ""
    insider_state: str = ""
    graph_insiders: int | None = None
    deepest_pool_usd: Decimal | None = None
    onchain_quote_sol: Decimal | None = None
    top10_with_pool_pct: Decimal | None = None
    onchain_lp_burned: bool | None = None
    smart_wallets_inside: int | None = None
    smart_wallets_selling: int | None = None
    social_text: str = ""


@dataclass(frozen=True)
class GateResult:
    """passed is true only when reasons is empty."""

    passed: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Mark:
    """A refresh of an open position. None fields are not a pass."""

    price_usd: Decimal | None
    liquidity_usd: Decimal | None
    creator_holder_pct: Decimal | None
    rugged: bool | None
    buys_m5: int | None = None
    sells_m5: int | None = None
    top_holder_pct: Decimal | None = None
    lp_locked_pct: Decimal | None = None
    dex_status: int | None = None
    pair_present: bool | None = None
    holders: tuple[tuple[str, Decimal], ...] = ()
    latency_ms: int | None = None
    pair_created_at: int | None = None
    price_change: str = ""
    price_native: Decimal | None = None
    quote_reserve_sol: Decimal | None = None


@dataclass
class Position:
    """One paper position. Mutated as marks and fills arrive."""

    position_id: str
    mint: str
    symbol: str
    status: str
    opened_ts: str
    opened_ms: int
    closed_ts: str
    tokens_original: Decimal
    tokens_remaining: Decimal
    cost_usd_original: Decimal
    cost_usd_remaining: Decimal
    entry_price: Decimal
    entry_liquidity_usd: Decimal
    last_price: Decimal
    peak_price: Decimal
    creator: str
    creator_pct_entry: Decimal
    creator_pct_now: Decimal
    creator_checked_ms: int
    realized_pnl_usd: Decimal
    last_reason: str
    stages_done: int = 1
    entry_top_holder_pct: Decimal = Decimal(0)
    entry_lp_locked_pct: Decimal = Decimal(0)
    config_version: str = ""
    empty_pair_streak: int = 0
    entry_quote_reserve_sol: Decimal = Decimal(0)
    last_liquidity_usd: Decimal = Decimal(0)
    last_quote_reserve_sol: Decimal = Decimal(0)
    sample_ms: int = 0


@dataclass(frozen=True)
class Trade:
    """One paper fill. pnl_usd is None on a buy."""

    position_id: str
    mint: str
    symbol: str
    side: str
    ts: str
    epoch_ms: int
    size_usd: Decimal
    fill_price: Decimal
    token_amount: Decimal
    fee_usd: Decimal
    slippage_usd: Decimal
    pnl_usd: Decimal | None
    reason: str


@dataclass(frozen=True)
class ExitOrder:
    """Sell ``tokens`` at ``mid_price``. stale means the mid is the last mark.

    ``slippage_bps`` overrides the flat config slippage for this sell.
    """

    reason: str
    tokens: Decimal
    mid_price: Decimal
    stale: bool
    slippage_bps: int | None = None


@dataclass
class Judgement:
    """Gate result plus the signal weight when, and only when, gates passed."""

    facts: TokenFacts
    passed: bool
    reasons: tuple[str, ...]
    weight: Decimal | None
    opened: bool = False
    skip: str = ""


@dataclass(frozen=True)
class PollStats:
    """One unattended poll, for the operator line."""

    discovered: int
    evaluated: int
    opened: int
    closed: int
    open_positions: int
    halted: bool
    kill: bool
