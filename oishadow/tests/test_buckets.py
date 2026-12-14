from __future__ import annotations

import pytest

from oishadow.buckets import classify, map_hl_name
from oishadow.config import load_settings

LISTED = {"kPEPE", "kBONK", "BTC", "LISTA", "INIT"}


def test_map_k_prefix_and_plain_names() -> None:
    assert map_hl_name("BTC", LISTED) == "BTC"
    assert map_hl_name("1000PEPE", LISTED) == "kPEPE"
    assert map_hl_name("PEPE", LISTED) == "kPEPE"
    assert map_hl_name("1000BONK", LISTED) == "kBONK"
    assert map_hl_name("LISTA", LISTED) == "LISTA"
    assert map_hl_name("DOGE", LISTED) is None


@pytest.mark.parametrize(
    ("direction", "count", "stars", "symbol", "bucket", "reason"),
    [
        ("green", 3, 4, "LISTA", "fade_green", "green and alert_count>=3"),
        ("green", 1, 10, "1000PEPE", "fade_green", "green and stars==10"),
        (
            "green",
            5,
            10,
            "BTC",
            "fade_green",
            "green and alert_count>=3 and stars==10",
        ),
        ("green", 2, 9, "BTC", None, "green below streak 3 and below 10 stars"),
        ("red", 3, 1, "INIT", "cont_red", "red and alert_count>=3"),
        ("red", 2, 10, "INIT", None, "red below streak 3"),
        ("grey", 5, 10, "BTC", None, "direction not green or red"),
        ("green", 9, 10, "DOGE", None, "not a hyperliquid perp"),
    ],
)
def test_bucket_rules(
    direction: str,
    count: int,
    stars: int,
    symbol: str,
    bucket: str | None,
    reason: str,
) -> None:
    hl_coin, got, why = classify("alert", direction, count, stars, symbol, LISTED)
    assert got == bucket
    assert why == reason
    if symbol == "DOGE":
        assert hl_coin is None
    elif bucket is not None or reason != "not a hyperliquid perp":
        assert hl_coin is not None


def test_non_alert_and_missing_symbol() -> None:
    assert classify("other", "green", 5, 10, "BTC", LISTED)[2] == "not an alert"
    assert classify("alert", "green", 5, 10, None, LISTED)[2] == "missing symbol"


def test_shipped_config_version_and_db_path() -> None:
    cfg = load_settings()
    assert cfg.config_version == "2026-12-14.2"
    assert cfg.db_path.as_posix().endswith("oishadow/var/oishadow.sqlite")
    assert cfg.poll_seconds == 300
    assert cfg.book_equity_usd == 10_000
    assert cfg.open_notional_cap_usd == 6_000
    assert cfg.flat_notional_usd == 1_000
    assert cfg.tier_fade_green_both_usd == 2_000
    assert cfg.tier_fade_green_single_usd == 1_000
    assert cfg.tier_cont_red_usd == 500
    assert cfg.holds == ("4h", "24h")
    assert cfg.taker_fee_rate == 0.00045
