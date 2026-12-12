"""EMA features, round-number grids, swings, and tap outcomes."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from hlpaper.config import load_settings
from hlpaper.indicators import ema
from hlpaper.ledger import Ledger
from hlpaper.levels.context import fee_over_atr, into_level, round_anchors
from hlpaper.levels.feed import LevelCache, due_fetches
from hlpaper.levels.hold import hold_class, parse_duration, timeframe_weight
from hlpaper.levels.math import ema_series, ema_snapshot, stack_order
from hlpaper.levels.orders import stop_beyond
from hlpaper.levels.outcomes import tag_outcome
from hlpaper.levels.scan import marked_levels
from hlpaper.levels.structure import round_levels, round_steps, swing_levels
from hlpaper.levels.tape import rotate, upsert_candles
from hlpaper.levels.types import KeyLevel
from hlpaper.models import Candle
from tests.support import ROOT


def _bar(index: int, price: Decimal, spread: Decimal = Decimal("0.2")) -> Candle:
    return Candle(index * 60_000, price, price + spread, price - spread, price, Decimal(1))


def test_ema_series_matches_the_regime_ema_and_reports_distance() -> None:
    closes = [Decimal(100) + Decimal(i) for i in range(30)]
    assert ema_series(closes, 9)[-1] == ema(closes, 9)
    candles = [_bar(i, closes[i]) for i in range(30)]
    snap = ema_snapshot(candles, "15m", Decimal(1), 3)
    assert snap is not None
    assert snap.ema9 == ema(closes, 9)
    assert snap.dist9_atr == (closes[-1] - snap.ema9) / Decimal(1)
    assert snap.dist9_pct == (closes[-1] - snap.ema9) / snap.ema9 * Decimal(100)
    flat = [_bar(i, Decimal(50)) for i in range(40)]
    flat_snap = ema_snapshot(flat, "1h", Decimal(1), 3)
    assert flat_snap is not None
    assert flat_snap.slope9 == 0
    assert stack_order(Decimal(3), Decimal(2), Decimal(1)) == "bull"
    assert stack_order(Decimal(1), Decimal(2), Decimal(3)) == "bear"


def test_round_grid_scales_with_magnitude() -> None:
    fine, coarse = round_steps(Decimal(1600))
    assert (fine, coarse) == (Decimal(50), Decimal(100))
    near = {level.price for level in round_levels(Decimal(1600), "1h", 2)}
    assert Decimal(1500) in near
    assert Decimal(1550) in near
    higher = {level.price for level in round_levels(Decimal(2500), "1h", 2)}
    assert Decimal(2550) in higher
    assert round_steps(Decimal(42000)) == (Decimal(500), Decimal(1000))
    assert round_steps(Decimal("0.0028")) == (Decimal("0.00005"), Decimal("0.0001"))


def test_swing_high_is_the_confirmed_peak() -> None:
    prices = [Decimal(i) for i in (1, 2, 3, 4, 8, 4, 3, 2, 1)]
    candles = [_bar(i, price, Decimal("0.1")) for i, price in enumerate(prices)]
    candles[4] = Candle(4 * 60_000, Decimal(8), Decimal(9), Decimal("7.5"), Decimal(8), Decimal(1))
    levels = swing_levels(candles, "5m", 2, 3)
    highs = [level.price for level in levels if level.kind == "swing_high"]
    assert Decimal(9) in highs


def _touch(ts: int, low: str, close: str) -> Candle:
    return Candle(ts, Decimal(close), Decimal(close), Decimal(low), Decimal(close), Decimal(1))


def test_tap_outcome_is_pump_or_dump() -> None:
    pump = [_bar(i, Decimal(101)) for i in range(8)]
    pump[1] = _touch(60_000, "100", "100.1")
    assert (
        tag_outcome(
            pump, 1, Decimal(100), "support", 4, Decimal(1), Decimal("0.5"), Decimal("0.25")
        )
        == "pump"
    )
    dump = [_bar(i, Decimal(100)) for i in range(8)]
    dump[1] = _touch(60_000, "100", "100.1")
    dump[2] = _touch(120_000, "98", "98")
    assert (
        tag_outcome(
            dump, 1, Decimal(100), "support", 4, Decimal(1), Decimal("0.5"), Decimal("0.25")
        )
        == "dump"
    )
    pending = tag_outcome(
        pump, 1, Decimal(100), "support", 20, Decimal(1), Decimal("0.5"), Decimal("0.25")
    )
    assert pending is None


def test_hold_weights_follow_the_estimate() -> None:
    assert parse_duration("4h") == 14400
    assert parse_duration("15m") == 900
    assert hold_class(14400, 3600) == "swing"
    assert hold_class(900, 3600) == "scalp"
    assert timeframe_weight("1m", "scalp", {"1m": Decimal("0.5")}, {}) == Decimal("0.5")
    assert timeframe_weight("1m", "swing", {"1m": Decimal("0.5")}, {"1h": Decimal("0.4")}) == 0


def test_stop_stays_put_until_orders_are_enabled() -> None:
    levels = (
        KeyLevel("swing_low", Decimal(96), "1h"),
        KeyLevel("round_coarse", Decimal(110), "1h"),
    )
    off = stop_beyond(
        enabled=False,
        side=1,
        entry=Decimal(100),
        atr_stop=Decimal(97),
        levels=levels,
        buffer=Decimal("0.2"),
    )
    assert off == Decimal(97)
    on = stop_beyond(
        enabled=True,
        side=1,
        entry=Decimal(100),
        atr_stop=Decimal(97),
        levels=levels,
        buffer=Decimal("0.2"),
    )
    assert on == Decimal("95.8")


def test_round_control_and_fee_ratio() -> None:
    fifty, hundred, control = round_anchors(Decimal(1600))
    assert fifty == Decimal(1600)
    assert hundred == Decimal(1600)
    assert control == Decimal(1625)
    assert fee_over_atr(Decimal(100), Decimal(1), Decimal("0.00045")) == Decimal("0.09")
    assert (
        into_level(
            enabled=False,
            side=1,
            entry=Decimal(100),
            atr_value=Decimal(1),
            levels=(Decimal("100.2"),),
            max_atr=Decimal("0.25"),
        )
        is False
    )
    assert (
        into_level(
            enabled=True,
            side=1,
            entry=Decimal(100),
            atr_value=Decimal(1),
            levels=(Decimal("100.2"),),
            max_atr=Decimal("0.25"),
        )
        is True
    )


def test_tape_keeps_recent_1m_and_drops_old_rows(tmp_path: Path) -> None:
    cfg = load_settings(ROOT / "config" / "default.yaml")
    ledger = Ledger(tmp_path / "tape.sqlite", cfg.config_version, cfg.config_hash)
    upsert_candles(
        ledger,
        "ETH",
        "1m",
        [(1_000, "1", "1", "1", "1", "1"), (2_000_000_000_000, "2", "2", "2", "2", "2")],
        cfg.config_version,
        cfg.config_hash,
    )
    rotate(ledger, 2_000_000_000_000)
    left = ledger.query("SELECT t FROM tape_candles ORDER BY t")
    assert [row["t"] for row in left] == [2_000_000_000_000]


def test_fetch_budget_skips_a_fresh_higher_timeframe() -> None:
    cache = LevelCache()
    cache.fetched_ms[("BTC", "1w")] = 1_000_000
    chosen = due_fetches(cache, ("BTC",), 1_001_000, 3)
    assert ("BTC", "1w") not in chosen
    assert len(chosen) == 3
    assert all(item[0] == "BTC" for item in chosen)


def test_cluster_is_marked_without_a_tap() -> None:
    level = KeyLevel("liq_cluster", Decimal(1500), "whale")
    candle = _bar(1, Decimal(1600))
    marks = marked_levels((level,), candle)
    assert marks[0].kind == "marked"
    assert marks[0].level_type == "liq_cluster"
    assert marks[0].level_px == Decimal(1500)


def test_default_config_keeps_level_orders_off() -> None:
    cfg = load_settings(ROOT / "config" / "default.yaml")
    assert cfg.config_version == "2026-12-11.1"
    assert cfg.levels.place_stop_beyond is False
    assert cfg.levels.block_into_level is False
    assert cfg.levels.hold_class_name == "swing"
    assert cfg.levels.estimated_hold == "4h"


def test_enabling_orders_on_the_baseline_version_is_refused(tmp_path: Path) -> None:
    text = (ROOT / "config" / "default.yaml").read_text(encoding="utf-8")
    path = tmp_path / "on.yaml"
    edited = text.replace('config_version: "2026-12-11.1"', 'config_version: "2026-12-05.1"')
    edited = edited.replace("place_stop_beyond: false", "place_stop_beyond: true")
    path.write_text(edited, encoding="utf-8")
    calendar = (ROOT / "config" / "macro_calendar.yaml").read_text(encoding="utf-8")
    (tmp_path / "macro_calendar.yaml").write_text(calendar, encoding="utf-8")
    with pytest.raises(ValueError, match="bump config_version"):
        load_settings(path)
