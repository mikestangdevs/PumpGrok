"""Shared builders for paper-path tests. No network."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from hlpaper.config import Settings, load_settings
from hlpaper.decimals import d
from hlpaper.errors import DataError

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 5, 16, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)


def settings(**overrides: object) -> Settings:
    cfg = load_settings(ROOT / "config" / "default.yaml")
    if not overrides:
        return cfg
    return Settings(**{**cfg.__dict__, **overrides})


def candle_rows(n: int = 220, end: str = "100", step: str = "1.0008") -> list[dict[str, str]]:
    """Rising 1h candles whose last close is `end`."""
    last = d(end)
    growth = d(step)
    origin = NOW_MS - n * 3_600_000
    rows: list[dict[str, str]] = []
    for i in range(n):
        px = last * (growth ** (i - (n - 1)))
        rows.append(
            {
                "t": str(origin + i * 3_600_000),
                "o": format(px, "f"),
                "h": format(px * Decimal("1.002"), "f"),
                "l": format(px * Decimal("0.998"), "f"),
                "c": format(px, "f"),
                "v": "1000",
            }
        )
    return rows


def meta_payload(name: str = "BTC", max_leverage: int = 40, mark: str = "100") -> list[object]:
    table_id = 56 if max_leverage >= 50 else max_leverage if max_leverage < 50 else 56
    if max_leverage >= 50:
        table_id = 56
    asset: dict[str, object] = {
        "name": name,
        "szDecimals": 5,
        "maxLeverage": max_leverage,
        "marginTableId": table_id if max_leverage < 50 else 56,
    }
    tiers = [{"lowerBound": "0.0", "maxLeverage": max_leverage}]
    table_key = int(asset["marginTableId"])
    return [
        {"universe": [asset], "marginTables": [[table_key, {"marginTiers": tiers}]]},
        [
            {
                "funding": "0",
                "openInterest": "10",
                "markPx": mark,
                "oraclePx": mark,
            }
        ],
    ]


def book_payload(bid: str = "100", ask: str = "100.5", size: str = "1000000") -> dict[str, object]:
    return {
        "levels": [
            [{"px": bid, "sz": size, "n": 1}],
            [{"px": ask, "sz": size, "n": 1}],
        ]
    }


class FakeSource:
    def __init__(self) -> None:
        self.meta: list[object] = meta_payload()
        self.candles: list[dict[str, str]] = candle_rows()
        self.candles_4h: list[dict[str, str]] | None = None
        self.book: dict[str, object] = book_payload()
        self.funding: list[dict[str, object]] = []
        self.states: dict[str, dict[str, object]] = {}
        self.leaderboard: dict[str, object] = {"leaderboardRows": []}
        self.okx: dict[str, object] = {"data": []}
        self.fail_okx = False
        self.info_types: list[str] = []

    def info(self, payload: dict[str, object]) -> object:
        kind = str(payload["type"])
        self.info_types.append(kind)
        if kind == "metaAndAssetCtxs":
            return self.meta
        if kind == "candleSnapshot":
            req = payload.get("req")
            if (
                self.candles_4h is not None
                and isinstance(req, dict)
                and req.get("interval") == "4h"
            ):
                return self.candles_4h
            return self.candles
        if kind == "l2Book":
            return self.book
        if kind == "fundingHistory":
            return self.funding
        if kind == "clearinghouseState":
            user = str(payload["user"])
            return self.states.get(user, {"assetPositions": []})
        raise AssertionError(kind)

    def get_json(self, url: str) -> object:
        if "leaderboard" in url:
            return self.leaderboard
        if "liquidation-orders" in url:
            if self.fail_okx:
                raise DataError("down")
            return self.okx
        if "instruments" in url:
            inst = url.split("instId=", 1)[-1]
            specs = {
                "BTC-USDT-SWAP": ("0.01", "BTC"),
                "ETH-USDT-SWAP": ("0.1", "ETH"),
                "SOL-USDT-SWAP": ("1", "SOL"),
                "POPCAT-USDT-SWAP": ("10", "POPCAT"),
            }
            ct_val, ccy = specs.get(inst, ("1", "USDT"))
            return {"data": [{"instId": inst, "ctVal": ct_val, "ctMult": "1", "ctValCcy": ccy}]}
        raise AssertionError(url)
