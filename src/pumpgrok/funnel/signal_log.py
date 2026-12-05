"""Write received calls into the blotter and fill forward prices from marks.

Weights in the threshold file are not rewritten here. A caller sample can be
recomputed once it has the configured number of calls.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Judgement, Mark, Position
from pumpgrok.funnel.signals import SignalSource
from pumpgrok.funnel.smart_wallets import current_wallet_book


class _Marker(Protocol):
    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None: ...


__all__ = ["record_signal_calls", "update_signal_outcomes"]


def record_signal_calls(signal: SignalSource, ledger: Ledger, *, ts: str, now_ms: int) -> None:
    """Append every call drained from the source. The gate result is separate."""
    for call in signal.take_calls():
        ledger.add_signal_call(
            caller=call.caller,
            mint=call.mint,
            ts=ts,
            epoch_ms=now_ms,
            configured_weight=call.weight,
        )
    for hit in current_wallet_book().take_hits():
        ledger.add_smart_hit(
            wallet=hit.wallet,
            mint=hit.mint,
            ts=ts,
            epoch_ms=now_ms,
            selling=hit.selling,
        )


async def update_signal_outcomes(
    feed: _Marker,
    ledger: Ledger,
    cfg: FunnelConfig,
    judgements: list[Judgement],
    positions: list[Position],
    *,
    ts: str,
    now_ms: int,
) -> None:
    """Store the latest paper price for mints that have a logged call."""
    seen = _seen_prices(judgements, positions)
    for mint, price in seen.items():
        ledger.mark_signal_mint(mint, price, ts, now_ms)
    due = ledger.signal_mints_due(
        now_ms, cfg.signal_outcome_poll_seconds, cfg.signal_max_outcome_marks
    )
    for mint in due:
        if mint in seen:
            continue
        mark = await feed.mark(mint, want_creator=False)
        marked = None if mark is None else mark.price_usd
        if marked is not None and marked > 0:
            ledger.mark_signal_mint(mint, marked, ts, now_ms)


def _seen_prices(judgements: list[Judgement], positions: list[Position]) -> dict[str, Decimal]:
    seen: dict[str, Decimal] = {}
    for pos in positions:
        if pos.last_price > 0:
            seen[pos.mint] = pos.last_price
    for item in judgements:
        price = item.facts.price_usd
        if price is not None and price > 0:
            seen[item.facts.mint] = price
    return seen
