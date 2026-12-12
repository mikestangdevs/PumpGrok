"""JSON snapshots of gate facts so a pullback watch can open later."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from pumpgrok.funnel.models import TokenFacts

__all__ = ["dump_facts", "load_facts"]


def dump_facts(facts: TokenFacts) -> str:
    """Compact JSON. Decimals are strings. No secrets live on a fact."""
    payload = {
        "mint": facts.mint,
        "symbol": facts.symbol,
        "price_usd": _text(facts.price_usd),
        "liquidity_usd": _text(facts.liquidity_usd),
        "creator": facts.creator or "",
        "creator_holder_pct": _text(facts.creator_holder_pct),
        "largest_holder_pct": _text(facts.largest_holder_pct),
        "lp_locked_pct": _text(facts.lp_locked_pct),
        "quote_reserve_sol": _text(facts.quote_reserve_sol),
        "top10_holder_pct": _text(facts.top10_holder_pct),
        "insider_network_pct": _text(facts.insider_network_pct),
        "volume_m5_usd": _text(facts.volume_m5_usd),
        "volume_h1_usd": _text(facts.volume_h1_usd),
        "lp_kind": facts.lp_kind,
        "social_text": facts.social_text,
    }
    return json.dumps(payload, separators=(",", ":"))


def load_facts(raw: str, *, price: Decimal, liquidity: Decimal) -> TokenFacts | None:
    """Rebuild a fact at the pullback print. A bad snapshot does not open."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    mint = payload.get("mint")
    symbol = payload.get("symbol")
    creator = payload.get("creator")
    if not isinstance(mint, str) or not isinstance(symbol, str) or not isinstance(creator, str):
        return None
    if not creator:
        return None
    return TokenFacts(
        mint=mint,
        symbol=symbol,
        mint_revoked=True,
        freeze_revoked=True,
        lp_locked_pct=_dec(payload.get("lp_locked_pct")),
        lp_kind=str(payload.get("lp_kind") or "amm"),
        top10_holder_pct=_dec(payload.get("top10_holder_pct")),
        insider_network_pct=_dec(payload.get("insider_network_pct")),
        volume_m5_usd=_dec(payload.get("volume_m5_usd")),
        volume_h1_usd=_dec(payload.get("volume_h1_usd")),
        liquidity_usd=liquidity,
        price_usd=price,
        creator=creator,
        creator_holder_pct=_dec(payload.get("creator_holder_pct")),
        rugged=False,
        danger_risks=(),
        largest_holder_pct=_dec(payload.get("largest_holder_pct")),
        quote_reserve_sol=_dec(payload.get("quote_reserve_sol")),
        social_text=str(payload.get("social_text") or ""),
    )


def _text(value: Decimal | None) -> str:
    if value is None:
        return ""
    return format(value, "f")


def _dec(value: object) -> Decimal | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return Decimal(value)
    except (InvalidOperation, ValueError):
        return None
