"""Dollar-neutral cross-sectional momentum. Closed bars only.

Long the top winners and short the bottom losers in equal notional. A short
candle history is used when it still covers `min_bars`; thinner names are left
out. Macro and liquidation freezes are decided by the caller.
"""

from __future__ import annotations

from decimal import Decimal

from .book import walk_book
from .decimals import ZERO, floor_size
from .indicators import closed_candles
from .margin import liquidation_price, maintenance_required, tier_max_leverage
from .models import Book, Candle, Level, Plan, Position, Tier

HOUR_MS = 3_600_000


def bucket_id(now_ms: int, hours: int) -> int:
    return now_ms // (hours * HOUR_MS)


def bucket_due(last: int | None, pending: bool, now_ms: int, hours: int) -> bool:
    """True on the first run, after a freeze, or when a new cadence bar has closed."""
    if hours < 1:
        return False
    if last is None or pending:
        return True
    return bucket_id(now_ms, hours) > last


def trailing_return(
    candles: list[Candle],
    now_ms: int,
    lookback_bars: int,
    min_bars: int,
    bar_ms: int = HOUR_MS,
) -> Decimal | None:
    """Return of the last closed window. Shorter history is kept if it has `min_bars`."""
    closed = closed_candles(candles, now_ms, bar_ms)
    if min_bars < 2 or len(closed) < min_bars:
        return None
    window = closed[-lookback_bars:] if lookback_bars > 0 else closed
    if len(window) < 2:
        return None
    start = window[0].close
    end = window[-1].close
    if start <= 0:
        return None
    return (end - start) / start


def select_sides(
    returns: dict[str, Decimal],
    top_k: int,
    bottom_k: int,
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """Long the highest returns and short the lowest. Overlap means the book is too small."""
    if top_k < 1 or bottom_k < 1 or len(returns) < top_k + bottom_k:
        return None
    ranked = sorted(returns, key=lambda coin: (returns[coin], coin))
    shorts = tuple(ranked[:bottom_k])
    longs = tuple(ranked[-top_k:])
    if set(shorts) & set(longs):
        return None
    return longs, shorts


def same_membership(
    positions: dict[str, Position],
    longs: tuple[str, ...],
    shorts: tuple[str, ...],
) -> bool:
    desired = {(coin, 1) for coin in longs} | {(coin, -1) for coin in shorts}
    current = {(coin, pos.side) for coin, pos in positions.items()}
    return desired == current


def leg_notional(equity: Decimal, side_fraction: Decimal, names: int) -> Decimal:
    """Notional of one name so the side totals `side_fraction` of equity."""
    if names < 1 or equity <= 0 or side_fraction <= 0:
        return ZERO
    return equity * side_fraction / Decimal(names)


def flat_cash(book: Book, marks: dict[str, Decimal], taker_rate: Decimal) -> Decimal:
    """Cash after closing every position at the mark, charging the taker fee."""
    cash = book.cash
    for pos in book.positions.values():
        mark = marks.get(pos.coin, pos.entry)
        pnl = Decimal(pos.side) * (mark - pos.entry) * pos.qty
        fee = abs(mark * pos.qty) * taker_rate
        raw = pos.isolated_margin + pnl - fee
        if raw > 0:
            cash += raw
    return cash


def plan_leg(
    *,
    side: int,
    notional: Decimal,
    levels: tuple[Level, ...],
    sz_decimals: int,
    leverage: int,
    tiers: tuple[Tier, ...],
    cash: Decimal,
    taker_rate: Decimal,
    max_slippage_bps: Decimal,
    min_fill_ratio: Decimal,
) -> tuple[Plan | None, str]:
    """Size one leg from target notional and walk the shown book. Taker fee."""
    if notional <= 0 or not levels or levels[0].px <= 0:
        return None, "notional"
    qty = floor_size(notional / levels[0].px, sz_decimals)
    if qty <= 0:
        return None, "size_below_increment"
    walked = walk_book(
        levels,
        qty,
        levels[0].px,
        max_slippage_bps,
        min_fill_ratio,
        force=False,
    )
    if walked is None:
        return None, "book_depth"
    filled = floor_size(walked.qty, sz_decimals)
    if filled <= 0:
        return None, "size_below_increment"
    fill_notional = walked.vwap * filled
    cap = tier_max_leverage(tiers, fill_notional)
    if leverage > cap:
        return None, "leverage_above_asset_max"
    margin = fill_notional / Decimal(leverage)
    fee = fill_notional * taker_rate
    if margin + fee > cash or margin <= 0:
        return None, "margin_exceeds_cash"
    if maintenance_required(walked.vwap, filled, tiers) >= margin:
        return None, "margin_inside_maintenance"
    liq = liquidation_price(side, walked.vwap, filled, margin, tiers)
    # The momentum book exits on the rebalance, not on an ATR stop. The stored
    # stop sits on the liquidation price so a later signal-exit cannot fire.
    return (
        Plan(
            qty=filled,
            vwap=walked.vwap,
            stop=liq,
            liq=liq,
            margin=margin,
            fee=fee,
            notional=fill_notional,
        ),
        "open",
    )
