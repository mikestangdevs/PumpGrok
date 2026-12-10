"""Filters, funding sign, and isolated paper PnL."""

from __future__ import annotations

from decimal import Decimal

from hlpaper.filters import assess, crowded_side
from hlpaper.funding import funding_payment
from hlpaper.indicators import closed_candles, trend_bias
from hlpaper.models import Candle, Plan
from hlpaper.parse import parse_candles
from hlpaper.portfolio import fresh_book, open_position, settle_close, update_halt
from tests.support import NOW_MS, candle_rows, settings


def _candles() -> list[Candle]:
    return parse_candles(candle_rows())


def test_funding_sign() -> None:
    assert funding_payment(1, Decimal(2), Decimal(50), Decimal("0.01")) == Decimal(1)
    assert funding_payment(-1, Decimal(2), Decimal(50), Decimal("0.01")) == Decimal(-1)


def test_extreme_funding_blocks_the_crowded_side_until_oi_falls() -> None:
    assert (
        crowded_side(Decimal("0.0002"), Decimal(10), None, Decimal("0.0001"), Decimal("0.03"))
        == "long"
    )
    assert (
        crowded_side(
            Decimal("-0.0002"), Decimal(10), Decimal(9), Decimal("0.0001"), Decimal("0.03")
        )
        == "short"
    )
    falling = crowded_side(
        Decimal("0.0002"),
        Decimal(10),
        Decimal(11),
        Decimal("0.0001"),
        Decimal("0.03"),
    )
    assert falling == ""


def test_closed_bar_trend_ignores_a_one_minute_flip() -> None:
    candles = parse_candles(candle_rows(end="100", step="1"))
    assert trend_bias([candle.close for candle in candles], 20, 50) == "flat"
    last = candles[-1]
    spike = Candle(
        t=last.t + 3_600_000,
        open=Decimal(1),
        high=Decimal(1),
        low=Decimal(1),
        close=Decimal(1),
        volume=Decimal(1),
    )
    series = candles + [spike]
    now_ms = spike.t + 60_000
    closed = closed_candles(series, now_ms, 3_600_000)
    assert trend_bias([candle.close for candle in closed], 20, 50) == "flat"
    assert trend_bias([candle.close for candle in series], 20, 50) == "short"
    cfg = settings(quiet_volume_ratio=Decimal(0), range_block_fraction=Decimal(0))
    view = assess(series, Decimal(0), Decimal(1), Decimal(1), False, cfg, now_ms=now_ms)
    assert view.trend == "flat"
    assert view.entry == "flat"


def test_quiet_and_range_show_up_in_reasons() -> None:
    cfg = settings(quiet_volume_ratio=Decimal("10"), range_block_fraction=Decimal("0.10"))
    view = assess(_candles(), Decimal(0), Decimal(1), Decimal(1), False, cfg)
    assert "quiet" in view.reasons
    assert view.entry == "flat"


def test_round_trip_pnl_nets_fees() -> None:
    book = fresh_book(10, Decimal(10000))
    plan = Plan(
        qty=Decimal(1),
        vwap=Decimal(100),
        stop=Decimal(90),
        liq=Decimal(80),
        margin=Decimal(10),
        fee=Decimal("0.045"),
        notional=Decimal(100),
    )
    open_position(book, plan, "BTC", 1, "t", NOW_MS, 1, "v", "h")
    exit_fee = Decimal("110") * Decimal("0.00045")
    realized, clamped = settle_close(book, "BTC", Decimal(110), exit_fee)
    assert clamped is False
    assert realized == Decimal(10) - Decimal("0.045") - exit_fee


def test_funding_reduces_isolated_pnl() -> None:
    book = fresh_book(10, Decimal(10000))
    plan = Plan(
        qty=Decimal(1),
        vwap=Decimal(100),
        stop=Decimal(90),
        liq=Decimal(80),
        margin=Decimal(10),
        fee=Decimal("0.045"),
        notional=Decimal(100),
    )
    pos = open_position(book, plan, "BTC", 1, "t", NOW_MS, 1, "v", "h")
    pos.isolated_margin -= Decimal(1)
    pos.funding += Decimal(1)
    exit_fee = Decimal("0.045")
    realized, _clamped = settle_close(book, "BTC", Decimal(100), exit_fee)
    assert realized == Decimal(-1) - Decimal("0.045") - exit_fee


def test_daily_loss_halts_and_a_new_utc_day_clears_it() -> None:
    book = fresh_book(3, Decimal(10000))
    book.day_key = "2026-12-05"
    book.day_start_equity = Decimal(10000)
    update_halt(book, Decimal(9400), "2026-12-05", Decimal("0.05"), False)
    assert book.halt_reason == "daily_loss"
    update_halt(book, Decimal(9400), "2026-12-06", Decimal("0.05"), False)
    assert book.halt_reason == ""
    assert book.day_start_equity == Decimal(9400)


def test_kill_halt_outranks_the_day() -> None:
    book = fresh_book(3, Decimal(10000))
    update_halt(book, Decimal(10000), "2026-12-05", Decimal("0.05"), True)
    assert book.halt_reason == "kill"
    update_halt(book, Decimal(10000), "2026-12-05", Decimal("0.05"), False)
    assert book.halt_reason == ""
