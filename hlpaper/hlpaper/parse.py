"""Parsers for the public info responses this process reads."""

from __future__ import annotations

from decimal import Decimal

from .decimals import d
from .errors import DataError
from .margin import tiers_from_asset
from .models import Asset, Candle, Level


def parse_meta(payload: object) -> tuple[dict[str, object], list[object]]:
    if not isinstance(payload, list) or len(payload) != 2:
        raise DataError("metaAndAssetCtxs shape")
    meta, ctxs = payload
    if not isinstance(meta, dict) or not isinstance(ctxs, list):
        raise DataError("metaAndAssetCtxs shape")
    return meta, ctxs


def _tables(meta: dict[str, object]) -> dict[int, dict[str, object]]:
    raw = meta.get("marginTables")
    tables: dict[int, dict[str, object]] = {}
    if not isinstance(raw, list):
        return tables
    for item in raw:
        if isinstance(item, list) and len(item) == 2 and isinstance(item[1], dict):
            tables[int(str(item[0]))] = item[1]
    return tables


def _positive(raw: object, fallback: Decimal) -> Decimal:
    if raw in (None, ""):
        return fallback
    value = d(raw)
    return value if value > 0 else fallback


def parse_assets(
    meta: dict[str, object],
    ctxs: list[object],
    wanted: tuple[str, ...],
) -> tuple[list[Asset], list[str]]:
    universe = meta.get("universe")
    if not isinstance(universe, list):
        raise DataError("meta universe shape")
    index = {
        row["name"]: i for i, row in enumerate(universe) if isinstance(row, dict) and "name" in row
    }
    tables = _tables(meta)
    found: list[Asset] = []
    missing: list[str] = []
    for name in wanted:
        slot = index.get(name)
        if slot is None or slot >= len(ctxs) or not isinstance(universe[slot], dict):
            missing.append(name)
            continue
        ctx = ctxs[slot]
        if not isinstance(ctx, dict):
            missing.append(name)
            continue
        raw = universe[slot]
        mark = d(ctx["markPx"])
        found.append(
            Asset(
                name=name,
                sz_decimals=int(str(raw["szDecimals"])),
                tiers=tiers_from_asset(raw, tables),
                mark=mark,
                oracle=_positive(ctx.get("oraclePx"), mark),
                funding=d(ctx.get("funding") or 0),
                open_interest=d(ctx.get("openInterest") or 0),
            )
        )
    return found, missing


def parse_candles(payload: object) -> list[Candle]:
    if not isinstance(payload, list):
        raise DataError("candles shape")
    candles: list[Candle] = []
    for row in payload:
        if not isinstance(row, dict):
            raise DataError("candle shape")
        candles.append(
            Candle(
                t=int(str(row["t"])),
                open=d(row["o"]),
                high=d(row["h"]),
                low=d(row["l"]),
                close=d(row["c"]),
                volume=d(row["v"]),
            )
        )
    candles.sort(key=lambda candle: candle.t)
    return candles


def parse_book(payload: object) -> tuple[tuple[Level, ...], tuple[Level, ...]]:
    if not isinstance(payload, dict):
        raise DataError("l2Book shape")
    levels = payload.get("levels")
    if not isinstance(levels, list) or len(levels) != 2:
        raise DataError("l2Book levels")
    bids = _levels(levels[0])
    asks = _levels(levels[1])
    bids.sort(key=lambda level: level.px, reverse=True)
    asks.sort(key=lambda level: level.px)
    return tuple(bids), tuple(asks)


def _levels(raw: object) -> list[Level]:
    if not isinstance(raw, list):
        raise DataError("l2Book side")
    out: list[Level] = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        out.append(Level(d(row["px"]), d(row["sz"])))
    return out


def parse_funding_rows(payload: object) -> list[dict[str, object]]:
    if not isinstance(payload, list):
        raise DataError("fundingHistory shape")
    return [row for row in payload if isinstance(row, dict)]


def parse_clearinghouse(payload: object) -> list[dict[str, object]]:
    if not isinstance(payload, dict):
        raise DataError("clearinghouseState shape")
    raw = payload.get("assetPositions")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, object]] = []
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("position"), dict):
            out.append(item["position"])
    return out


def parse_leaderboard(payload: object) -> list[dict[str, object]]:
    if not isinstance(payload, dict):
        raise DataError("leaderboard shape")
    rows = payload.get("leaderboardRows")
    if not isinstance(rows, list):
        raise DataError("leaderboard shape")
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("ethAddress"), str)]
