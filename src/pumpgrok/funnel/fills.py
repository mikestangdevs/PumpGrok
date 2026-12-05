"""Paper fills. 125 bps a side is 2.5 percent round trip before slippage."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

__all__ = ["BuyFill", "SellFill", "buy_fill", "scaled_slippage_bps", "sell_fill"]


@dataclass(frozen=True)
class BuyFill:
    """Cash spent is the whole ticket. Tokens are what remains after the fee."""

    fill_price: Decimal
    tokens: Decimal
    fee_usd: Decimal
    slippage_usd: Decimal
    cost_usd: Decimal


@dataclass(frozen=True)
class SellFill:
    """Proceeds are gross minus the sell fee. pnl is proceeds minus cost."""

    fill_price: Decimal
    tokens: Decimal
    proceeds_usd: Decimal
    fee_usd: Decimal
    slippage_usd: Decimal
    pnl_usd: Decimal


def scaled_slippage_bps(
    slippage_bps: int,
    liquidity_usd: Decimal | None,
    *,
    below_usd: Decimal,
    cap_bps: int,
) -> int:
    """Keep the configured slippage while the pool is at least below_usd.

    A thinner pool scales slippage up in proportion to  below_usd / depth, and
    never past cap_bps. The entry floor stays above below_usd unless the file
    is edited.
    """
    if liquidity_usd is None or liquidity_usd <= 0 or liquidity_usd >= below_usd:
        return slippage_bps
    scaled = (Decimal(slippage_bps) * below_usd / liquidity_usd).to_integral_value()
    capped = min(Decimal(cap_bps), max(Decimal(slippage_bps), scaled))
    return int(capped)


def _rates(fee_bps: int, slippage_bps: int) -> tuple[Decimal, Decimal]:
    fee = Decimal(fee_bps) / Decimal(10_000)
    slip = Decimal(slippage_bps) / Decimal(10_000)
    return fee, slip


def buy_fill(ticket_usd: Decimal, mid: Decimal, fee_bps: int, slippage_bps: int) -> BuyFill:
    """Buy at mid plus slippage. The fee is taken from the ticket before the swap."""
    fee_rate, slip = _rates(fee_bps, slippage_bps)
    fill_price = mid * (Decimal(1) + slip)
    fee = ticket_usd * fee_rate
    net = ticket_usd - fee
    tokens = net / fill_price
    slippage_usd = net - (tokens * mid)
    return BuyFill(fill_price, tokens, fee, slippage_usd, ticket_usd)


def sell_fill(
    tokens: Decimal,
    mid: Decimal,
    cost_usd: Decimal,
    fee_bps: int,
    slippage_bps: int,
) -> SellFill:
    """Sell at mid minus slippage, then take the fee from the proceeds."""
    fee_rate, slip = _rates(fee_bps, slippage_bps)
    fill_price = mid * (Decimal(1) - slip)
    gross = tokens * fill_price
    fee = gross * fee_rate
    proceeds = gross - fee
    slippage_usd = (tokens * mid) - gross
    return SellFill(fill_price, tokens, proceeds, fee, slippage_usd, proceeds - cost_usd)
