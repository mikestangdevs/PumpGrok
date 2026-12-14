from __future__ import annotations

from oishadow.parse import parse_html
from oishadow.tests.support import GREEN, RED, widget


def test_parse_green_alert_fields() -> None:
    page = widget(250001, "2026-11-25T22:42:30+00:00", GREEN, views="1.2K")
    rows = parse_html(page, "2026-12-14T00:00:00+00:00")
    assert len(rows) == 1
    row = rows[0]
    assert row["msg_id"] == 250001
    assert row["ts_utc"] == "2026-11-25T22:42:30+00:00"
    assert row["kind"] == "alert"
    assert row["direction"] == "green"
    assert row["symbol"] == "1000PEPE"
    assert row["price_usd"] == 0.00001234
    assert row["stars"] == 10
    assert row["timeframe"] == "15m"
    assert row["alert_count"] == 3
    assert row["fires"] == 3
    assert row["oi_15m"] == 16.86
    assert row["px_15m"] == 0.24
    assert row["rsi_15m"] == 58.79
    assert row["rsi_24h"] == 36.92
    assert row["ls_5m"] == 0.82
    assert row["vol_24h_pct"] == 24.15
    assert row["funding_pct"] == 0.3106
    assert row["ticker"] == "1000PEPEUSDT.P"
    assert row["views"] == "1.2K"


def test_parse_red_and_ignores_blocks_without_a_post_id() -> None:
    page = (
        '<div class="tgme_widget_message_wrap"><div>no post id</div></div>'
        + widget(250002, "2026-11-25T23:02:16+00:00", RED)
        + widget(250003, "2026-11-25T23:05:00+00:00", "hello from the channel")
    )
    rows = parse_html(page, "fetched")
    assert [row["msg_id"] for row in rows] == [250002, 250003]
    assert rows[0]["direction"] == "red"
    assert rows[0]["symbol"] == "LISTA"
    assert rows[0]["stars"] == 9
    assert rows[0]["alert_count"] == 4
    assert rows[0]["funding_pct"] == -0.0072
    assert rows[1]["kind"] == "other"
    assert rows[1]["direction"] is None


def test_parse_real_header_line() -> None:
    text = "🔥🔥🔥 🟢 #SHAZ $16.95 • ⭐️ 10/10 • OI [15m] • 🔈3"
    rows = parse_html(widget(1, "2026-11-26T00:00:46+00:00", text), "fetched")
    assert rows[0]["symbol"] == "SHAZ"
    assert rows[0]["stars"] == 10
    assert rows[0]["alert_count"] == 3
    assert rows[0]["price_usd"] == 16.95
