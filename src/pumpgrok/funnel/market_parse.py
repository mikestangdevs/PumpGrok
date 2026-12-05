"""Turn public JSON into gate facts. Missing fields stay None."""

from __future__ import annotations

from decimal import Decimal

from pumpgrok.funnel.models import Mark, TokenFacts
from pumpgrok.funnel.numbers import clean_symbol, parse_decimal

__all__ = ["build_facts", "mark_from"]

_NULL_AUTHORITIES = frozenset({"", "11111111111111111111111111111111"})
_POOL_TYPES = frozenset({"AMM", "LOCKER"})
_CURVE = "pump_fun"


def build_facts(mint: str, rug: object, dex: object) -> TokenFacts:
    """Merge one Rugcheck report and one DexScreener payload."""
    rug_row = _dict(rug)
    markets = _list(_get(rug_row, "markets"))
    holders = _list(_get(rug_row, "topHolders"))
    known = _dict(_get(rug_row, "knownAccounts"))
    price, liquidity, vol_m5, vol_h1 = _dex_metrics(dex, mint)
    buys, sells, buys_h1, sells_h1, runup, created_ms = _dex_flow(dex, mint)
    if liquidity is None:
        liquidity = parse_decimal(_get(rug_row, "totalMarketLiquidity"))
    if price is None:
        price = _positive(parse_decimal(_get(rug_row, "price")))
    creator = _text(_get(rug_row, "creator"))
    return TokenFacts(
        mint=mint,
        symbol=_symbol(rug_row, dex, mint),
        mint_revoked=_revoked(rug_row, "mintAuthority"),
        freeze_revoked=_revoked(rug_row, "freezeAuthority"),
        lp_locked_pct=_lp_pct(markets),
        lp_kind=_lp_kind(markets),
        top10_holder_pct=_top10(holders, known, _pool_ids(markets)),
        sniper_bundle_pct=_sniper(
            holders,
            _list(_get(rug_row, "risks")),
            _get(rug_row, "graphInsidersDetected"),
        ),
        volume_m5_usd=vol_m5,
        volume_h1_usd=vol_h1,
        liquidity_usd=liquidity,
        price_usd=price,
        creator=creator,
        creator_holder_pct=_creator_pct(holders, creator),
        rugged=_bool_field(rug_row, "rugged"),
        danger_risks=_dangers(_list(_get(rug_row, "risks"))),
        buys_m5=buys,
        sells_m5=sells,
        buys_h1=buys_h1,
        sells_h1=sells_h1,
        runup_pct=runup,
        pair_created_ms=created_ms,
        honeypot_flagged=_honeypot_flag(_list(_get(rug_row, "risks"))),
        largest_holder_pct=_largest_holder(holders, known, _pool_ids(markets)),
    )


def mark_from(dex: object, rug: object, mint: str) -> Mark:
    """A position refresh. Rugcheck may be omitted between creator polls."""
    rug_row = _dict(rug)
    price, liquidity, _vol_m5, _vol_h1 = _dex_metrics(dex, mint)
    if liquidity is None and rug_row is not None:
        liquidity = parse_decimal(rug_row.get("totalMarketLiquidity"))
    if price is None and rug_row is not None:
        price = _positive(parse_decimal(rug_row.get("price")))
    creator_pct = None
    rugged = None
    if rug_row is not None:
        creator = _text(rug_row.get("creator"))
        creator_pct = _creator_pct(_list(rug_row.get("topHolders")), creator)
        rugged = _bool_field(rug_row, "rugged")
    buys, sells, _buys_h1, _sells_h1, _runup, _created = _dex_flow(dex, mint)
    markets = _list(_get(rug_row, "markets"))
    holders = _list(_get(rug_row, "topHolders"))
    known = _dict(_get(rug_row, "knownAccounts"))
    return Mark(
        price,
        liquidity,
        creator_pct,
        rugged,
        buys_m5=buys,
        sells_m5=sells,
        top_holder_pct=_largest_holder(holders, known, _pool_ids(markets)),
        lp_locked_pct=_lp_pct(markets),
    )


def _dex_metrics(
    payload: object, mint: str
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]:
    best: dict[str, object] | None = None
    best_liq = Decimal(-1)
    for row in _pairs(payload):
        if not _is_pair(row, mint):
            continue
        liq = _nested_usd(row, "liquidity")
        if liq is None or liq <= best_liq:
            continue
        best = row
        best_liq = liq
    if best is None:
        return None, None, None, None
    return (
        _positive(parse_decimal(best.get("priceUsd"))),
        best_liq,
        parse_decimal(_nested(best, "volume", "m5")),
        parse_decimal(_nested(best, "volume", "h1")),
    )


def _dex_flow(
    payload: object, mint: str
) -> tuple[int | None, int | None, int | None, int | None, Decimal | None, int | None]:
    best = _deepest(payload, mint)
    if best is None:
        return None, None, None, None, None, None
    m5 = _dict(_nested_map(best, "txns", "m5"))
    h1 = _dict(_nested_map(best, "txns", "h1"))
    change = _dict(best.get("priceChange"))
    return (
        _count(_get(m5, "buys")),
        _count(_get(m5, "sells")),
        _count(_get(h1, "buys")),
        _count(_get(h1, "sells")),
        parse_decimal(_get(change, "h1")),
        _count(best.get("pairCreatedAt")),
    )


def _deepest(payload: object, mint: str) -> dict[str, object] | None:
    best: dict[str, object] | None = None
    best_liq = Decimal(-1)
    for row in _pairs(payload):
        if not _is_pair(row, mint):
            continue
        liq = _nested_usd(row, "liquidity")
        if liq is None or liq <= best_liq:
            continue
        best = row
        best_liq = liq
    return best


def _honeypot_flag(risks: list[object] | None) -> bool | None:
    if risks is None:
        return None
    for row in risks:
        name = (_text(_get(_dict(row), "name")) or "").lower()
        if "honeypot" in name:
            return True
    return False


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _nested_map(row: dict[str, object], key: str, child: str) -> object:
    return _get(_dict(row.get(key)), child)


def _lp_kind(markets: list[object] | None) -> str:
    if not markets:
        return "missing"
    kinds = {_text(_get(_dict(row), "marketType")) or "" for row in markets}
    if kinds <= {_CURVE}:
        return "bonding_curve"
    if any(kind and kind != _CURVE for kind in kinds):
        return "amm"
    return "missing"


def _lp_pct(markets: list[object] | None) -> Decimal | None:
    if _lp_kind(markets) != "amm" or markets is None:
        return None
    pcts: list[Decimal] = []
    for row in markets:
        market = _dict(row)
        if _text(_get(market, "marketType")) in {None, _CURVE}:
            continue
        pct = parse_decimal(_get(_dict(_get(market, "lp")), "lpLockedPct"))
        if pct is None:
            return None
        pcts.append(pct)
    if not pcts:
        return None
    return min(pcts)


def _largest_holder(
    holders: list[object] | None,
    known: dict[str, object] | None,
    pool_ids: set[str],
) -> Decimal | None:
    if holders is None:
        return None
    excluded = set(pool_ids)
    excluded.update(_labeled_pools(known))
    best: Decimal | None = None
    for row in holders:
        holder = _dict(row)
        if holder is None:
            return None
        addr = _text(holder.get("address")) or ""
        owner = _text(holder.get("owner")) or ""
        if addr in excluded or owner in excluded:
            continue
        pct = parse_decimal(holder.get("pct"))
        if pct is None:
            return None
        if best is None or pct > best:
            best = pct
    return best


def _top10(
    holders: list[object] | None,
    known: dict[str, object] | None,
    pool_ids: set[str],
) -> Decimal | None:
    if holders is None:
        return None
    excluded = set(pool_ids)
    excluded.update(_labeled_pools(known))
    pcts: list[Decimal] = []
    for row in holders:
        holder = _dict(row)
        if holder is None:
            return None
        addr = _text(holder.get("address")) or ""
        owner = _text(holder.get("owner")) or ""
        if addr in excluded or owner in excluded:
            continue
        pct = parse_decimal(holder.get("pct"))
        if pct is None:
            return None
        pcts.append(pct)
    if not pcts:
        return None if holders else Decimal(0)
    pcts.sort(reverse=True)
    return sum(pcts[:10], start=Decimal(0))


def _sniper(
    holders: list[object] | None, risks: list[object] | None, graph: object
) -> Decimal | None:
    if holders is None:
        return None
    insider = Decimal(0)
    for row in holders:
        holder = _dict(row)
        if holder is None or holder.get("insider") is not True:
            continue
        pct = parse_decimal(holder.get("pct"))
        if pct is None:
            return None
        insider += pct
    measured = insider
    ambiguous = False
    for row in risks or []:
        risk = _dict(row)
        name = (_text(_get(risk, "name")) or "").lower()
        if not any(word in name for word in ("sniper", "bundle", "insider")):
            continue
        parsed = parse_decimal(_get(risk, "value"))
        if parsed is None:
            ambiguous = True
        else:
            measured = max(measured, parsed)
    if ambiguous or (_positive(parse_decimal(graph)) is not None and insider == 0):
        return None
    return measured


def _creator_pct(holders: list[object] | None, creator: str | None) -> Decimal | None:
    if holders is None or not creator:
        return None
    for row in holders:
        holder = _dict(row)
        if holder is None:
            continue
        if _text(holder.get("address")) == creator or _text(holder.get("owner")) == creator:
            return parse_decimal(holder.get("pct"))
    return Decimal(0)


def _dangers(risks: list[object] | None) -> tuple[str, ...]:
    names: list[str] = []
    for row in risks or []:
        risk = _dict(row)
        if _text(_get(risk, "level")) != "danger":
            continue
        name = clean_symbol(_get(risk, "name"))
        if name != "?":
            names.append(name)
    return tuple(names)


def _revoked(row: dict[str, object] | None, key: str) -> bool | None:
    if row is None:
        return None
    token = _dict(row.get("token"))
    present = key in row or (token is not None and key in token)
    if not present:
        return None
    value = row.get(key) if key in row else _get(token, key)
    if value is None:
        return True
    text = _text(value)
    if text is None:
        return None
    return text in _NULL_AUTHORITIES


def _pool_ids(markets: list[object] | None) -> set[str]:
    found: set[str] = set()
    for row in markets or []:
        market = _dict(row)
        for key in ("pubkey", "liquidityA", "liquidityB"):
            text = _text(_get(market, key))
            if text:
                found.add(text)
    return found


def _labeled_pools(known: dict[str, object] | None) -> set[str]:
    if known is None:
        return set()
    found: set[str] = set()
    for addr, meta in known.items():
        info = _dict(meta)
        kind = (_text(_get(info, "type")) or "").upper()
        if kind in _POOL_TYPES:
            found.add(addr)
    return found


def _symbol(rug: dict[str, object] | None, dex: object, mint: str) -> str:
    meta = _dict(_get(rug, "fileMeta")) or _dict(_get(rug, "tokenMeta"))
    symbol = _text(_get(meta, "symbol"))
    if symbol:
        return clean_symbol(symbol)
    for row in _pairs(dex):
        base = _dict(row.get("baseToken"))
        if _text(_get(base, "address")) == mint:
            return clean_symbol(_get(base, "symbol"))
    return clean_symbol(mint[:8])


def _pairs(payload: object) -> list[dict[str, object]]:
    if isinstance(payload, list):
        return [row for item in payload if (row := _dict(item)) is not None]
    wrapped = _dict(payload)
    items = _list(_get(wrapped, "pairs"))
    if items is None:
        return []
    return [row for item in items if (row := _dict(item)) is not None]


def _is_pair(row: dict[str, object], mint: str) -> bool:
    if _text(row.get("chainId")) not in {None, "solana"}:
        return False
    base = _dict(row.get("baseToken"))
    return _text(_get(base, "address")) == mint


def _nested_usd(row: dict[str, object], key: str) -> Decimal | None:
    return parse_decimal(_get(_dict(row.get(key)), "usd"))


def _nested(row: dict[str, object], key: str, child: str) -> object:
    return _get(_dict(row.get(key)), child)


def _bool_field(row: dict[str, object] | None, key: str) -> bool | None:
    if row is None or key not in row:
        return None
    value = row[key]
    if isinstance(value, bool):
        return value
    return None


def _positive(value: Decimal | None) -> Decimal | None:
    if value is None or value <= 0:
        return None
    return value


def _dict(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return {str(key): item for key, item in value.items() if isinstance(key, str)}


def _list(value: object) -> list[object] | None:
    if isinstance(value, list):
        return list(value)
    return None


def _get(row: dict[str, object] | None, key: str) -> object:
    if row is None:
        return None
    return row.get(key)


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None
