"""Tier assignment, the per-hold cap, and the uncapped flat log."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from oishadow.book import settle_all
from oishadow.config import load_settings
from oishadow.parse import parse_html
from oishadow.sizing import CapSlot, allocate_cap, tier_usd
from oishadow.store import Store
from oishadow.tests.support import widget
from oishadow.timing import Q_MS, entry_open_ms, exit_open_ms, funding_hour_ids, parse_ms


def test_tier_assignment_uses_config_dollars() -> None:
    cfg = load_settings()
    both = tier_usd(
        "fade_green",
        3,
        10,
        both_usd=cfg.tier_fade_green_both_usd,
        single_usd=cfg.tier_fade_green_single_usd,
        red_usd=cfg.tier_cont_red_usd,
    )
    streak_only = tier_usd(
        "fade_green",
        4,
        9,
        both_usd=cfg.tier_fade_green_both_usd,
        single_usd=cfg.tier_fade_green_single_usd,
        red_usd=cfg.tier_cont_red_usd,
    )
    stars_only = tier_usd(
        "fade_green",
        1,
        10,
        both_usd=cfg.tier_fade_green_both_usd,
        single_usd=cfg.tier_fade_green_single_usd,
        red_usd=cfg.tier_cont_red_usd,
    )
    red = tier_usd(
        "cont_red",
        3,
        1,
        both_usd=cfg.tier_fade_green_both_usd,
        single_usd=cfg.tier_fade_green_single_usd,
        red_usd=cfg.tier_cont_red_usd,
    )
    assert both == 2_000
    assert streak_only == 1_000
    assert stars_only == 1_000
    assert red == 500


def test_cap_skips_the_fill_that_would_exceed_and_releases_on_exit() -> None:
    cap = 6_000.0
    size = 2_000.0
    slots = [
        CapSlot(1, 0, 100, "a", size),
        CapSlot(2, 10, 110, "b", size),
        CapSlot(3, 20, 120, "c", size),
        CapSlot(4, 30, 130, "d", size),
        CapSlot(5, 100, 200, "e", size),
    ]
    decided = {item.msg_id: item for item in allocate_cap(slots, cap)}
    assert decided[1].skip_reason is None and decided[1].tier_notional == size
    assert decided[2].skip_reason is None
    assert decided[3].skip_reason is None
    assert decided[1].tier_notional + decided[2].tier_notional + decided[3].tier_notional == cap
    assert decided[4].skip_reason == "cap"
    assert decided[4].tier_notional == 0
    # msg 1 exits at 100, so its notional is free for msg 5.
    assert decided[5].skip_reason is None
    assert decided[5].tier_notional == size


def test_holds_are_separate_books_and_flat_log_survives_a_cap_skip(tmp_path) -> None:
    cfg = load_settings()
    boundary = 1_800_000_000_000
    first_alert = boundary + 1_000
    entry = entry_open_ms(first_alert)
    exit_4h = exit_open_ms(entry, "4h")
    later_alert = exit_4h - 1_000
    assert entry_open_ms(later_alert) == exit_4h
    texts = "🟢 #BTC $1.00 • ⭐️ 10/10 • OI [15m] • 🔈3"
    page = "".join(
        widget(msg_id, datetime.fromtimestamp(stamp / 1000, UTC).isoformat(), texts)
        for msg_id, stamp in (
            (1, first_alert),
            (2, first_alert),
            (3, first_alert),
            (4, first_alert),
            (5, later_alert),
        )
    )
    store = Store(tmp_path / "book.sqlite")
    store.insert_alerts(parse_html(page, "fetched"), cfg.config_version)
    store.classify_all({"BTC"}, cfg.config_version)
    store.ensure_trades(cfg)
    rows = {
        (int(row["msg_id"]), str(row["hold"])): row
        for row in store.conn.execute("SELECT * FROM trades")
    }
    for msg_id in (1, 2, 3):
        assert rows[(msg_id, "4h")]["skip_reason"] is None
        assert rows[(msg_id, "4h")]["tier_notional"] == 2_000
        assert rows[(msg_id, "24h")]["skip_reason"] is None
    assert rows[(4, "4h")]["skip_reason"] == "cap"
    assert rows[(4, "4h")]["tier_notional"] == 0
    assert rows[(4, "4h")]["tier_pnl"] == 0
    assert rows[(4, "4h")]["flat_notional"] == 1_000
    assert rows[(5, "4h")]["skip_reason"] is None
    assert rows[(5, "4h")]["tier_notional"] == 2_000
    assert rows[(5, "24h")]["skip_reason"] == "cap"
    assert rows[(5, "24h")]["tier_notional"] == 0

    _seed_flat_prices(store, entry, exit_4h)
    later_entry = entry_open_ms(later_alert)
    later_exit = exit_open_ms(later_entry, "24h")
    _seed_span(store, later_entry, later_exit)
    settle_all(store, later_exit + 1_000, cfg.taker_fee_rate)
    skipped = store.conn.execute("SELECT * FROM trades WHERE msg_id=4 AND hold='4h'").fetchone()
    assert skipped is not None
    assert skipped["status"] == "settled"
    assert skipped["tier_pnl"] == 0
    assert skipped["flat_pnl"] == pytest.approx(1_000 * skipped["net_bps"] / 10_000)
    assert skipped["flat_pnl"] != 0
    store.close()


def _seed_flat_prices(store: Store, entry: int, exit_ms: int) -> None:
    _seed_span(store, entry, exit_ms)


def _seed_span(store: Store, start: int, end: int) -> None:
    cursor = start
    candles: list[tuple[int, float, float]] = []
    while cursor <= end:
        candles.append((cursor, 100.0 if cursor == start else 90.0, 110.0))
        cursor += Q_MS
    store.upsert_candles("BTC", candles)
    for hour in funding_hour_ids(start, end):
        store.upsert_funding("BTC", [(hour, 0.0001)])
    store.commit()


def test_parse_ms_round_trip_used_by_the_book() -> None:
    stamp = datetime.fromtimestamp(1_800_000_000, UTC).isoformat()
    assert parse_ms(stamp) == 1_800_000_000_000
