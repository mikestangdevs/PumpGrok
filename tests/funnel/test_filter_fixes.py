"""Feed and gate fixes from the 2026-12-05 paper session."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from pumpgrok.funnel.config import load_funnel_config
from pumpgrok.funnel.cycle import apply_exit, open_position
from pumpgrok.funnel.exits import plan_exit
from pumpgrok.funnel.fills import scaled_slippage_bps
from pumpgrok.funnel.gates import evaluate_gates
from pumpgrok.funnel.http_json import valid_pump_mint
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import build_facts
from pumpgrok.funnel.migrations import MigrationBook, eval_offsets
from pumpgrok.funnel.models import Mark, TokenFacts
from pumpgrok.funnel.portal_stream import SUBSCRIBE_METHODS, PortalStream
from pumpgrok.funnel.report import render_report

_WSOL = "So11111111111111111111111111111111111111112"
_PLAIN = "95s8VkhKGH5QWiPZswDuhTXWvmZZNoRZvzVjtgUrfAe5"
_MINT = "A" * 40 + "pump"


def _facts(**overrides: object) -> TokenFacts:
    base: dict[str, object] = {
        "mint": _MINT,
        "symbol": "TEST",
        "mint_revoked": True,
        "freeze_revoked": True,
        "lp_locked_pct": Decimal("100"),
        "lp_kind": "amm",
        "top10_holder_pct": Decimal("20"),
        "insider_network_pct": Decimal("5"),
        "volume_m5_usd": Decimal("5000"),
        "volume_h1_usd": Decimal("20000"),
        "liquidity_usd": Decimal("20000"),
        "price_usd": Decimal("0.001"),
        "creator": "Creator11111111111111111111111111111111",
        "creator_holder_pct": Decimal("2"),
        "rugged": False,
        "danger_risks": (),
        "buys_m5": 8,
        "sells_m5": 3,
        "buys_h1": 8,
        "sells_h1": 3,
        "runup_pct": Decimal("10"),
        "age_seconds": 700,
        "honeypot_flagged": False,
        "quote_reserve_sol": Decimal("100"),
    }
    base.update(overrides)
    return TokenFacts(**base)  # type: ignore[arg-type]


class _Clock:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def now(self) -> float:
        return self.seconds


def _pool(lock: str, base: str, quote_usd: str, quote: str) -> dict[str, object]:
    return {
        "marketType": "pump_fun_amm",
        "lp": {
            "lpLockedPct": Decimal(lock),
            "baseUSD": Decimal(base),
            "quoteUSD": Decimal(quote_usd),
            "quote": Decimal(quote),
            "quoteMint": _WSOL,
        },
    }


def test_mints_do_not_need_a_pump_suffix() -> None:
    assert valid_pump_mint(_PLAIN)
    assert valid_pump_mint(_MINT)
    assert not valid_pump_mint("not-a-mint")
    assert not valid_pump_mint("short")


def test_only_migrations_are_subscribed_and_queued() -> None:
    assert SUBSCRIBE_METHODS == ("subscribeMigration",)
    book = MigrationBook()
    stream = PortalStream("wss://pumpportal.fun/api/data", _Clock(1_700_000_000), book)
    stream._ingest(json.dumps({"txType": "create", "mint": _PLAIN}))
    assert book.seen_ms(_PLAIN) is None
    stream._ingest(json.dumps({"txType": "migrate", "mint": _PLAIN}))
    assert book.seen_ms(_PLAIN) == 1_700_000_000_000
    stream._ingest(json.dumps({"txType": "migrate", "mint": _PLAIN}))
    assert book.pending() == 1


def test_migration_is_checked_at_age_then_twenty_and_forty_minutes() -> None:
    book = MigrationBook()
    book.note(_PLAIN, 0)
    offsets = eval_offsets(600, (1200, 2400))
    assert offsets == (600, 1200, 2400)
    assert book.due(599_000, offsets, 3) == []
    assert book.due(600_000, offsets, 3) == [_PLAIN]
    book.ack(_PLAIN)
    assert book.due(1_199_000, offsets, 3) == []
    assert book.due(1_200_000, offsets, 3) == [_PLAIN]
    book.ack(_PLAIN)
    assert book.due(2_400_000, offsets, 3) == [_PLAIN]
    book.ack(_PLAIN)
    assert book.due(9_000_000, offsets, 3) == []


def test_dust_pools_do_not_fail_a_locked_main_pool() -> None:
    rug = {
        "mintAuthority": None,
        "freezeAuthority": None,
        "creator": "Creator",
        "rugged": False,
        "risks": [],
        "token": {"supply": 1_000_000},
        "insiderNetworks": [],
        "markets": [
            _pool("100", "10000", "9008", "165"),
            _pool("0", "4", "4", "0.1"),
            _pool("0", "1", "1.6", "0.02"),
        ],
    }
    facts = build_facts(_MINT, rug, None)
    assert facts.lp_locked_pct == Decimal("100")
    assert facts.liquidity_usd == Decimal("19008")
    assert facts.quote_reserve_sol == Decimal("165")
    unlocked = {
        **rug,
        "markets": [_pool("100", "5000", "5000", "80"), _pool("0", "1000", "1000", "20")],
    }
    mixed = build_facts(_MINT, unlocked, None)
    assert mixed.lp_locked_pct == Decimal("0")


def test_insider_network_uses_raw_current_holding() -> None:
    # Live Rugcheck (Tm2iq..., 2026-12-05) had currentHolding == tokenAmount,
    # both in the same raw units as token.supply. 200 / 1000 is 20 percent.
    rug = {
        "token": {"supply": 1000},
        "insiderNetworks": [
            {"currentHolding": 150, "tokenAmount": 150},
            {"currentHolding": 50, "tokenAmount": 50},
        ],
        "markets": [],
    }
    assert build_facts(_MINT, rug, None).insider_network_pct == Decimal("20")
    held = build_facts(_MINT, {**rug, "insiderNetworks": []}, None)
    assert held.insider_network_pct == Decimal(0)
    absent = build_facts(_MINT, {**rug, "insiderNetworks": None}, None)
    assert absent.insider_network_pct is None
    missing = dict(rug)
    del missing["insiderNetworks"]
    assert build_facts(_MINT, missing, None).insider_network_pct is None
    cfg = load_funnel_config()
    over = evaluate_gates(_facts(insider_network_pct=Decimal("21")), cfg)
    assert "insider_network" in over.reasons
    under = evaluate_gates(_facts(insider_network_pct=Decimal("20")), cfg)
    assert "insider_network" not in under.reasons


def test_liquidity_floor_is_two_sided_and_ignores_the_low_liquidity_danger() -> None:
    cfg = load_funnel_config()
    assert cfg.min_entry_liquidity_usd == Decimal("8000")
    assert cfg.min_quote_reserve_sol == Decimal("70")
    thin = evaluate_gates(
        _facts(liquidity_usd=Decimal("7999"), quote_reserve_sol=Decimal("80")), cfg
    )
    assert "liquidity_floor" in thin.reasons
    shy = evaluate_gates(
        _facts(liquidity_usd=Decimal("9600"), quote_reserve_sol=Decimal("69")), cfg
    )
    assert "quote_reserve" in shy.reasons
    assert (
        "danger:Low Liquidity"
        not in evaluate_gates(_facts(danger_risks=("Low Liquidity",)), cfg).reasons
    )
    assert (
        "danger:Creator history of rugged tokens"
        in evaluate_gates(
            _facts(danger_risks=("Low Liquidity", "Creator history of rugged tokens")), cfg
        ).reasons
    )


def test_slippage_scales_only_under_5000_usd() -> None:
    cfg = load_funnel_config()
    assert (
        scaled_slippage_bps(
            cfg.slippage_bps,
            Decimal("8000"),
            below_usd=cfg.slippage_scales_below_usd,
            cap_bps=cfg.max_scaled_slippage_bps,
        )
        == 100
    )
    assert (
        scaled_slippage_bps(
            100,
            Decimal("2500"),
            below_usd=Decimal("5000"),
            cap_bps=500,
        )
        == 200
    )


def test_second_take_profit_rung_sells_another_forty_percent(tmp_path: Path) -> None:
    cfg = load_funnel_config()
    pos, _trade = open_position(_facts(), cfg, position_id="p1", ts="t", epoch_ms=0)
    original = pos.tokens_original
    first = plan_exit(
        pos,
        Mark(pos.entry_price * Decimal("1.6"), Decimal("20000"), Decimal("2"), False),
        cfg,
        1_000,
        kill=False,
    )
    assert first is not None
    assert first.tokens == original * Decimal("0.40")
    apply_exit(pos, first, cfg, ts="t", epoch_ms=1_000)
    second = plan_exit(
        pos,
        Mark(pos.entry_price * Decimal("2.6"), Decimal("20000"), Decimal("2"), False),
        cfg,
        2_000,
        kill=False,
    )
    assert second is not None
    # 0.80 is the cumulative share of the original bag, so this rung sells the next 40 percent.
    assert second.tokens < original * Decimal("0.5")
    assert abs(second.tokens - original * Decimal("0.40")) < Decimal("0.01")
    apply_exit(pos, second, cfg, ts="t", epoch_ms=2_000)
    assert abs(pos.tokens_remaining - original * Decimal("0.20")) < Decimal("0.01")


def test_report_does_not_pool_an_older_config_version(tmp_path: Path) -> None:
    cfg = load_funnel_config()
    path = tmp_path / "paper.sqlite"
    opened_ms = int(datetime(2026, 12, 5, 18, 0, tzinfo=UTC).timestamp() * 1000)
    old = Ledger(path, config_version="old")
    old.add_evaluation(
        ts="2026-12-01T00:00:00Z",
        epoch_ms=opened_ms - 4 * 86_400_000,
        facts=_facts(),
        passed=False,
        reasons=("stale_gate",),
        weight=None,
    )
    old.close()
    current = Ledger(path, config_version=cfg.config_version)
    current.add_evaluation(
        ts="2026-12-05T18:00:00Z",
        epoch_ms=opened_ms,
        facts=_facts(),
        passed=False,
        reasons=("quote_reserve",),
        weight=None,
    )
    current.close()
    text = render_report(replace(cfg, ledger_path=path))
    assert "config version: 2026-12-06-paper-measure" in text
    assert "stale_gate" not in text
    assert "quote_reserve" in text
    assert "promotion clock starts at the first row of a counted config version" in text
    assert "paper days on counted versions: 0" in text
    assert "2026-12-05T18:00:00Z" in text
    assert "2026-12-01" not in text
