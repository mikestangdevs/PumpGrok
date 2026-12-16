"""Measurement writers. Quotes and missed migrations do not change a fill."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.funnel.config import load_funnel_config
from pumpgrok.funnel.cycle import open_position
from pumpgrok.funnel.http_json import HttpResult
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.measure import (
    PUMP_PROGRAM,
    SeenMigration,
    exit_atoms,
    log_missed,
    quote_kwargs,
    read_gap_migrations,
    record_gap,
    remember_mark,
    remember_shadow,
    shadow_numbers,
)
from pumpgrok.funnel.migrations import MigrationBook
from pumpgrok.funnel.models import Mark, TokenFacts, Trade
from pumpgrok.funnel.sellability import SellQuote

_MINT = "95s8VkhKGH5QWiPZswDuhTXWvmZZNoRZvzVjtgUrfAe5"
_OTHER = "B" * 32


def _facts() -> TokenFacts:
    return TokenFacts(
        mint=_MINT,
        symbol="TEST",
        mint_revoked=True,
        freeze_revoked=True,
        lp_locked_pct=Decimal(100),
        lp_kind="amm",
        top10_holder_pct=Decimal(10),
        insider_network_pct=Decimal(0),
        volume_m5_usd=Decimal(4000),
        volume_h1_usd=Decimal(9000),
        liquidity_usd=Decimal(20000),
        price_usd=Decimal("0.001"),
        creator="Creator",
        creator_holder_pct=Decimal(1),
        rugged=False,
        danger_risks=(),
        decimals=6,
    )


def _ledger(tmp_path: Path) -> Ledger:
    cfg = load_funnel_config()
    return Ledger(tmp_path / "funnel.sqlite", config_version=cfg.config_version)


def test_exit_atoms_and_quote_kwargs_follow_the_callable() -> None:
    assert exit_atoms(Decimal(0), 6) is None
    assert exit_atoms(Decimal(1), None) is None
    assert exit_atoms(Decimal(1), 19) is None
    assert exit_atoms(Decimal("1.5"), 6) == 1_500_000
    assert quote_kwargs(lambda amount_atoms: amount_atoms, 5) == {"amount_atoms": 5}
    assert quote_kwargs(lambda: None, 5) == {}
    assert quote_kwargs(object(), 5) == {}
    assert quote_kwargs(lambda **_kwargs: None, 4) == {"amount_atoms": 4}


def test_shadow_numbers_compare_the_quote_with_the_flat_fill() -> None:
    empty = shadow_numbers(
        None,
        flat_price=Decimal(1),
        tokens=Decimal(1),
        flat_bps=100,
        mark=None,
        decimals=6,
    )
    assert empty.implied_price is None
    mark = Mark(Decimal(100), Decimal(1), None, None, price_native=Decimal(1))
    quote = SellQuote(
        "ok", Decimal("0.01"), Decimal(100), out_amount="1000000000", in_amount="1000000"
    )
    numbers = shadow_numbers(
        quote,
        flat_price=Decimal("0.001"),
        tokens=Decimal(2),
        flat_bps=50,
        mark=mark,
        decimals=6,
    )
    assert numbers.implied_price == Decimal(100)
    assert numbers.delta_price == Decimal("99.999")
    assert numbers.delta_proceeds_usd == numbers.delta_price * 2
    assert numbers.delta_bps == Decimal(50)
    blind = shadow_numbers(
        SellQuote("ok", None, None, out_amount="nope", in_amount="1"),
        flat_price=Decimal(1),
        tokens=Decimal(1),
        flat_bps=1,
        mark=mark,
        decimals=6,
    )
    assert blind.implied_price is None


def test_marks_gaps_and_missed_mints_are_rows_the_ledger_can_read(tmp_path: Path) -> None:
    cfg = load_funnel_config()
    ledger = _ledger(tmp_path)
    try:
        pos, _trade = open_position(
            _facts(),
            cfg,
            position_id="pos-1",
            ts="2026-01-01T00:00:00.000000Z",
            epoch_ms=1,
        )
        remember_mark(ledger, pos, None, pos.opened_ts, 1)
        remember_mark(
            ledger,
            pos,
            Mark(
                Decimal("0.002"),
                None,
                None,
                None,
                latency_ms=12,
                pair_created_at=9,
                price_change="up",
            ),
            pos.opened_ts,
            2,
        )
        gap_id = record_gap(ledger, 1_000, 4_000, "drop\nline\tnow")
        book = MigrationBook()
        book.note(_MINT, 1)
        inserted = log_missed(
            book,
            ledger,
            [SeenMigration(_MINT, 1), SeenMigration(_OTHER, 2)],
            source="rpc",
            gap_id=gap_id,
        )
        again = log_missed(
            MigrationBook(),
            ledger,
            [SeenMigration(_OTHER, 2)],
            source="rpc",
            gap_id=gap_id,
        )
        marks = list(
            ledger._conn().execute("SELECT price_usd FROM position_marks ORDER BY poll_ms")
        )
        gaps = list(ledger._conn().execute("SELECT reason FROM ws_gaps"))
        missed = list(ledger._conn().execute("SELECT mint FROM missed_migrations"))
    finally:
        ledger.close()

    assert inserted == 1
    assert again == 0
    assert marks[0]["price_usd"] is None
    assert Decimal(marks[1]["price_usd"]) == Decimal("0.002")
    assert gaps[0]["reason"] == "drop?line?now"
    assert [row["mint"] for row in missed] == [_OTHER]


def test_a_closed_ledger_does_not_raise_out_of_the_writers(tmp_path: Path) -> None:
    cfg = load_funnel_config()
    ledger = _ledger(tmp_path)
    pos, trade = open_position(
        _facts(),
        cfg,
        position_id="pos-1",
        ts="2026-01-01T00:00:00.000000Z",
        epoch_ms=1,
    )
    sold = Trade(
        position_id=trade.position_id,
        mint=trade.mint,
        symbol=trade.symbol,
        side="sell",
        ts=trade.ts,
        epoch_ms=trade.epoch_ms,
        size_usd=Decimal(1),
        fill_price=Decimal("0.002"),
        token_amount=Decimal(10),
        fee_usd=Decimal(0),
        slippage_usd=Decimal(0),
        pnl_usd=Decimal(1),
        reason="hard_stop",
    )
    ledger.close()
    remember_mark(ledger, pos, None, pos.opened_ts, 1)
    remember_shadow(ledger, sold, None, None, flat_bps=100, decimals=6)
    assert (
        log_missed(MigrationBook(), ledger, [SeenMigration(_OTHER, 1)], source="rpc", gap_id=1) == 0
    )


@pytest.mark.asyncio
async def test_gap_backfill_reads_migrate_transactions_and_stops_at_the_window() -> None:
    start_ms = 1_000_000
    end_ms = 2_000_000
    in_gap = 1_500
    migrate = {
        "result": {
            "meta": {
                "logMessages": ["Program log: Instruction: Migrate"],
                "postTokenBalances": [
                    {"mint": _MINT},
                    {"mint": "So11111111111111111111111111111111111111112"},
                ],
            },
            "transaction": {"message": {"accountKeys": [], "instructions": []}},
        }
    }
    fallback = {
        "result": {
            "meta": {"logMessages": ["Program log: Instruction: Migrate"], "postTokenBalances": []},
            "transaction": {
                "message": {
                    "accountKeys": [{"pubkey": PUMP_PROGRAM}, _OTHER],
                    "instructions": [{"programIdIndex": 0, "accounts": [0, 0, 1]}],
                }
            },
        }
    }
    pages = {
        "getSignaturesForAddress": [
            HttpResult(
                200,
                {
                    "result": [
                        {"signature": "sig-in", "blockTime": in_gap},
                        {"signature": "sig-key", "blockTime": in_gap},
                        {"signature": "bad", "err": {"code": 1}, "blockTime": in_gap},
                        {"signature": "sig-none", "blockTime": None},
                        {"signature": "sig-old", "blockTime": 1},
                    ]
                },
            )
        ],
        "getTransaction": [
            HttpResult(200, migrate),
            HttpResult(200, fallback),
        ],
    }

    async def rpc(method: str, params: list[object]) -> HttpResult:
        del params
        queue = pages[method]
        if not queue:
            return HttpResult(200, {"result": []})
        return queue.pop(0)

    assert await read_gap_migrations(rpc, end_ms, start_ms) == []
    found = await read_gap_migrations(rpc, start_ms, end_ms)
    assert [(row.mint, row.migrated_ms) for row in found] == [
        (_MINT, in_gap * 1000),
        (_OTHER, in_gap * 1000),
    ]


@pytest.mark.asyncio
async def test_a_failed_signature_page_ends_the_backfill() -> None:
    async def rpc(method: str, params: list[object]) -> HttpResult:
        del method, params
        return HttpResult(503, None)

    assert await read_gap_migrations(rpc, 0, 1_000) == []
