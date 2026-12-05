"""Entry gates. A missing fact is a rejection, never a pass."""

from __future__ import annotations

from decimal import Decimal

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.models import GateResult, TokenFacts

__all__ = ["evaluate_gates"]


def evaluate_gates(facts: TokenFacts, cfg: FunnelConfig) -> GateResult:
    """Run every gate. The reason list names each failure."""
    reasons: list[str] = []
    _flag(reasons, facts.mint_revoked, "mint_authority", "mint_authority_active")
    _flag(reasons, facts.freeze_revoked, "freeze_authority", "freeze_authority_active")
    _lp(reasons, facts, cfg)
    _ceiling(reasons, facts.top10_holder_pct, cfg.max_top10_holder_pct, "top10", "top10_holders")
    _ceiling(
        reasons,
        facts.insider_network_pct,
        cfg.max_insider_network_pct,
        "insider_network",
        "insider_network",
    )
    _volume(reasons, facts, cfg)
    _liquidity(reasons, facts, cfg)
    _creator_cap(reasons, facts, cfg)
    _flow(reasons, facts)
    _runup(reasons, facts, cfg)
    _age(reasons, facts, cfg)
    _honeypot(reasons, facts, cfg)
    _smart(reasons, facts, cfg)
    if facts.price_usd is None or facts.price_usd <= 0:
        reasons.append("blind_price")
    if not facts.creator:
        reasons.append("blind_creator")
    if facts.rugged is None:
        reasons.append("blind_rugged")
    elif facts.rugged:
        reasons.append("rugged")
    if cfg.reject_danger_risks and facts.danger_risks:
        names = [name for name in facts.danger_risks if name.lower() != "low liquidity"]
        reasons.extend(f"danger:{name}" for name in names[:3])
    if reasons:
        return GateResult(False, tuple(reasons))
    return GateResult(True, ())


def _flag(reasons: list[str], revoked: bool | None, blind: str, active: str) -> None:
    if revoked is None:
        reasons.append(f"blind_{blind}")
    elif not revoked:
        reasons.append(active)


def _lp(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    if facts.lp_kind == "bonding_curve":
        reasons.append("lp_bonding_curve")
        return
    if facts.lp_issue == "dust":
        reasons.append("lp_dust_pool")
        return
    if facts.lp_locked_pct is None:
        reasons.append("lp_blind")
        return
    if facts.lp_locked_pct < cfg.min_lp_locked_pct:
        reasons.append("lp_locked")


def _ceiling(
    reasons: list[str],
    value: Decimal | None,
    limit: Decimal,
    blind: str,
    name: str,
) -> None:
    if value is None:
        reasons.append(f"blind_{blind}")
    elif value > limit:
        reasons.append(name)


def _volume(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    if facts.volume_m5_usd is None:
        reasons.append("blind_volume_m5")
        return
    if facts.volume_m5_usd < cfg.min_volume_m5_usd:
        reasons.append("volume_m5")
    if cfg.min_m5_vs_hour_multiple <= 0:
        return
    if facts.volume_h1_usd is None:
        reasons.append("blind_volume_h1")
        return
    if facts.volume_m5_usd * Decimal(12) < facts.volume_h1_usd * cfg.min_m5_vs_hour_multiple:
        reasons.append("volume_pace")


def _liquidity(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    if facts.liquidity_usd is None:
        reasons.append("blind_liquidity")
    elif facts.liquidity_usd < cfg.min_entry_liquidity_usd:
        reasons.append("liquidity_floor")
    if facts.quote_reserve_sol is None:
        reasons.append("blind_quote")
    elif facts.quote_reserve_sol < cfg.min_quote_reserve_sol:
        reasons.append("quote_reserve")


def _creator_cap(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    _ceiling(
        reasons,
        facts.creator_holder_pct,
        cfg.max_creator_holder_pct,
        "creator_balance",
        "creator_cap",
    )


def _flow(reasons: list[str], facts: TokenFacts) -> None:
    if facts.buys_m5 is None or facts.sells_m5 is None:
        reasons.append("blind_flow")
    elif facts.sells_m5 > facts.buys_m5:
        reasons.append("buy_sell")


def _runup(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    if facts.runup_pct is None:
        reasons.append("blind_runup")
    elif facts.runup_pct > cfg.max_runup_pct:
        reasons.append("runup")


def _age(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    if facts.age_seconds is None:
        reasons.append("blind_age")
    elif facts.age_seconds < cfg.min_age_seconds:
        reasons.append("too_new")


def _honeypot(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    if not cfg.reject_honeypot_risk:
        return
    if facts.buys_h1 is None or facts.sells_h1 is None:
        reasons.append("blind_honeypot")
    elif facts.buys_h1 >= cfg.honeypot_min_buys_h1 and facts.sells_h1 == 0:
        reasons.append("honeypot")


def _smart(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    if not cfg.smart_wallet_gate:
        return
    if facts.smart_wallets_inside is None or facts.smart_wallets_selling is None:
        reasons.append("blind_smart_wallets")
        return
    if facts.smart_wallets_selling > 0:
        reasons.append("smart_wallet_selling")
    elif facts.smart_wallets_inside < cfg.min_smart_wallets:
        reasons.append("smart_wallets")
