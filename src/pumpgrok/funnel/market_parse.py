"""Turn public JSON into gate facts. Missing fields stay None."""

from __future__ import annotations

import json
from decimal import Decimal

from pumpgrok.funnel.models import Mark, TokenFacts
from pumpgrok.funnel.numbers import clean_symbol, parse_decimal
from pumpgrok.funnel.sellability import read_token_flags

__all__ = ["build_facts", "mark_from"]

_NULL_AUTHORITIES = frozenset({"", "11111111111111111111111111111111"})
_POOL_TYPES = frozenset({"AMM", "LOCKER"})
_CURVE = "pump_fun"
_WSOL = "So11111111111111111111111111111111111111112"


def build_facts(
    mint: str,
    rug: object,
    dex: object,
    *,
    dust_usd: Decimal = Decimal(500),
    dust_share: Decimal = Decimal("0.05"),
    cover_share: Decimal = Decimal("0.95"),
) -> TokenFacts:
    """Merge one Rugcheck report and one DexScreener payload."""
    rug_row = _dict(rug)
    markets = _list(_get(rug_row, "markets"))
    holders = _list(_get(rug_row, "topHolders"))
    known = _dict(_get(rug_row, "knownAccounts"))
    price, liquidity, vol_m5, vol_h1 = _dex_metrics(dex, mint)
    buys, sells, buys_h1, sells_h1, runup, created_ms = _dex_flow(dex, mint)
    pools = _pools(markets)
    pool_liq, quote_sol = _deepest_quote(pools)
    if pool_liq is not None:
        liquidity = pool_liq
    if liquidity is None:
        liquidity = parse_decimal(_get(rug_row, "totalMarketLiquidity"))
    if price is None:
        price = _positive(parse_decimal(_get(rug_row, "price")))
    creator = _text(_get(rug_row, "creator"))
    lp_locked_pct, lp_issue = _lock_reading(pools, dust_usd, dust_share, cover_share)
    insider_pct, insider_state = _insider_reading(rug_row)
    return TokenFacts(
        mint=mint,
        symbol=_symbol(rug_row, dex, mint),
        mint_revoked=_revoked(rug_row, "mintAuthority"),
        freeze_revoked=_revoked(rug_row, "freezeAuthority"),
        lp_locked_pct=lp_locked_pct,
        lp_kind=_lp_kind(markets),
        top10_holder_pct=_top10(holders, known, _pool_ids(markets)),
        insider_network_pct=insider_pct,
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
        quote_reserve_sol=quote_sol,
        decimals=_decimals(rug_row),
        total_holders=_count_value(_get(rug_row, "totalHolders")),
        insider_group_size=_group_size(rug_row.get("insiderNetworks") if rug_row else None),
        creator_token_count=_creator_count(rug_row.get("creatorTokens") if rug_row else None),
        token_flags=_flag_text(rug_row),
        h24_pct=_h24(dex, mint),
        lp_issue=lp_issue,
        insider_state=insider_state,
        graph_insiders=_graph_count(rug_row),
        deepest_pool_usd=_deepest_quote(pools)[0],
        top10_with_pool_pct=_top10_all(holders),
        social_text=_social_text(dex),
    )


def mark_from(
    dex: object,
    rug: object,
    mint: str,
    *,
    dust_usd: Decimal = Decimal(500),
    dust_share: Decimal = Decimal("0.05"),
    cover_share: Decimal = Decimal("0.95"),
) -> Mark:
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
    created, change, native = _pair_meta(dex, mint)
    return Mark(
        price,
        liquidity,
        creator_pct,
        rugged,
        buys_m5=buys,
        sells_m5=sells,
        top_holder_pct=_largest_holder(holders, known, _pool_ids(markets)),
        lp_locked_pct=_material_lock(_pools(markets), dust_usd, dust_share, cover_share),
        holders=_holder_pairs(holders, known, _pool_ids(markets)),
        pair_created_at=created,
        price_change=change,
        price_native=native,
        quote_reserve_sol=_dex_quote_sol(dex, mint),
    )


def _pair_meta(payload: object, mint: str) -> tuple[int | None, str, Decimal | None]:
    best = _deepest(payload, mint)
    if best is None:
        return None, "", None
    return (
        _count(best.get("pairCreatedAt")),
        _price_change_text(best.get("priceChange")),
        _positive(parse_decimal(best.get("priceNative"))),
    )


def _price_change_text(value: object) -> str:
    if not isinstance(value, dict) or not value:
        return ""
    clean: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            continue
        number = parse_decimal(item)
        if number is None:
            continue
        clean[key] = format(number, "f")
    if not clean:
        return ""
    return json.dumps(clean, sort_keys=True, separators=(",", ":"))


def _dex_quote_sol(payload: object, mint: str) -> Decimal | None:
    """WSOL side of the deepest DexScreener pool. Other quote mints are ignored."""
    best = _deepest(payload, mint)
    if best is None:
        return None
    quote = _dict(best.get("quoteToken"))
    if _text(_get(quote, "address")) != _WSOL:
        return None
    return _positive(parse_decimal(_get(_dict(best.get("liquidity")), "quote")))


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


def _decimals(rug_row: dict[str, object] | None) -> int | None:
    token = _dict(_get(rug_row, "token"))
    value = _get(token, "decimals")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _count_value(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _group_size(raw: object) -> int | None:
    if raw is None or not isinstance(raw, list):
        return None
    sizes = [
        item.get("size")
        for item in raw
        if isinstance(item, dict) and isinstance(item.get("size"), int)
    ]
    if not sizes:
        return 0
    return max(size for size in sizes if isinstance(size, int))


def _creator_count(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, list):
        return len(raw)
    return None


def _flag_text(rug_row: dict[str, object] | None) -> str:
    if rug_row is None:
        return ""
    flags = read_token_flags(rug_row.get("token_extensions"), rug_row.get("transferFee"))
    return flags.raw


def _h24(payload: object, mint: str) -> Decimal | None:
    best = _deepest(payload, mint)
    if best is None:
        return None
    change = _dict(best.get("priceChange"))
    if change is None:
        return None
    return parse_decimal(change.get("h24"))


def _holder_pairs(
    holders: list[object] | None,
    known: dict[str, object] | None,
    pool_ids: set[str],
) -> tuple[tuple[str, Decimal], ...]:
    if holders is None:
        return ()
    excluded = set(pool_ids)
    excluded.update(_labeled_pools(known))
    found: list[tuple[str, Decimal]] = []
    for row in holders:
        holder = _dict(row)
        if holder is None:
            continue
        addr = _text(holder.get("address")) or ""
        owner = _text(holder.get("owner")) or ""
        if not addr or addr in excluded or owner in excluded:
            continue
        pct = parse_decimal(holder.get("pct"))
        if pct is None:
            continue
        found.append((addr, pct))
    found.sort(key=lambda item: item[1], reverse=True)
    return tuple(found[:10])


def _pools(
    markets: list[object] | None,
) -> list[tuple[Decimal, Decimal | None, Decimal | None, str]]:
    """Non-curve pools as (two-sided usd, lock pct, quote amount, quote mint)."""
    found: list[tuple[Decimal, Decimal | None, Decimal | None, str]] = []
    for row in markets or []:
        market = _dict(row)
        if _text(_get(market, "marketType")) in {None, _CURVE}:
            continue
        lp = _dict(_get(market, "lp"))
        if lp is None:
            continue
        base = parse_decimal(lp.get("baseUSD"))
        quote_usd = parse_decimal(lp.get("quoteUSD"))
        if base is None or quote_usd is None:
            continue
        found.append(
            (
                base + quote_usd,
                parse_decimal(lp.get("lpLockedPct")),
                parse_decimal(lp.get("quote")),
                _text(lp.get("quoteMint")) or "",
            )
        )
    return found


def _lock_reading(
    pools: list[tuple[Decimal, Decimal | None, Decimal | None, str]],
    dust_usd: Decimal,
    dust_share: Decimal,
    cover_share: Decimal,
) -> tuple[Decimal | None, str]:
    """Lock percent and a label: empty string, dust, or blind."""
    if not pools:
        return None, "blind"
    usable = [pool for pool in pools if pool[0] > 0]
    if not usable:
        return None, "blind"
    total = sum((pool[0] for pool in usable), start=Decimal(0))
    kept = [pool for pool in usable if pool[0] >= dust_usd and pool[0] / total >= dust_share]
    if not kept:
        return None, "dust"
    kept.sort(key=lambda pool: pool[0], reverse=True)
    target = sum((pool[0] for pool in kept), start=Decimal(0)) * cover_share
    covered = Decimal(0)
    chosen: list[tuple[Decimal, Decimal | None, Decimal | None, str]] = []
    for pool in kept:
        chosen.append(pool)
        covered += pool[0]
        if covered >= target:
            break
    locks = [pool[1] for pool in chosen]
    if any(lock is None for lock in locks):
        return None, "blind"
    return min(lock for lock in locks if lock is not None), ""


def _material_lock(
    pools: list[tuple[Decimal, Decimal | None, Decimal | None, str]],
    dust_usd: Decimal,
    dust_share: Decimal,
    cover_share: Decimal,
) -> Decimal | None:
    """Min lock on the pools that cover the real liquidity. Dust is ignored."""
    locked, _issue = _lock_reading(pools, dust_usd, dust_share, cover_share)
    return locked


def _deepest_quote(
    pools: list[tuple[Decimal, Decimal | None, Decimal | None, str]],
) -> tuple[Decimal | None, Decimal | None]:
    """Two-sided USD and WSOL quote of the deepest pool."""
    if not pools:
        return None, None
    deepest = max(pools, key=lambda pool: pool[0])
    quote = deepest[2] if deepest[3] == _WSOL else None
    return deepest[0], quote


def _insider_reading(rug_row: dict[str, object] | None) -> tuple[Decimal | None, str]:
    """Percent and raw state. A complete report with null or no list is zero, not blind.

    currentHolding is raw token units, the same scale as token.supply.
    Rugcheck sends null when it found no network. It does not send an empty list.
    """
    if rug_row is None:
        return None, "absent"
    supply, complete, state, raw = _insider_parts(rug_row)
    if state != "list":
        return (Decimal(0) if complete else None), state
    total = _network_total(raw)
    if total is None or supply is None or supply <= 0:
        return None, "malformed" if total is None else state
    return total / supply * Decimal(100), "list"


def _insider_parts(
    rug_row: dict[str, object],
) -> tuple[Decimal | None, bool, str, list[object] | None]:
    supply = parse_decimal(_get(_dict(rug_row.get("token")), "supply"))
    holders = rug_row.get("topHolders")
    complete = supply is not None and supply > 0 and isinstance(holders, list) and bool(holders)
    raw = rug_row.get("insiderNetworks") if "insiderNetworks" in rug_row else "missing"
    if raw == "missing":
        return supply, complete, "absent", None
    if raw is None:
        return supply, complete, "null", None
    if not isinstance(raw, list):
        return supply, complete, "malformed", None
    return supply, complete, "list", raw


def _network_total(raw: list[object] | None) -> Decimal | None:
    if not raw:
        return Decimal(0)
    total = Decimal(0)
    for item in raw:
        row = _dict(item)
        if row is None or "currentHolding" not in row:
            return None
        held = parse_decimal(row.get("currentHolding"))
        if held is None:
            return None
        total += held
    return total


def _graph_count(rug_row: dict[str, object] | None) -> int | None:
    if rug_row is None:
        return None
    value = rug_row.get("graphInsidersDetected")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _top10_all(holders: list[object] | None) -> Decimal | None:
    """Top 10 including the pool vault. The gate uses the vault-excluded figure."""
    if holders is None:
        return None
    pcts: list[Decimal] = []
    for row in holders:
        holder = _dict(row)
        if holder is None:
            return None
        pct = parse_decimal(holder.get("pct"))
        if pct is None:
            return None
        pcts.append(pct)
    if not pcts:
        return Decimal(0)
    pcts.sort(reverse=True)
    return sum(pcts[:10], start=Decimal(0))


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


def _social_text(dex: object) -> str:
    """Counts of DexScreener social kinds. URLs are not stored."""
    counts: dict[str, int] = {}
    for pair in _pairs(dex):
        info = _dict(pair.get("info"))
        if info is None:
            continue
        for item in _list(info.get("socials")) or []:
            row = _dict(item)
            kind = (_text(_get(row, "type")) or "social").lower()
            if kind.isascii() and kind.replace("_", "").isalnum():
                counts[kind] = counts.get(kind, 0) + 1
        sites = _list(info.get("websites")) or []
        if sites:
            counts["website"] = counts.get("website", 0) + len(sites)
    if not counts:
        return ""
    return " ".join(f"{name}={counts[name]}" for name in sorted(counts))[:200]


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
