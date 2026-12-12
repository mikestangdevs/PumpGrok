"""One paper cycle against a fake public source."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from hlpaper.engine import boot, run_cycle
from hlpaper.ledger import SCHEMA, Ledger
from hlpaper.macro import MacroEvent
from hlpaper.models import CONFIRM_VARIANT, MAKER_VARIANT, WIDE_VARIANT, Position
from hlpaper.portfolio import tighten_stop
from tests.support import NOW, NOW_MS, FakeSource, book_payload, candle_rows, meta_payload, settings


def _cfg():
    return settings(
        universe=("BTC",),
        freeze_enabled=False,
        whales_enabled=False,
        range_block_fraction=Decimal(0),
        quiet_volume_ratio=Decimal(0),
    )


def _app(tmp_path: Path, source: FakeSource | None = None):
    cfg = _cfg()
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source or FakeSource(), ledger, tmp_path / "KILL")
    return app


def test_schema_stamps_config_version() -> None:
    for statement in SCHEMA.split(";"):
        if "CREATE TABLE" in statement:
            assert "config_version" in statement


def test_cycle_opens_at_the_book_not_the_mark(tmp_path: Path) -> None:
    source = FakeSource()
    app = _app(tmp_path, source)
    run_cycle(app, NOW)
    opens = app.ledger.query("SELECT * FROM trades WHERE action = 'open'")
    baseline = [row for row in opens if row["variant"] == 3]
    assert len(baseline) == 1
    for row in opens:
        assert row["price"] == "100.5"
        assert row["config_version"] == app.cfg.config_version
        assert row["price"] != "100"
    assert {row["variant"] for row in baseline} == {3}
    assert MAKER_VARIANT not in {row["variant"] for row in opens}
    assert {row["variant"] for row in opens} >= {3, WIDE_VARIANT, CONFIRM_VARIANT}
    decisions = app.ledger.query(
        "SELECT entry_bias, reasons, trend, trend_1h, trend_4h, agree_4h FROM decisions"
    )
    assert decisions[0]["entry_bias"] == "long"
    assert decisions[0]["trend_1h"] == "long"
    assert decisions[0]["trend"] == "long"
    assert decisions[0]["trend_4h"] == "long"
    assert int(decisions[0]["agree_4h"]) == 1
    features = app.ledger.query("SELECT COUNT(*) AS n FROM level_features")
    assert int(features[0]["n"]) > 0


def test_low_max_leverage_skips_that_variant(tmp_path: Path) -> None:
    source = FakeSource()
    source.meta = meta_payload(max_leverage=3, mark="100")
    cfg = settings(
        universe=("BTC",),
        leverages=(3, 10),
        freeze_enabled=False,
        whales_enabled=False,
        range_block_fraction=Decimal(0),
        quiet_volume_ratio=Decimal(0),
    )
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    actions = {
        (row["variant"], row["action"], row["reason"])
        for row in app.ledger.query("SELECT variant, action, reason FROM variant_actions")
    }
    assert (3, "open", "entry") in actions
    assert (10, "skip", "leverage_above_asset_max") in actions


def test_liquidation_wave_blocks_entries(tmp_path: Path) -> None:
    source = FakeSource()
    source.okx = {
        "data": [
            {
                "instId": "BTC-USDT-SWAP",
                "details": [
                    {
                        "bkPx": "100",
                        "sz": "20000000",
                        "ts": str(int(NOW.timestamp() * 1000)),
                    }
                ],
            }
        ]
    }
    cfg = settings(
        universe=("BTC",),
        whales_enabled=False,
        range_block_fraction=Decimal(0),
        quiet_volume_ratio=Decimal(0),
    )
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    reasons = [row["reason"] for row in app.ledger.query("SELECT reason FROM variant_actions")]
    assert reasons
    assert all("liq_freeze" in reason for reason in reasons)
    assert app.ledger.query("SELECT * FROM trades") == []
    first = app.ledger.query("SELECT COUNT(*) AS n FROM tape_liquidations")[0]["n"]
    assert first >= 1
    run_cycle(app, NOW + timedelta(seconds=60))
    second = app.ledger.query("SELECT COUNT(*) AS n FROM tape_liquidations")[0]["n"]
    assert second > first


def test_kill_file_flattens_on_the_next_cycle(tmp_path: Path) -> None:
    source = FakeSource()
    source.meta = meta_payload(mark="100.5")
    source.book = book_payload(bid="100.5", ask="100.5")
    app = _app(tmp_path, source)
    run_cycle(app, NOW)
    assert app.books[3].positions
    app.kill_path.write_text("stop", encoding="utf-8")
    run_cycle(app, NOW)
    assert app.books[3].positions == {}
    closes = app.ledger.query("SELECT reason FROM trades WHERE action = 'close'")
    assert closes
    assert all(str(row["reason"]).startswith("kill") for row in closes)


def test_restart_reloads_the_open_position(tmp_path: Path) -> None:
    app = _app(tmp_path)
    run_cycle(app, NOW)
    app.ledger.close()
    cfg = _cfg()
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    restored = boot(cfg, FakeSource(), ledger, tmp_path / "KILL")
    assert "BTC" in restored.books[3].positions
    assert restored.books[3].positions["BTC"].entry == Decimal("100.5")


def test_wide_stop_fails_the_two_times_rule(tmp_path: Path) -> None:
    source = FakeSource()
    wide = candle_rows()
    for row in wide:
        px = Decimal(row["c"])
        row["h"] = format(px * Decimal("1.2"), "f")
        row["l"] = format(px * Decimal("0.8"), "f")
    source.candles = wide
    app = _app(tmp_path, source)
    run_cycle(app, NOW)
    reasons = {row["reason"] for row in app.ledger.query("SELECT reason FROM variant_actions")}
    assert "liq_distance" in reasons
    assert app.ledger.query("SELECT * FROM trades") == []


def test_hash_drift_warns(tmp_path: Path, caplog) -> None:
    import logging

    from hlpaper.engine import note_config_hash

    cfg = _cfg()
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    note_config_hash(ledger, cfg.config_version, "abc")
    with caplog.at_level(logging.WARNING):
        note_config_hash(ledger, cfg.config_version, "def")
    assert "bump config_version" in caplog.text


def _quiet_cfg(**overrides: object):
    return settings(
        universe=("BTC",),
        freeze_enabled=False,
        whales_enabled=False,
        range_block_fraction=Decimal(0),
        quiet_volume_ratio=Decimal(0),
        **overrides,
    )


def test_macro_freeze_blocks_entries_and_keeps_the_open_stop(tmp_path: Path) -> None:
    cfg = _quiet_cfg(macro_events=())
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, FakeSource(), ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    stops = {
        lev: book.positions["BTC"].stop
        for lev, book in app.books.items()
        if "BTC" in book.positions
    }
    assert len(stops) == 1
    later = NOW + timedelta(minutes=30)
    app.cfg = _quiet_cfg(macro_events=(MacroEvent("FOMC", later, True),))
    run_cycle(app, later)
    assert app.ledger.query("SELECT * FROM trades WHERE action = 'close'") == []
    for lev, book in app.books.items():
        assert book.positions["BTC"].stop == stops[lev]
    reasons = [
        row["reason"]
        for row in app.ledger.query("SELECT reason FROM variant_actions")
        if "macro_freeze" in str(row["reason"])
    ]
    assert reasons
    assert set(reasons) == {"filter:macro_freeze:FOMC"}
    tagged = app.ledger.query("SELECT event_tag, entry_bias FROM decisions ORDER BY id")
    assert tagged[-1]["event_tag"] == "FOMC"
    assert tagged[-1]["entry_bias"] == "flat"


def test_nfp_is_logged_and_does_not_block(tmp_path: Path) -> None:
    cfg = _quiet_cfg(macro_events=(MacroEvent("NFP", NOW, False),))
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, FakeSource(), ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    assert app.ledger.query("SELECT * FROM trades WHERE action = 'open'")
    reasons = app.ledger.query("SELECT reasons, event_tag, entry_bias FROM decisions")
    assert reasons[0]["event_tag"] == "NFP"
    assert reasons[0]["entry_bias"] == "long"
    assert "macro_freeze" not in str(reasons[0]["reasons"])
    skips = app.ledger.query("SELECT reason FROM variant_actions WHERE action = 'skip'")
    assert all("macro_freeze" not in str(row["reason"]) for row in skips)


def test_ledger_liq_is_rewritten_from_entry_without_funding(tmp_path: Path) -> None:
    source = FakeSource()
    cfg = _quiet_cfg(macro_events=())
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    pos = app.books[3].positions["BTC"]
    correct = pos.liq
    pos.liq = correct + Decimal(5)
    app.ledger.conn.execute("UPDATE positions SET liq_px = ? WHERE id = ?", ("9", pos.row_id))
    app.ledger.commit()
    run_cycle(app, NOW + timedelta(minutes=10))
    row = app.ledger.query(
        "SELECT liq_px FROM positions WHERE status = 'open' AND variant = 3 AND coin = 'BTC'"
    )[0]
    assert Decimal(str(row["liq_px"])) == correct
    assert app.books[3].positions["BTC"].liq == correct


def test_displayed_liq_stays_on_the_entry_fill(tmp_path: Path) -> None:
    source = FakeSource()
    cfg = _quiet_cfg(macro_events=())
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    liq = app.books[3].positions["BTC"].liq
    source.meta = meta_payload(mark="150")
    source.book = book_payload(bid="150", ask="150.5")
    run_cycle(app, NOW + timedelta(minutes=30))
    assert app.books[3].positions["BTC"].liq == liq


def test_wide_trail_only_tightens_and_4h_can_disagree(tmp_path: Path) -> None:
    source = FakeSource()
    source.candles_4h = candle_rows(end="100", step="0.999")
    cfg = _quiet_cfg(macro_events=())
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    assert "BTC" in app.books[3].positions
    assert "BTC" not in app.research["4h"].positions
    reasons = {
        row["reason"]
        for row in app.ledger.query(
            "SELECT reason FROM variant_actions WHERE variant = ?", (CONFIRM_VARIANT,)
        )
    }
    assert "4h_disagree" in reasons
    wide = app.research["wide"].positions["BTC"]
    initial = wide.stop
    assert tighten_stop(wide, wide.entry * Decimal("1.05"), Decimal("1"), Decimal("2.75"))
    tightened = wide.stop
    assert tightened > initial
    assert not tighten_stop(wide, wide.entry, Decimal("1"), Decimal("2.75"))
    assert wide.stop == tightened


def test_trail_helper_ignores_a_looser_short_stop() -> None:
    pos = Position(
        coin="BTC",
        side=-1,
        qty=Decimal(1),
        entry=Decimal(100),
        stop=Decimal(110),
        liq=Decimal(130),
        leverage=3,
        isolated_margin=Decimal(10),
        initial_margin=Decimal(10),
        fees=Decimal(0),
        funding=Decimal(0),
        opened_ts="",
        opened_ms=0,
        last_funding_hour=0,
        config_version="",
        config_hash="",
    )
    assert tighten_stop(pos, Decimal(90), Decimal(2), Decimal("2.75"))
    held = pos.stop
    assert held < Decimal(110)
    assert not tighten_stop(pos, Decimal(100), Decimal(2), Decimal("2.75"))
    assert pos.stop == held


def test_partial_bar_does_not_regime_exit(tmp_path: Path) -> None:
    source = FakeSource()
    app = _app(tmp_path, source)
    run_cycle(app, NOW)
    assert "BTC" in app.books[3].positions
    flat = candle_rows(end="100", step="1")
    partial = dict(flat[-1])
    partial["t"] = str(NOW_MS)
    partial["o"] = partial["h"] = partial["l"] = partial["c"] = "1"
    source.candles = flat + [partial]
    app.candles.clear()
    app.candles_4h.clear()
    run_cycle(app, NOW + timedelta(seconds=60))
    assert "BTC" in app.books[3].positions
    latest = app.ledger.query(
        "SELECT trend, trend_1h, entry_bias FROM decisions ORDER BY id DESC LIMIT 1"
    )[0]
    assert latest["trend"] == "flat"
    assert latest["trend_1h"] == "flat"
    assert latest["entry_bias"] == "flat"


def test_base_book_trail_arms_then_only_tightens(tmp_path: Path) -> None:
    source = FakeSource()
    app = _app(tmp_path, source)
    run_cycle(app, NOW)
    pos = app.books[3].positions["BTC"]
    initial = pos.stop
    atr = pos.entry - initial
    # Initial stop is 1.5 ATR, so one ATR of price is two thirds of that distance.
    one_atr = atr / Decimal("1.5")
    quiet = pos.entry + one_atr * Decimal("0.4")
    source.meta = meta_payload(mark=format(quiet, "f"))
    source.book = book_payload(bid=format(quiet, "f"), ask=format(quiet + Decimal("0.5"), "f"))
    run_cycle(app, NOW + timedelta(minutes=5))
    assert app.books[3].positions["BTC"].stop == initial
    favor = pos.entry + one_atr * Decimal(2)
    source.meta = meta_payload(mark=format(favor, "f"))
    source.book = book_payload(bid=format(favor, "f"), ask=format(favor + Decimal("0.5"), "f"))
    run_cycle(app, NOW + timedelta(minutes=10))
    tightened = app.books[3].positions["BTC"].stop
    assert tightened > initial
    mid = (tightened + favor) / Decimal(2)
    source.meta = meta_payload(mark=format(mid, "f"))
    source.book = book_payload(bid=format(mid, "f"), ask=format(mid + Decimal("0.5"), "f"))
    run_cycle(app, NOW + timedelta(minutes=15))
    assert app.books[3].positions["BTC"].stop == tightened
    assert "BTC" in app.research["4h"].positions
    assert (
        app.research["4h"].positions["BTC"].stop > app.research["4h"].positions["BTC"].entry - atr
    )


def test_side_cap_leaves_the_other_side_open(tmp_path: Path) -> None:
    source = FakeSource()
    source.meta = _two_coin_meta()
    cfg = settings(
        universe=("BTC", "ETH"),
        freeze_enabled=False,
        whales_enabled=False,
        range_block_fraction=Decimal(0),
        quiet_volume_ratio=Decimal(0),
        macro_events=(),
        max_per_side=1,
        max_open_positions=2,
        max_hold_hours=0,
        replace_flat=False,
    )
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    assert "BTC" in app.books[3].positions
    assert "ETH" not in app.books[3].positions
    reasons = {
        row["reason"]
        for row in app.ledger.query(
            "SELECT reason FROM variant_actions WHERE variant = 3 AND coin = 'ETH'"
        )
    }
    assert reasons == {"side_cap"}


def test_stale_flat_position_exits_and_a_winner_stays(tmp_path: Path) -> None:
    source = FakeSource()
    cfg = _quiet_cfg(macro_events=(), max_hold_hours=48)
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    young = app.research["wide"].positions["BTC"]
    app.books[3].positions["BTC"].opened_ms = NOW_MS - 49 * 3_600_000
    source.candles = candle_rows(end="100", step="1")
    app.candles.clear()
    app.candles_4h.clear()
    run_cycle(app, NOW + timedelta(hours=1))
    assert "BTC" not in app.books[3].positions
    assert "BTC" in app.research["wide"].positions
    reasons = {
        str(row["reason"])
        for row in app.ledger.query(
            "SELECT reason FROM trades WHERE action = 'close' AND variant = 3"
        )
    }
    assert "stale" in reasons
    assert young.opened_ms == NOW_MS


def test_retired_five_keeps_history_and_takes_no_new_trades(tmp_path: Path) -> None:
    cfg = _quiet_cfg(macro_events=())
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    ledger.save_variant(
        (5, "9000", "0", "2026-12-05", "10000", "", cfg.config_version, cfg.config_hash)
    )
    ledger.insert_position(
        (
            5,
            "ETH",
            "long",
            "1",
            "100",
            "90",
            "80",
            5,
            "10",
            "10",
            "0",
            "0",
            "2026-12-05T00:00:00Z",
            NOW_MS - 1000,
            "",
            "open",
            "",
            "0",
            0,
            cfg.config_version,
            cfg.config_hash,
        )
    )
    ledger.insert_trade(
        (
            "2026-12-07T00:00:00Z",
            1,
            "2026-12-07.1",
            "old",
            5,
            "ETH",
            "long",
            "close",
            "1",
            "100",
            "0",
            "100",
            "stop",
            "1",
        )
    )
    ledger.commit()
    app = boot(cfg, FakeSource(), ledger, tmp_path / "KILL")
    assert app.books[5].entries_enabled is False
    assert "ETH" in app.books[5].positions
    run_cycle(app, NOW)
    opened = app.ledger.query("SELECT * FROM trades WHERE variant = 5 AND action = 'open'")
    assert opened == []
    skipped = app.ledger.query(
        "SELECT reason FROM variant_actions WHERE variant = 5 AND coin = 'BTC'"
    )
    assert skipped
    assert all(row["reason"] == "retired" for row in skipped)
    from hlpaper.report import render_report

    text = render_report(app.ledger, cfg)
    assert "variant 5x retired" in text
    assert "prior-version variants kept in the ledger: 5x" in text


def test_retired_ten_keeps_history_and_takes_no_new_trades(tmp_path: Path) -> None:
    cfg = _quiet_cfg(macro_events=())
    assert 10 not in cfg.leverages
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    ledger.save_variant(
        (10, "9000", "0", "2026-12-05", "10000", "", cfg.config_version, cfg.config_hash)
    )
    ledger.insert_position(
        (
            10,
            "ETH",
            "long",
            "1",
            "100",
            "90",
            "80",
            10,
            "10",
            "10",
            "0",
            "0",
            "2026-12-05T00:00:00Z",
            NOW_MS - 1000,
            "",
            "open",
            "",
            "0",
            0,
            cfg.config_version,
            cfg.config_hash,
        )
    )
    ledger.insert_trade(
        (
            "2026-12-07T00:00:00Z",
            1,
            "2026-12-07.1",
            "old",
            10,
            "ETH",
            "long",
            "close",
            "1",
            "100",
            "0",
            "100",
            "stop",
            "1",
        )
    )
    ledger.commit()
    app = boot(cfg, FakeSource(), ledger, tmp_path / "KILL")
    assert app.books[10].entries_enabled is False
    assert "ETH" in app.books[10].positions
    run_cycle(app, NOW)
    opened = app.ledger.query("SELECT * FROM trades WHERE variant = 10 AND action = 'open'")
    assert opened == []
    skipped = app.ledger.query(
        "SELECT reason FROM variant_actions WHERE variant = 10 AND coin = 'BTC'"
    )
    assert skipped
    assert all(row["reason"] == "retired" for row in skipped)
    from hlpaper.report import render_report

    text = render_report(app.ledger, cfg)
    assert "variant 10x retired" in text
    assert "prior-version variants kept in the ledger: 10x" in text


def test_old_decision_table_gains_regime_columns(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE decisions (
          id INTEGER PRIMARY KEY,
          ts TEXT NOT NULL,
          event_tag TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.commit()
    conn.close()
    cfg = _cfg()
    ledger = Ledger(path, cfg.config_version, cfg.config_hash)
    cols = {str(row[1]) for row in ledger.query("PRAGMA table_info(decisions)")}
    assert {"event_tag", "trend_1h", "trend_4h", "agree_4h"} <= cols


def _two_coin_meta() -> list[object]:
    payload = meta_payload()
    meta = payload[0]
    assert isinstance(meta, dict)
    universe = meta["universe"]
    assert isinstance(universe, list)
    first = universe[0]
    assert isinstance(first, dict)
    second = dict(first)
    second["name"] = "ETH"
    ctxs = payload[1]
    assert isinstance(ctxs, list)
    return [
        {"universe": [first, second], "marginTables": meta["marginTables"]},
        [ctxs[0], ctxs[0]],
    ]
