"""Lab math. These numbers are logged and reported. They never open or close a trade."""

from __future__ import annotations

from decimal import Decimal

from pumpgrok.funnel.numbers import parse_decimal

__all__ = [
    "classify_path",
    "concentration",
    "dead_money_flags",
    "group_pnl",
    "is_clone",
    "normalize_name",
    "parse_market_changes",
    "path_events",
]

_WIN = Decimal("1.5")
_LOSS = Decimal("0.75")
_DIP = Decimal("0.85")
_TP1 = Decimal("1.5")
_DEAD_3H = Decimal("1.05")
_DEAD_6H = Decimal("1.20")


def normalize_name(text: str) -> str:
    """Lowercase letters only. Spaces, digits, and non-ascii are dropped."""
    return "".join(char for char in text.lower() if char.isascii() and char.isalpha())


def is_clone(name: str, priors: list[tuple[str, Decimal]]) -> bool:
    """True when an earlier runner's name matches and that runner was up at least 300 percent."""
    if len(name) < 4:
        return False
    for other, runup in priors:
        if runup < Decimal(300) or len(other) < 4:
            continue
        if name == other or name in other or other in name:
            return True
    return False


def classify_path(entry: Decimal | None, marks: list[tuple[int, Decimal]]) -> str:
    """Walk horizon prices in order. A -25 percent print before +50 percent is a loser."""
    if entry is None or entry <= 0 or not marks:
        return "open"
    ordered = sorted(marks)
    for _horizon, price in ordered:
        if price <= entry * _LOSS:
            return "loser"
        if price >= entry * _WIN:
            return "winner"
    return "open"


def path_events(entry: Decimal | None, marks: list[tuple[int, Decimal]]) -> tuple[bool, bool]:
    """Dip 15 percent under the eval price, and a return to entry after +50 percent."""
    if entry is None or entry <= 0:
        return False, False
    dip = False
    saw_tp = False
    breakeven = False
    for _horizon, price in sorted(marks):
        if price <= entry * _DIP:
            dip = True
        if price >= entry * _TP1:
            saw_tp = True
        elif saw_tp and price <= entry:
            breakeven = True
    return dip, breakeven


def dead_money_flags(
    entry: Decimal | None,
    price_3h: Decimal | None,
    price_6h: Decimal | None,
) -> tuple[bool, bool]:
    """3h without +5 percent, and 6h without +20 percent. Missing prices stay false."""
    early = entry is not None and entry > 0 and price_3h is not None and price_3h < entry * _DEAD_3H
    late = entry is not None and entry > 0 and price_6h is not None and price_6h < entry * _DEAD_6H
    return early, late


def parse_market_changes(body: object) -> tuple[Decimal | None, Decimal | None]:
    """CoinGecko 1h percent for bitcoin and solana. Missing rows stay None."""
    if not isinstance(body, list):
        return None, None
    found: dict[str, Decimal | None] = {}
    for item in body:
        if not isinstance(item, dict):
            continue
        key = str(item.get("id"))
        found[key] = parse_decimal(item.get("price_change_percentage_1h_in_currency"))
    return found.get("bitcoin"), found.get("solana")


def concentration(pnls: list[Decimal]) -> dict[str, Decimal | int | bool | None]:
    """Expectancy with the best trades removed, plus the outlier flags."""
    n = len(pnls)
    if n == 0:
        return {
            "n": 0,
            "net": Decimal(0),
            "expectancy": None,
            "without_best": None,
            "without_best_3": None,
            "without_top3_winners": None,
            "best_share": None,
            "median": None,
            "flag_best": False,
            "flag_best_3": False,
        }
    net = sum(pnls, start=Decimal(0))
    expectancy = net / n
    without_best = _without(pnls, 1)
    without_best_3 = _without(pnls, 3)
    without_top3_winners = _without_top_winners(pnls, 3)
    best = max(pnls)
    share = None if net == 0 else best / net
    ordered = sorted(pnls)
    mid = n // 2
    median = ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2
    return {
        "n": n,
        "net": net,
        "expectancy": expectancy,
        "without_best": without_best,
        "without_best_3": without_best_3,
        "without_top3_winners": without_top3_winners,
        "best_share": share,
        "median": median,
        "flag_best": expectancy > 0 and without_best is not None and without_best <= 0,
        "flag_best_3": expectancy > 0 and without_best_3 is not None and without_best_3 <= 0,
    }


def group_pnl(pairs: list[tuple[str, Decimal]]) -> list[tuple[str, int, Decimal]]:
    """Count and sum pnl for each label, highest sum first."""
    buckets: dict[str, list[Decimal]] = {}
    for label, pnl in pairs:
        buckets.setdefault(label, []).append(pnl)
    ranked = [(label, len(items), sum(items, start=Decimal(0))) for label, items in buckets.items()]
    ranked.sort(key=lambda item: (-item[2], item[0]))
    return ranked


def _without(pnls: list[Decimal], drop: int) -> Decimal | None:
    if len(pnls) <= drop:
        return None
    ordered = sorted(pnls, reverse=True)
    rest = ordered[drop:]
    return sum(rest, start=Decimal(0)) / len(rest)


def _without_top_winners(pnls: list[Decimal], drop: int) -> Decimal | None:
    """Mean pnl after the largest winning trades are removed.

    Only pnl above zero is a winning trade. Fewer than ``drop`` winners
    removes every winner. An empty remainder has no expectancy.
    """
    winners = sorted((pnl for pnl in pnls if pnl > 0), reverse=True)
    rest = list(pnls)
    for pnl in winners[:drop]:
        rest.remove(pnl)
    if not rest:
        return None
    return sum(rest, start=Decimal(0)) / Decimal(len(rest))
