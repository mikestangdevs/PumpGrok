from __future__ import annotations

from datetime import UTC, datetime

import pytest

from oishadow.book import settle_all
from oishadow.config import load_settings
from oishadow.hl import PublicInfo
from oishadow.http import Refused, allowed_url
from oishadow.parse import parse_html
from oishadow.store import Store
from oishadow.tests.support import widget
from oishadow.timing import (
    HOUR_MS,
    Q_MS,
    entry_open_ms,
    exit_open_ms,
    funding_credit_bps,
    funding_hour_ids,
    highs_in_hold,
    net_bps,
    parse_ms,
    short_gross_bps,
    short_mae_bps,
)


def test_entry_is_the_next_15m_open_even_on_a_boundary() -> None:
    assert entry_open_ms(0) == Q_MS
    assert entry_open_ms(Q_MS) == 2 * Q_MS
    assert entry_open_ms(Q_MS + 1) == 2 * Q_MS
    assert entry_open_ms(Q_MS - 1) == Q_MS
    assert exit_open_ms(Q_MS, "4h") == Q_MS + 16 * Q_MS
    assert exit_open_ms(Q_MS, "24h") == Q_MS + 96 * Q_MS


def test_hold_covers_four_and_twenty_four_funding_hours() -> None:
    entry = 1_800_000_000_000
    assert entry % Q_MS == 0
    assert len(funding_hour_ids(entry, exit_open_ms(entry, "4h"))) == 4
    assert len(funding_hour_ids(entry, exit_open_ms(entry, "24h"))) == 24
    assert len(funding_hour_ids(entry + 60_000, entry + 60_000 + 4 * HOUR_MS)) == 4


def test_positive_funding_credits_the_short_and_negative_funding_does_not() -> None:
    positive = funding_credit_bps([0.0001, 0.0001, 0.0001, 0.0001])
    negative = funding_credit_bps([-0.0001, -0.0001])
    assert positive == pytest.approx(4.0)
    assert positive > 0
    assert negative < 0
    assert net_bps(0.0, positive, 0.0) > 0
    assert net_bps(100.0, negative, 9.0) < net_bps(100.0, 0.0, 9.0)
    assert net_bps(10.0, 2.0, 9.0) == pytest.approx(3.0)


def test_mae_uses_highs_before_the_exit_candle() -> None:
    entry = 1_000
    exit_ms = 1_000 + 16 * Q_MS
    highs = {entry: 110.0, entry + Q_MS: 180.0, exit_ms: 9_000.0}
    used = highs_in_hold(highs, entry, exit_ms)
    assert exit_ms not in {ts for ts in highs if entry <= ts < exit_ms}
    assert short_mae_bps(100.0, used) == pytest.approx(8_000.0)
    assert short_gross_bps(100.0, 90.0) == pytest.approx(1_000.0)


def test_settle_does_not_use_the_in_progress_candle(tmp_path) -> None:
    boundary = 1_800_000_000_000
    alert = datetime.fromtimestamp(boundary / 1000, UTC).isoformat()
    assert parse_ms(alert) == boundary
    entry = entry_open_ms(boundary)
    assert entry == boundary + Q_MS
    exit_ms = exit_open_ms(entry, "4h")
    text = "🟢 #LISTA $1.00 • ⭐️ 10/10 • OI [15m] • 🔈1"
    page = widget(42, alert, text)
    cfg = load_settings()
    store = Store(tmp_path / "book.sqlite")
    store.insert_alerts(parse_html(page, "fetched"), cfg.config_version)
    store.classify_all({"LISTA"}, cfg.config_version)
    store.ensure_trades(("4h",), 100.0, cfg.config_version)
    store.upsert_candles(
        "LISTA",
        [
            (boundary, 7.0, 7.0),
            (entry, 11.0, 12.0),
            (entry + Q_MS, 11.0, 40.0),
            (exit_ms, 9.0, 9_000.0),
        ],
    )
    for hour in funding_hour_ids(entry, exit_ms):
        store.upsert_funding("LISTA", [(hour, 0.0001)])
    store.commit()
    settle_all(store, exit_ms + 1_000, cfg.taker_fee_rate)
    row = store.conn.execute("SELECT * FROM trades").fetchone()
    assert row is not None
    assert row["status"] == "settled"
    assert row["entry_ms"] == entry
    assert row["exit_ms"] == exit_ms
    assert row["entry_px"] == pytest.approx(11.0)
    assert row["exit_px"] == pytest.approx(9.0)
    assert row["gross_bps"] > 0
    assert row["funding_bps"] == pytest.approx(4.0)
    assert row["funding_bps"] > 0
    assert row["mae_bps"] == pytest.approx((40.0 - 11.0) / 11.0 * 10_000.0)
    assert row["side"] == "short"
    store.close()


def test_info_client_refuses_orders_and_other_hosts() -> None:
    client = PublicInfo(timeout=1, gap_seconds=0)
    with pytest.raises(Refused):
        client._post({"type": "order"})
    with pytest.raises(Refused):
        allowed_url("https://api.hyperliquid.xyz/exchange")
