"""Open and settle hypothetical shorts. One row per (msg_id, hold)."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Sequence

from oishadow.config import Settings
from oishadow.feed import poll
from oishadow.hl import Candle, FundingPrint, PublicInfo, candle_fetch_end
from oishadow.http import DataError
from oishadow.store import Store
from oishadow.timing import (
    HOUR_MS,
    Q_MS,
    funding_credit_bps,
    funding_hour_ids,
    highs_in_hold,
    net_bps,
    net_funding_bps,
    paper_pnl_usd,
    round_trip_fee_bps,
    short_gross_bps,
    short_mae_bps,
)

log = logging.getLogger("oishadow.book")


class Market:
    """Structural type for tests and PublicInfo."""

    def candles(self, coin: str, start_ms: int, end_ms: int) -> list[Candle]:
        raise NotImplementedError

    def funding(self, coin: str, start_ms: int, end_ms: int) -> list[FundingPrint]:
        raise NotImplementedError

    def listed_perps(self) -> set[str]:
        raise NotImplementedError


def run_once(
    store: Store,
    cfg: Settings,
    *,
    now_ms: int,
    fetch_page: Callable[[int | None], str] | None = None,
    listed: set[str] | None = None,
    market: Market | PublicInfo | None = None,
    sleep: Callable[[float], None] | None = None,
) -> None:
    if fetch_page is not None:
        poll(store, cfg, fetch_page, sleep or _no_sleep)
    names = listed
    if names is None and market is not None:
        names = market.listed_perps()
    if names is not None:
        store.classify_all(names, cfg.config_version)
        store.ensure_trades(cfg)
    if market is not None:
        refresh_market(store, market, now_ms)
    settled = settle_all(store, now_ms, cfg.taker_fee_rate)
    log.info("settled_updates=%s", settled)


def refresh_market(store: Store, market: Market | PublicInfo, now_ms: int) -> None:
    groups = _by_coin(store.unfinished())
    for coin, rows in sorted(groups.items()):
        start, end, hours = _need(rows, now_ms)
        if start is None or end is None:
            continue
        try:
            _fill_coin(store, market, coin, start, end, hours)
        except DataError as exc:
            log.warning("market fetch failed coin=%s %s", coin, exc)
    store.commit()


def settle_all(store: Store, now_ms: int, taker_rate: float) -> int:
    groups = _by_coin(store.unfinished())
    fee = round_trip_fee_bps(taker_rate)
    changed = 0
    for coin, rows in groups.items():
        start = min(int(row["entry_ms"]) for row in rows)
        end = max(int(row["exit_ms"]) for row in rows)
        opens, highs = store.opens_and_highs(coin, start, end)
        rates = store.stored_hours(coin, funding_hour_ids(start, end))
        for row in rows:
            if _settle_row(store, row, now_ms, fee, opens, highs, rates):
                changed += 1
    store.commit()
    return changed


def _by_coin(rows: Sequence[sqlite3.Row]) -> dict[str, list[sqlite3.Row]]:
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        groups.setdefault(str(row["hl_coin"]), []).append(row)
    return groups


def _need(rows: Sequence[sqlite3.Row], now_ms: int) -> tuple[int | None, int | None, list[int]]:
    starts: list[int] = []
    ends: list[int] = []
    hours: list[int] = []
    for row in rows:
        entry = int(str(row["entry_ms"]))
        exit_ms = int(str(row["exit_ms"]))
        if now_ms < entry:
            continue
        candle_end = exit_ms if now_ms >= exit_ms else (now_ms // Q_MS) * Q_MS
        if candle_end < entry:
            continue
        starts.append(entry)
        ends.append(candle_end)
        if now_ms >= exit_ms:
            hours.extend(funding_hour_ids(entry, exit_ms))
    if not starts:
        return None, None, []
    return min(starts), max(ends), sorted(set(hours))


def _fill_coin(
    store: Store,
    market: Market | PublicInfo,
    coin: str,
    start: int,
    end: int,
    hours: list[int],
) -> None:
    bounds = store.candle_bounds(coin)
    if bounds is None or bounds[0] > start or bounds[1] < end:
        cursor = start if bounds is None or bounds[0] > start else bounds[1] + 1
        candles = market.candles(coin, cursor, candle_fetch_end(end))
        store.upsert_candles(coin, [(c.t_ms, c.open, c.high) for c in candles])
        log.info("candles coin=%s n=%s", coin, len(candles))
    have = store.stored_hours(coin, hours)
    missing = [hour for hour in hours if hour not in have]
    if missing:
        prints = market.funding(coin, missing[0] * HOUR_MS, candle_fetch_end(end))
        store.upsert_funding(coin, [(item.hour_id, item.rate) for item in prints])
        log.info("funding coin=%s n=%s", coin, len(prints))


def _settle_row(
    store: Store,
    row: sqlite3.Row,
    now_ms: int,
    fee: float,
    opens: dict[int, float],
    highs: dict[int, float],
    rates: dict[int, float],
) -> bool:
    msg_id = int(str(row["msg_id"]))
    hold = str(row["hold"])
    entry_ms = int(str(row["entry_ms"]))
    exit_ms = int(str(row["exit_ms"]))
    tier_notional = float(str(row["tier_notional"]))
    flat_notional = float(str(row["flat_notional"]))
    skipped = row["skip_reason"] == "cap"
    if now_ms < entry_ms:
        return False
    entry_px = opens.get(entry_ms)
    if entry_px is None or entry_px <= 0:
        return False
    if now_ms < exit_ms:
        window = min(exit_ms, (now_ms // Q_MS) * Q_MS + Q_MS)
        mae = short_mae_bps(entry_px, highs_in_hold(highs, entry_ms, window))
        store.update_trade(
            msg_id,
            hold,
            status="open",
            entry_px=entry_px,
            exit_px=None,
            gross_bps=None,
            funding_bps=None,
            fee_bps=None,
            net_funding_bps=None,
            net_bps=None,
            mae_bps=mae,
            funding_complete=0,
            tier_pnl=0.0 if skipped else None,
            flat_pnl=None,
        )
        return True
    exit_px = opens.get(exit_ms)
    if exit_px is None or exit_px <= 0:
        mae = short_mae_bps(entry_px, highs_in_hold(highs, entry_ms, exit_ms))
        store.update_trade(
            msg_id,
            hold,
            status="open",
            entry_px=entry_px,
            exit_px=None,
            gross_bps=None,
            funding_bps=None,
            fee_bps=None,
            net_funding_bps=None,
            net_bps=None,
            mae_bps=mae,
            funding_complete=0,
            tier_pnl=0.0 if skipped else None,
            flat_pnl=None,
        )
        return True
    return _close(
        store,
        msg_id,
        hold,
        tier_notional,
        flat_notional,
        skipped,
        entry_ms,
        exit_ms,
        entry_px,
        exit_px,
        fee,
        highs,
        rates,
    )


def _close(
    store: Store,
    msg_id: int,
    hold: str,
    tier_notional: float,
    flat_notional: float,
    skipped: bool,
    entry_ms: int,
    exit_ms: int,
    entry_px: float,
    exit_px: float,
    fee: float,
    highs: dict[int, float],
    rates: dict[int, float],
) -> bool:
    gross = short_gross_bps(entry_px, exit_px)
    mae = short_mae_bps(entry_px, highs_in_hold(highs, entry_ms, exit_ms))
    hours = funding_hour_ids(entry_ms, exit_ms)
    missing = [hour for hour in hours if hour not in rates]
    funding = None if missing else funding_credit_bps([rates[hour] for hour in hours])
    net_f = None if funding is None else net_funding_bps(gross, funding)
    net = None if funding is None else net_bps(gross, funding, fee)
    tier_pnl = 0.0 if skipped else None if net is None else paper_pnl_usd(tier_notional, net)
    flat_pnl = None if net is None else paper_pnl_usd(flat_notional, net)
    store.update_trade(
        msg_id,
        hold,
        status="settled",
        entry_px=entry_px,
        exit_px=exit_px,
        gross_bps=gross,
        funding_bps=funding,
        fee_bps=fee,
        net_funding_bps=net_f,
        net_bps=net,
        mae_bps=mae,
        funding_complete=0 if funding is None else 1,
        tier_pnl=tier_pnl,
        flat_pnl=flat_pnl,
    )
    return True


def _no_sleep(_seconds: float) -> None:
    return None
