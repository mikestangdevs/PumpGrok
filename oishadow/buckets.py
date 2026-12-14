"""Signal buckets. Both qualifying buckets are hypothetical shorts."""

from __future__ import annotations

Bucket = str | None


def map_hl_name(symbol: str, listed: set[str]) -> str | None:
    """Map a channel symbol onto a listed Hyperliquid perp name.

    The same candidates as the 2026-12-14 study: the symbol itself, then
    ``k`` plus the symbol with a ``1000`` prefix removed (``1000PEPE`` ->
    ``kPEPE``), then ``k`` plus the raw symbol, then the stripped symbol.
    """
    if symbol in listed:
        return symbol
    stripped = symbol.replace("1000", "")
    for cand in (f"k{stripped}", f"k{symbol}", stripped):
        if cand in listed:
            return cand
    return None


def classify(
    kind: str,
    direction: str | None,
    alert_count: int | None,
    stars: int | None,
    symbol: str | None,
    listed: set[str],
) -> tuple[str | None, Bucket, str]:
    """Return ``(hl_coin, bucket, reason)``.

    ``fade_green`` is green with streak 3+ or 10 stars. ``cont_red`` is red
    with streak 3+. Red continuation is a short, matching the study's sign.
    """
    if kind != "alert":
        return None, None, "not an alert"
    if not symbol:
        return None, None, "missing symbol"
    hl_coin = map_hl_name(symbol, listed)
    if hl_coin is None:
        return None, None, "not a hyperliquid perp"
    count = alert_count or 0
    star = stars if stars is not None else -1
    if direction == "green" and (count >= 3 or star == 10):
        parts: list[str] = []
        if count >= 3:
            parts.append("alert_count>=3")
        if star == 10:
            parts.append("stars==10")
        return hl_coin, "fade_green", "green and " + " and ".join(parts)
    if direction == "red" and count >= 3:
        return hl_coin, "cont_red", "red and alert_count>=3"
    if direction == "green":
        return hl_coin, None, "green below streak 3 and below 10 stars"
    if direction == "red":
        return hl_coin, None, "red below streak 3"
    return hl_coin, None, "direction not green or red"
