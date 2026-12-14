"""Which open positions still belong to the S0 baseline book."""

from __future__ import annotations

from decimal import Decimal

from pumpgrok.funnel.config import FunnelConfig, counts_version
from pumpgrok.funnel.models import Position

__all__ = ["is_baseline_position", "loss_limit_hit", "sleeve_versions"]


def sleeve_versions(cfg: FunnelConfig) -> frozenset[str]:
    """Config versions owned by an additive sleeve, not by the baseline."""
    return frozenset(item.config_version for item in cfg.sleeves)


def is_baseline_position(cfg: FunnelConfig, pos: Position) -> bool:
    """True for S0 and for rows stamped before sleeves existed.

    A blank version stays on the baseline book. A sleeve version never does,
    so a new track cannot spend S0's daily halt or its open-slot count.
    """
    if pos.config_version in sleeve_versions(cfg):
        return False
    if not pos.config_version:
        return True
    return counts_version(cfg, pos.config_version)


def loss_limit_hit(total: Decimal, cfg: FunnelConfig) -> bool:
    """True when ``total`` is at or past either configured daily-loss halt.

    S0 and every sleeve share this comparison. The dollar cap and the percent
    of paper equity are both live. Either one trips.
    """
    if total <= -cfg.daily_loss_halt_usd:
        return True
    return total <= -(cfg.paper_equity_usd * cfg.daily_loss_halt_pct)
