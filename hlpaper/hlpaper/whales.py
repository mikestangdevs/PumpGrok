"""Shadow whale features. They are logged and studied. They never size or gate a trade."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

from .decimals import ZERO, d


@dataclass
class WhalePos:
    coin: str
    signed_notional: Decimal
    liq: Decimal | None


@dataclass
class WhaleBook:
    queue: list[str] = field(default_factory=list)
    cursor: int = 0
    watched: list[str] = field(default_factory=list)
    positions: dict[tuple[str, str], WhalePos] = field(default_factory=dict)
    last_net: dict[str, Decimal] = field(default_factory=dict)
    source: str = "none"
    loaded_ms: int = 0


@dataclass(frozen=True)
class WhaleFeature:
    coin: str
    net_notional: Decimal
    net_change: Decimal
    cluster_px: Decimal | None
    cluster_notional: Decimal
    n_accounts: int


def load_seed(path: str) -> list[str]:
    file = Path(path)
    if not file.is_file():
        return []
    raw = json.loads(file.read_text(encoding="utf-8"))
    rows = raw.get("addresses") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return []
    return [str(item) for item in rows if isinstance(item, str) and item.startswith("0x")]


def candidate_addresses(
    rows: list[dict[str, object]],
    seed: list[str],
    *,
    min_account: Decimal,
    max_account: Decimal,
    scan_cap: int,
) -> list[str]:
    """Seed first, then leaderboard accounts inside the value band."""
    ordered: list[str] = []
    seen: set[str] = set()
    for address in seed:
        if address not in seen:
            seen.add(address)
            ordered.append(address)
    ranked = sorted(rows, key=_account_value, reverse=True)
    for row in ranked:
        if len(ordered) >= scan_cap:
            break
        value = _account_value(row)
        address = str(row["ethAddress"])
        if value < min_account or value > max_account or address in seen:
            continue
        seen.add(address)
        ordered.append(address)
    return ordered[:scan_cap]


def _account_value(row: dict[str, object]) -> Decimal:
    try:
        return d(row.get("accountValue") or 0)
    except (TypeError, ArithmeticError, ValueError):
        return ZERO


def positions_from_rows(rows: list[dict[str, object]], min_position: Decimal) -> list[WhalePos]:
    out: list[WhalePos] = []
    for row in rows:
        szi = d(row.get("szi") or 0)
        if szi == 0:
            continue
        side = Decimal(1) if szi > 0 else Decimal(-1)
        value = d(row.get("positionValue") or 0).copy_abs()
        if value < min_position:
            continue
        raw_liq = row.get("liquidationPx")
        liq = None if raw_liq in (None, "") else d(raw_liq)
        coin = row.get("coin")
        if not isinstance(coin, str):
            continue
        out.append(WhalePos(coin=coin, signed_notional=value * side, liq=liq))
    return out


def replace_address(book: WhaleBook, address: str, positions: list[WhalePos]) -> None:
    stale = [key for key in book.positions if key[0] == address]
    for key in stale:
        del book.positions[key]
    for pos in positions:
        book.positions[(address, pos.coin)] = pos
    if positions and address not in book.watched:
        book.watched.append(address)


def features_for(
    book: WhaleBook, coins: tuple[str, ...], mark_of: dict[str, Decimal]
) -> list[WhaleFeature]:
    out: list[WhaleFeature] = []
    for coin in coins:
        rows = [
            pos
            for (addr, name), pos in book.positions.items()
            if name == coin and addr in book.watched
        ]
        net = sum((pos.signed_notional for pos in rows), ZERO)
        previous = book.last_net.get(coin, net)
        change = net - previous
        book.last_net[coin] = net
        cluster_px, cluster_ntl = _cluster(rows, mark_of.get(coin, ZERO))
        out.append(
            WhaleFeature(
                coin=coin,
                net_notional=net,
                net_change=change,
                cluster_px=cluster_px,
                cluster_notional=cluster_ntl,
                n_accounts=len(rows),
            )
        )
    return out


def _cluster(rows: list[WhalePos], mark: Decimal) -> tuple[Decimal | None, Decimal]:
    if mark <= 0:
        return None, ZERO
    width = mark * Decimal("0.005")
    if width <= 0:
        return None, ZERO
    bins: dict[int, Decimal] = {}
    anchors: dict[int, Decimal] = {}
    for pos in rows:
        if pos.liq is None or pos.liq <= 0:
            continue
        slot = int((pos.liq / width).to_integral_value(rounding=ROUND_DOWN))
        bins[slot] = bins.get(slot, ZERO) + abs(pos.signed_notional)
        anchors[slot] = pos.liq
    if not bins:
        return None, ZERO
    best = max(bins, key=lambda slot: bins[slot])
    return anchors[best], bins[best]


def next_poll(book: WhaleBook, limit: int) -> list[str]:
    """Round-robin the queue. Watched addresses stay on the queue once discovered."""
    if not book.queue or limit < 1:
        return []
    picked: list[str] = []
    count = len(book.queue)
    while len(picked) < limit and len(picked) < count:
        book.cursor %= count
        picked.append(book.queue[book.cursor])
        book.cursor += 1
    return picked
