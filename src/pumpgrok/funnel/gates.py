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
        facts.sniper_bundle_pct,
        cfg.max_sniper_bundle_pct,
        "sniper_bundle",
        "sniper_bundle",
    )
    _volume(reasons, facts, cfg)
    _liquidity(reasons, facts, cfg)
    if facts.price_usd is None or facts.price_usd <= 0:
        reasons.append("blind_price")
    if not facts.creator:
        reasons.append("blind_creator")
    if facts.creator_holder_pct is None:
        reasons.append("blind_creator_balance")
    if facts.rugged is None:
        reasons.append("blind_rugged")
    elif facts.rugged:
        reasons.append("rugged")
    if cfg.reject_danger_risks and facts.danger_risks:
        reasons.extend(f"danger:{name}" for name in facts.danger_risks[:3])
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
    if facts.lp_locked_pct is None:
        reasons.append("blind_lp")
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
    pace = facts.volume_h1_usd / Decimal(12)
    if facts.volume_m5_usd < pace * cfg.min_m5_vs_hour_multiple:
        reasons.append("volume_pace")


def _liquidity(reasons: list[str], facts: TokenFacts, cfg: FunnelConfig) -> None:
    if facts.liquidity_usd is None:
        reasons.append("blind_liquidity")
    elif facts.liquidity_usd < cfg.min_entry_liquidity_usd:
        reasons.append("liquidity_floor")
