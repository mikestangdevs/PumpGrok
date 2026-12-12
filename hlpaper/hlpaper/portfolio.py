"""Per-variant cash, isolated margin, and paper PnL."""

from __future__ import annotations

from decimal import Decimal

from .decimals import ZERO
from .margin import maintenance_required
from .models import Book, Plan, Position, Tier


def fresh_book(leverage: int, equity: Decimal) -> Book:
    return Book(
        leverage=leverage,
        cash=equity,
        realized=ZERO,
        positions={},
        day_key="",
        day_start_equity=equity,
        halt_reason="",
    )


def unrealized(pos: Position, mark: Decimal) -> Decimal:
    return Decimal(pos.side) * (mark - pos.entry) * pos.qty


def book_equity(book: Book, marks: dict[str, Decimal]) -> Decimal:
    total = book.cash + book.reserved
    for coin, pos in book.positions.items():
        mark = marks.get(coin, pos.entry)
        total += pos.isolated_margin + unrealized(pos, mark)
    return total


def book_unrealized(book: Book, marks: dict[str, Decimal]) -> Decimal:
    total = ZERO
    for coin, pos in book.positions.items():
        total += unrealized(pos, marks.get(coin, pos.entry))
    return total


def open_position(
    book: Book,
    plan: Plan,
    coin: str,
    side: int,
    ts: str,
    opened_ms: int,
    hour: int,
    config_version: str,
    config_hash: str,
    *,
    cash_reserved: bool = False,
) -> Position:
    if not cash_reserved:
        book.cash -= plan.margin + plan.fee
    pos = Position(
        coin=coin,
        side=side,
        qty=plan.qty,
        entry=plan.vwap,
        stop=plan.stop,
        liq=plan.liq,
        leverage=book.leverage,
        isolated_margin=plan.margin,
        initial_margin=plan.margin,
        fees=plan.fee,
        funding=ZERO,
        opened_ts=ts,
        opened_ms=opened_ms,
        last_funding_hour=hour,
        config_version=config_version,
        config_hash=config_hash,
    )
    book.positions[coin] = pos
    return pos


def apply_funding(pos: Position, payment: Decimal, hour: int) -> None:
    """`payment` is positive when the position pays. It comes out of isolated margin."""
    pos.isolated_margin -= payment
    pos.funding += payment
    pos.last_funding_hour = hour


def settle_close(
    book: Book, coin: str, exit_px: Decimal, exit_fee: Decimal
) -> tuple[Decimal, bool]:
    """Close at a book price. Loss beyond isolated margin is clamped (backstop)."""
    pos = book.positions.pop(coin)
    price_pnl = Decimal(pos.side) * (exit_px - pos.entry) * pos.qty
    raw = pos.isolated_margin + price_pnl - exit_fee
    clamped = raw < 0
    credit = raw if raw > 0 else ZERO
    book.cash += credit
    realized = credit - pos.initial_margin - pos.fees
    book.realized += realized
    return realized, clamped


def margin_breached(pos: Position, mark: Decimal, tiers: tuple[Tier, ...]) -> bool:
    if pos.isolated_margin <= 0:
        return True
    return pos.isolated_margin <= maintenance_required(mark, pos.qty, tiers)


def trail_armed(pos: Position, mark: Decimal, atr_value: Decimal | None, arm: Decimal) -> bool:
    """True once price has moved `arm` ATRs in favor. Zero arm trails immediately."""
    if atr_value is None or atr_value <= 0 or mark <= 0:
        return False
    if arm <= 0:
        return True
    favor = (mark - pos.entry) * Decimal(pos.side)
    return favor >= atr_value * arm


def is_stale(
    pos: Position,
    trend: str,
    mark: Decimal,
    now_ms: int,
    max_hold_ms: int,
) -> bool:
    """A flat or underwater position held past max_hold. Winners with the trend stay."""
    if max_hold_ms <= 0 or now_ms - pos.opened_ms < max_hold_ms:
        return False
    if trend == "flat":
        return True
    return unrealized(pos, mark) <= 0


def slot_block_reason(
    positions: dict[str, Position],
    new_side: int,
    max_open: int,
    max_per_side: int,
) -> str:
    """Why a new entry cannot take a slot. Empty string means a slot is free."""
    if max_per_side > 0:
        same = sum(1 for pos in positions.values() if pos.side == new_side)
        if same >= max_per_side and len(positions) < max_open:
            return "side_cap"
    if len(positions) >= max_open:
        return "max_positions"
    if max_per_side > 0:
        same = sum(1 for pos in positions.values() if pos.side == new_side)
        if same >= max_per_side:
            return "side_cap"
    return ""


def choose_release(
    positions: dict[str, Position],
    trends: dict[str, str],
    now_ms: int,
    new_side: int,
    *,
    max_open: int,
    max_per_side: int,
    max_hold_ms: int,
    replace_flat: bool,
    allow_same_side_replace: bool = True,
) -> tuple[str, str] | None:
    """Coin to close so `new_side` can enter, and the close reason.

    Flat-trend positions are the first choice: the thesis is gone and the slot
    is only occupied because a flat regime holds. If every slot is the opposite
    side and the oldest position is past max_hold, rotate that one so a regime
    shift is not stuck behind multi-day same-side winners.
    """
    if slot_block_reason(positions, new_side, max_open, max_per_side) == "":
        return None
    if replace_flat:
        flats = [pos for pos in positions.values() if trends.get(pos.coin) == "flat"]
        if not allow_same_side_replace:
            flats = [pos for pos in flats if pos.side != new_side]
        if flats:
            oldest = min(flats, key=lambda pos: (pos.opened_ms, pos.coin))
            return oldest.coin, "replace"
    same = [pos for pos in positions.values() if pos.side == new_side]
    if max_hold_ms > 0 and positions and not same:
        oldest = min(positions.values(), key=lambda pos: (pos.opened_ms, pos.coin))
        if now_ms - oldest.opened_ms >= max_hold_ms:
            return oldest.coin, "rotate"
    return None


def tighten_stop(
    pos: Position, mark: Decimal, atr_value: Decimal | None, multiple: Decimal
) -> bool:
    """Move a trail stop toward price. A looser candidate is ignored."""
    if atr_value is None or atr_value <= 0 or multiple <= 0 or mark <= 0:
        return False
    dist = atr_value * multiple
    if pos.side == 1:
        candidate = mark - dist
        if candidate > pos.stop:
            pos.stop = candidate
            return True
        return False
    candidate = mark + dist
    if candidate < pos.stop:
        pos.stop = candidate
        return True
    return False


def exit_kind(pos: Position, mark: Decimal, trend: str, breached: bool) -> str | None:
    """Why a position should leave, or None to hold. Flat trend does not exit."""
    if breached or _mark_through_liq(pos, mark):
        return "liquidation"
    if _mark_through_stop(pos, mark):
        return "stop"
    if pos.side == 1 and trend == "short":
        return "regime"
    if pos.side == -1 and trend == "long":
        return "regime"
    return None


def _mark_through_liq(pos: Position, mark: Decimal) -> bool:
    if pos.side == 1:
        return mark <= pos.liq
    return mark >= pos.liq


def _mark_through_stop(pos: Position, mark: Decimal) -> bool:
    if pos.side == 1:
        return mark <= pos.stop
    return mark >= pos.stop


def update_halt(book: Book, equity: Decimal, day_key: str, halt_pct: Decimal, kill: bool) -> None:
    if book.day_key != day_key:
        book.day_key = day_key
        book.day_start_equity = equity
        if book.halt_reason == "daily_loss":
            book.halt_reason = ""
    if kill:
        book.halt_reason = "kill"
        return
    if book.halt_reason == "kill":
        book.halt_reason = ""
    start = book.day_start_equity
    if start > 0 and (start - equity) / start >= halt_pct:
        book.halt_reason = "daily_loss"
