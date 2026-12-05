"""Null insider networks, dust versus blind LP, retries, and ghost skips."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.funnel.config import load_funnel_config
from pumpgrok.funnel.feed import LoadOutcome, _with_chain
from pumpgrok.funnel.gates import evaluate_gates
from pumpgrok.funnel.http_json import HttpResult
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import build_facts
from pumpgrok.funnel.migrations import MigrationBook, eval_offsets
from pumpgrok.funnel.models import TokenFacts
from pumpgrok.funnel.pda import derive_pool, parse_pool_accounts
from pumpgrok.funnel.retry import retry_fetch
from pumpgrok.funnel.session import run_once
from pumpgrok.funnel.signals import NullSignal
from pumpgrok.replay.clock import FixtureClock

_MINT = "95s8VkhKGH5QWiPZswDuhTXWvmZZNoRZvzVjtgUrfAe5"
_POOL = "GPcFCG9Dsi8fVpvTyAnSj2p5sEKdJUGpoCxZ3ZRrdRwq"


def _complete(**extra: object) -> dict[str, object]:
    row: dict[str, object] = {
        "token": {"supply": 1000},
        "topHolders": [{"address": "Wallet", "pct": Decimal("10")}],
        "markets": [],
        "insiderNetworks": None,
    }
    row.update(extra)
    return row


def test_complete_report_reads_null_empty_and_missing_as_zero() -> None:
    null_row = build_facts(_MINT, _complete(), None)
    assert null_row.insider_network_pct == Decimal(0)
    assert null_row.insider_state == "null"
    empty = build_facts(_MINT, _complete(insiderNetworks=[]), None)
    assert empty.insider_network_pct == Decimal(0)
    assert empty.insider_state == "list"
    missing = _complete()
    del missing["insiderNetworks"]
    absent = build_facts(_MINT, missing, None)
    assert absent.insider_network_pct == Decimal(0)
    assert absent.insider_state == "absent"
    listed = build_facts(
        _MINT,
        _complete(insiderNetworks=[{"currentHolding": 200}]),
        None,
    )
    assert listed.insider_network_pct == Decimal("20")
    assert listed.insider_state == "list"
    incomplete = build_facts(_MINT, {"token": {"supply": 1000}, "insiderNetworks": None}, None)
    assert incomplete.insider_network_pct is None


def test_dust_pool_is_not_called_blind_and_chain_burn_fills_a_missing_lock() -> None:
    cfg = load_funnel_config()
    dust = build_facts(
        _MINT,
        _complete(
            markets=[
                {
                    "marketType": "pump_fun_amm",
                    "lp": {
                        "lpLockedPct": Decimal("100"),
                        "baseUSD": Decimal("2"),
                        "quoteUSD": Decimal("2"),
                        "quote": Decimal("0.04"),
                        "quoteMint": "So11111111111111111111111111111111111111112",
                    },
                }
            ]
        ),
        None,
    )
    assert dust.lp_issue == "dust"
    assert "lp_dust_pool" in evaluate_gates(dust, cfg).reasons
    blind = TokenFacts(
        mint=_MINT,
        symbol="T",
        mint_revoked=True,
        freeze_revoked=True,
        lp_locked_pct=None,
        lp_kind="amm",
        top10_holder_pct=Decimal("10"),
        insider_network_pct=Decimal(0),
        volume_m5_usd=Decimal("5000"),
        volume_h1_usd=Decimal("20000"),
        liquidity_usd=Decimal("9000"),
        price_usd=Decimal("0.001"),
        creator="Creator",
        creator_holder_pct=Decimal("1"),
        rugged=False,
        danger_risks=(),
        lp_issue="blind",
    )
    burned = _with_chain(blind, True, Decimal("80"))
    assert burned.lp_locked_pct == Decimal(100)
    assert burned.lp_issue == ""
    assert burned.onchain_lp_burned is True
    assert "lp_blind" not in evaluate_gates(burned, cfg).reasons


def test_pool_derivation_matches_a_live_rugcheck_pool() -> None:
    assert derive_pool(_MINT) == _POOL
    raw = b"\x00" * 107 + b"\x02" + b"\x00" * 103
    parsed = parse_pool_accounts(raw)
    assert parsed is not None
    assert len(parsed) == 2
    assert parsed[0] != parsed[1]


@pytest.mark.asyncio
async def test_retry_stops_at_three_and_404_does_not_retry() -> None:
    calls = {"n": 0}
    slept: list[float] = []

    async def get() -> HttpResult:
        calls["n"] += 1
        return HttpResult(429, None, None)

    async def sleep(delay: float) -> None:
        slept.append(delay)

    result = await retry_fetch(get, sleep)
    assert result.status == 429
    assert calls["n"] == 3
    assert slept == [1, 2]

    async def missing() -> HttpResult:
        calls["n"] += 1
        return HttpResult(404, None, None)

    calls["n"] = 0
    slept.clear()
    result = await retry_fetch(missing, sleep)
    assert result.status == 404
    assert calls["n"] == 1
    assert slept == []


def test_a_held_mint_is_not_due_and_a_finished_mint_is_dropped() -> None:
    book = MigrationBook()
    book.note(_MINT, 0)
    offsets = eval_offsets(600, (1200, 2400))
    book.hold(_MINT, 700_000)
    assert book.due(600_000, offsets, 3) == []
    assert book.due(700_000, offsets, 3) == [_MINT]
    book.finish(_MINT)
    assert book.due(9_000_000, offsets, 3) == []


@pytest.mark.asyncio
async def test_a_ghost_migration_is_recorded_and_not_retried(tmp_path: Path) -> None:
    cfg = replace(
        load_funnel_config(),
        ledger_path=tmp_path / "paper.sqlite",
        kill_switch_file=tmp_path / "KILL",
    )
    feed = _GhostFeed()
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    try:
        await run_once(feed, ledger, cfg, FixtureClock(1_700_000_000), NullSignal())
        await run_once(feed, ledger, cfg, FixtureClock(1_700_000_100), NullSignal())
        reasons = [
            str(row["reasons"])
            for row in ledger._conn().execute("SELECT reasons FROM evaluations")
        ]
    finally:
        ledger.close()
    assert reasons == ["migrate_ghost"]
    assert feed.calls == 1


class _GhostFeed:
    def __init__(self) -> None:
        self.calls = 0
        self._done = False

    async def start(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def status(self) -> str:
        return "scripted"

    async def poll_mints(self) -> list[str]:
        return [] if self._done else [_MINT]

    async def load_checked(self, mint: str) -> LoadOutcome:
        del mint
        self.calls += 1
        return LoadOutcome(None, "migrate_ghost", False, True)

    def finish_migration(self, mint: str) -> None:
        del mint
        self._done = True

    async def load(self, mint: str) -> None:
        del mint
        return None

    async def mark(self, mint: str, *, want_creator: bool) -> None:
        del mint, want_creator
        return None
