"""Maker-first entries: through-fills, timeout, and same-side replace."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from hlpaper.engine import boot, run_cycle
from hlpaper.ledger import Ledger
from hlpaper.models import MAKER_VARIANT
from hlpaper.portfolio import book_equity
from hlpaper.report import render_report
from tests.support import NOW, FakeSource, book_payload, meta_payload, settings


def _cfg(**overrides: object):
    base: dict[str, object] = {
        "universe": ("BTC",),
        "freeze_enabled": False,
        "whales_enabled": False,
        "range_block_fraction": Decimal(0),
        "quiet_volume_ratio": Decimal(0),
        "macro_events": (),
    }
    base.update(overrides)
    return settings(**base)


def _boot(tmp_path: Path, source: FakeSource, **overrides: object):
    cfg = _cfg(**overrides)
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    return boot(cfg, source, ledger, tmp_path / "KILL")


def test_maker_book_blocks_same_side_replace(tmp_path: Path) -> None:
    app = _boot(tmp_path, FakeSource())
    assert app.research["maker"].allow_same_side_replace is False
    assert app.research["maker"].maker_first is True
    assert app.books[3].allow_same_side_replace is True


def test_resting_bid_fills_only_when_price_trades_through(tmp_path: Path) -> None:
    source = FakeSource()
    app = _boot(tmp_path, source)
    run_cycle(app, NOW)
    assert "BTC" not in app.research["maker"].positions
    assert (MAKER_VARIANT, "BTC") in app.resting
    run_cycle(app, NOW + timedelta(seconds=60))
    assert "BTC" not in app.research["maker"].positions
    source.meta = meta_payload(mark="99")
    source.book = book_payload(bid="99", ask="99.5")
    run_cycle(app, NOW + timedelta(seconds=120))
    pos = app.research["maker"].positions["BTC"]
    assert pos.entry == Decimal(100)
    opened = app.ledger.query(
        "SELECT price, fee, notional, liquidity FROM trades WHERE variant = ? AND action = 'open'",
        (MAKER_VARIANT,),
    )
    assert len(opened) == 1
    row = opened[0]
    assert row["liquidity"] == "maker"
    assert row["price"] == "100"
    assert Decimal(row["fee"]) / Decimal(row["notional"]) == Decimal("0.00015")
    text = render_report(app.ledger, app.cfg)
    assert "maker_entries: 1" in text
    assert "taker_entries: 0" in text
    assert "maker_fee_savings_usd:" in text
    assert "variant maker" in text


def test_timeout_falls_back_to_the_taker_book(tmp_path: Path) -> None:
    source = FakeSource()
    app = _boot(tmp_path, source, maker_timeout_cycles=2)
    run_cycle(app, NOW)
    run_cycle(app, NOW + timedelta(seconds=60))
    assert "BTC" not in app.research["maker"].positions
    run_cycle(app, NOW + timedelta(seconds=120))
    pos = app.research["maker"].positions["BTC"]
    assert pos.entry == Decimal("100.5")
    row = app.ledger.query(
        "SELECT fee, notional, liquidity, reason FROM trades WHERE variant = ? AND action = 'open'",
        (MAKER_VARIANT,),
    )[0]
    assert row["liquidity"] == "taker"
    assert row["reason"] == "maker_taker"
    assert Decimal(row["fee"]) / Decimal(row["notional"]) == Decimal("0.00045")


def test_timeout_can_cancel_instead_of_crossing(tmp_path: Path) -> None:
    source = FakeSource()
    app = _boot(tmp_path, source, maker_timeout_cycles=1, maker_timeout_taker=False)
    run_cycle(app, NOW)
    assert app.research["maker"].cash < app.cfg.starting_equity
    run_cycle(app, NOW + timedelta(seconds=60))
    assert app.research["maker"].positions == {}
    cancelled = app.ledger.query(
        "SELECT status FROM resting_orders WHERE variant = ? AND status = 'cancelled'",
        (MAKER_VARIANT,),
    )
    assert cancelled
    taker = app.ledger.query(
        "SELECT liquidity FROM trades WHERE variant = ? AND action = 'open'",
        (MAKER_VARIANT,),
    )
    assert taker == []
    equity = book_equity(app.research["maker"], {"BTC": Decimal(100)})
    assert equity == app.cfg.starting_equity


def test_stop_exit_stays_on_the_taker_schedule(tmp_path: Path) -> None:
    source = FakeSource()
    app = _boot(tmp_path, source)
    run_cycle(app, NOW)
    source.meta = meta_payload(mark="99")
    source.book = book_payload(bid="99", ask="99.5")
    run_cycle(app, NOW + timedelta(seconds=60))
    pos = app.research["maker"].positions["BTC"]
    mark = pos.stop - Decimal("0.01")
    assert mark > pos.liq
    source.meta = meta_payload(mark=format(mark, "f"))
    source.book = book_payload(bid=format(mark, "f"), ask=format(mark + Decimal("0.1"), "f"))
    run_cycle(app, NOW + timedelta(seconds=120))
    assert "BTC" not in app.research["maker"].positions
    row = app.ledger.query(
        """
        SELECT fee, notional, reason FROM trades
        WHERE variant = ? AND action = 'close'
        """,
        (MAKER_VARIANT,),
    )[0]
    assert str(row["reason"]).startswith("stop")
    assert Decimal(row["fee"]) / Decimal(row["notional"]) == Decimal("0.00045")


def test_old_ledger_gains_liquidity_and_resting_orders(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE trades (
          id INTEGER PRIMARY KEY,
          ts TEXT NOT NULL,
          ts_ms INTEGER NOT NULL,
          config_version TEXT NOT NULL,
          config_hash TEXT NOT NULL,
          variant INTEGER NOT NULL,
          coin TEXT NOT NULL,
          side TEXT NOT NULL,
          action TEXT NOT NULL,
          qty TEXT NOT NULL,
          price TEXT NOT NULL,
          fee TEXT NOT NULL,
          notional TEXT NOT NULL,
          reason TEXT NOT NULL,
          realized_pnl TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()
    cfg = _cfg()
    ledger = Ledger(path, cfg.config_version, cfg.config_hash)
    cols = {str(row[1]) for row in ledger.query("PRAGMA table_info(trades)")}
    assert "liquidity" in cols
    names = ledger.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    tables = {str(row[0]) for row in names}
    assert "resting_orders" in tables
    ledger.insert_trade(
        (
            "2026-12-11T00:00:00Z",
            1,
            cfg.config_version,
            cfg.config_hash,
            3,
            "BTC",
            "long",
            "open",
            "1",
            "100",
            "0.045",
            "100",
            "entry",
            "0",
        ),
        liquidity="taker",
    )
    stored = ledger.query("SELECT liquidity FROM trades")[0]["liquidity"]
    assert stored == "taker"
