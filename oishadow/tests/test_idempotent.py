from __future__ import annotations

import pytest

from oishadow.book import run_once
from oishadow.cli import main
from oishadow.config import load_settings
from oishadow.hl import Candle, FundingPrint
from oishadow.report import render_report
from oishadow.store import Store
from oishadow.tests.support import GREEN, RED, widget
from oishadow.timing import HOUR_MS, Q_MS, entry_open_ms, exit_open_ms, parse_ms

T1 = "2026-11-25T22:42:30+00:00"
T2 = "2026-11-25T23:10:00+00:00"
PAGE = widget(100, T1, GREEN) + widget(101, T2, GREEN.replace("🔈3", "🔈1")) + widget(200, T1, RED)


class _Market:
    def __init__(self) -> None:
        self.candle_calls = 0

    def listed_perps(self) -> set[str]:
        return {"kPEPE", "LISTA"}

    def candles(self, coin: str, start_ms: int, end_ms: int) -> list[Candle]:
        self.candle_calls += 1
        cursor = (start_ms // Q_MS) * Q_MS
        rows: list[Candle] = []
        while cursor <= end_ms:
            rows.append(Candle(cursor, 100.0, 130.0))
            cursor += Q_MS
        return rows

    def funding(self, coin: str, start_ms: int, end_ms: int) -> list[FundingPrint]:
        hour = start_ms // HOUR_MS
        last = end_ms // HOUR_MS
        return [FundingPrint(step, 0.0001, step * HOUR_MS + 3) for step in range(hour, last + 1)]


def test_rerun_is_idempotent_and_tags_first_per_coin_day(tmp_path) -> None:
    cfg = load_settings()
    store = Store(tmp_path / "book.sqlite")
    market = _Market()
    seen: list[int | None] = []

    def fetch(before: int | None) -> str:
        seen.append(before)
        return PAGE if before is None else ""

    latest = exit_open_ms(entry_open_ms(parse_ms(T2)), "24h")
    kwargs = {
        "now_ms": latest + 60_000,
        "fetch_page": fetch,
        "listed": {"kPEPE", "LISTA"},
        "market": market,
        "sleep": lambda _seconds: None,
    }
    run_once(store, cfg, **kwargs)
    first = store.trade_snapshot()
    calls = market.candle_calls
    run_once(store, cfg, **kwargs)
    second = store.trade_snapshot()
    assert second == first
    assert len(first) == 6
    keys = [(row[0], row[1]) for row in first]
    assert len(keys) == len(set(keys))
    by_id = {}
    for row in store.conn.execute("SELECT * FROM trades ORDER BY msg_id, hold"):
        by_id.setdefault(int(row["msg_id"]), []).append(row)
        assert row["status"] == "settled"
        assert row["side"] == "short"
        assert row["funding_bps"] > 0
        assert row["net_funding_bps"] == pytest.approx(row["gross_bps"] + row["funding_bps"])
        assert row["net_bps"] == pytest.approx(row["net_funding_bps"] - row["fee_bps"])
        assert row["flat_notional"] == cfg.flat_notional_usd
        assert row["flat_pnl"] == pytest.approx(row["flat_notional"] * row["net_bps"] / 10_000.0)
        assert row["skip_reason"] is None
        assert row["tier_pnl"] == pytest.approx(row["tier_notional"] * row["net_bps"] / 10_000.0)
        assert row["entry_px"] == pytest.approx(100.0)
    assert all(row["first_per_coin_day"] == 1 for row in by_id[100])
    assert all(row["first_per_coin_day"] == 0 for row in by_id[101])
    assert all(row["first_per_coin_day"] == 1 for row in by_id[200])
    assert {row["bucket"] for row in by_id[100]} == {"fade_green"}
    assert {row["tier_notional"] for row in by_id[100]} == {cfg.tier_fade_green_both_usd}
    assert {row["tier_notional"] for row in by_id[101]} == {cfg.tier_fade_green_single_usd}
    assert {row["hl_coin"] for row in by_id[100]} == {"kPEPE"}
    assert {row["bucket"] for row in by_id[200]} == {"cont_red"}
    assert {row["tier_notional"] for row in by_id[200]} == {cfg.tier_cont_red_usd}
    text = render_report(store, cfg)
    assert "fade_green" in text
    assert "cont_red" in text
    assert "net_fund_med" in text
    assert market.candle_calls == calls
    store.close()


def test_live_mode_is_refused_before_any_book() -> None:
    assert main(["run", "--mode", "live"]) == 3


def test_status_on_empty_db(tmp_path, capsys) -> None:
    code = main(["--db", str(tmp_path / "empty.sqlite"), "status"])
    assert code == 0
    out = capsys.readouterr().out
    assert "config_version: 2026-12-14.2" in out
    assert "alerts: 0" in out
    assert "tier_pnl_usd: 0.00" in out
    assert "book_equity_4h: 10000.00" in out
    assert "book_equity_24h: 10000.00" in out
