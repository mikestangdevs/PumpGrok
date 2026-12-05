"""Fetch due candles, record features, and backfill resolved lab outcomes once."""

from __future__ import annotations

import logging
from decimal import Decimal

from ..config import LevelSettings
from ..decimals import s
from ..errors import DataError
from ..indicators import atr
from ..ledger import Ledger
from ..models import Candle, Level
from ..parse import parse_candles
from .context import (
    HIGHER,
    atr_distance,
    ema200_side,
    emas_for,
    fee_over_atr,
    higher_ema_confluence,
    prior_touch_count,
    round_anchors,
)
from .feed import (
    INTERVAL_MS,
    REFRESH_MS,
    TIMEFRAMES,
    LevelCache,
    due_fetches,
    merge_candles,
    note_series,
)
from .scan import current_levels, latest_touches, marked_levels, resolved_outcomes
from .structure import depth_walls
from .tape import (
    backfill_one,
    maybe_rotate,
    store_book,
    store_liquidation,
    store_market,
    upsert_candles,
)
from .types import KeyLevel

log = logging.getLogger("hlpaper")


def record_levels(
    source: object,
    ledger: Ledger,
    cache: LevelCache,
    *,
    coins: tuple[str, ...],
    hour_candles: dict[str, list[Candle]],
    books: dict[str, tuple[tuple[Level, ...], tuple[Level, ...]]],
    clusters: dict[str, Decimal | None],
    now_ms: int,
    ts: str,
    levels_cfg: LevelSettings,
    version: str,
    config_hash: str,
    atr_period: int,
    taker_rate: Decimal,
    markets: dict[str, tuple[Decimal, Decimal]],
    liquidations: dict[str, tuple[Decimal, int]],
) -> None:
    """Write feature and lab rows. Failures stay inside this function."""
    try:
        _record(
            source,
            ledger,
            cache,
            coins,
            hour_candles,
            books,
            clusters,
            now_ms,
            ts,
            levels_cfg,
            version,
            config_hash,
            atr_period,
            taker_rate,
            markets,
            liquidations,
        )
    except Exception:
        log.exception("levels update failed")


def _record(
    source: object,
    ledger: Ledger,
    cache: LevelCache,
    coins: tuple[str, ...],
    hour_candles: dict[str, list[Candle]],
    books: dict[str, tuple[tuple[Level, ...], tuple[Level, ...]]],
    clusters: dict[str, Decimal | None],
    now_ms: int,
    ts: str,
    levels_cfg: LevelSettings,
    version: str,
    config_hash: str,
    atr_period: int,
    taker_rate: Decimal,
    markets: dict[str, tuple[Decimal, Decimal]],
    liquidations: dict[str, tuple[Decimal, int]],
) -> None:
    _adopt_hour(cache, hour_candles, now_ms)
    budget = int(levels_cfg.candle_budget)
    pairs = due_fetches(cache, coins, now_ms, budget)
    for coin, timeframe in pairs:
        _pull(source, cache, coin, timeframe, now_ms, int(levels_cfg.history_bars))
    klass = str(levels_cfg.hold_class_name)
    for coin in coins:
        cache.latest_levels[coin] = ()
        _coin(
            ledger,
            cache,
            coin,
            books.get(coin),
            clusters.get(coin),
            now_ms,
            ts,
            levels_cfg,
            version,
            config_hash,
            atr_period,
            klass,
            taker_rate,
        )
    if pairs:
        log.info("levels_fetch n=%s", len(pairs))
    _persist_tape(
        source, ledger, cache, coins, books, markets, liquidations, now_ms, version, config_hash
    )


def _persist_tape(
    source: object,
    ledger: Ledger,
    cache: LevelCache,
    coins: tuple[str, ...],
    books: dict[str, tuple[tuple[Level, ...], tuple[Level, ...]]],
    markets: dict[str, tuple[Decimal, Decimal]],
    liquidations: dict[str, tuple[Decimal, int]],
    now_ms: int,
    version: str,
    config_hash: str,
) -> None:
    maybe_rotate(ledger, now_ms)
    backfill_one(source, ledger, coins, now_ms, version, config_hash)
    for coin in coins:
        for interval in ("1m", "5m"):
            series = cache.candles.get((coin, interval))
            if not series:
                continue
            upsert_candles(
                ledger,
                coin,
                interval,
                [
                    (bar.t, s(bar.open), s(bar.high), s(bar.low), s(bar.close), s(bar.volume))
                    for bar in series
                ],
                version,
                config_hash,
            )
        book = books.get(coin)
        if book is not None:
            store_book(ledger, coin, now_ms, book[0], book[1], version, config_hash)
        market = markets.get(coin)
        if market is not None:
            store_market(ledger, coin, now_ms, market[0], market[1], version, config_hash)
    for family, (notional, prints) in liquidations.items():
        store_liquidation(ledger, now_ms, family, notional, prints, version, config_hash)


def _adopt_hour(cache: LevelCache, hour_candles: dict[str, list[Candle]], now_ms: int) -> None:
    for coin, candles in hour_candles.items():
        if candles:
            note_series(cache, coin, "1h", candles, now_ms)


def _pull(
    source: object,
    cache: LevelCache,
    coin: str,
    timeframe: str,
    now_ms: int,
    history: int,
) -> None:
    existing = cache.candles.get((coin, timeframe), [])
    if existing:
        start = existing[-1].t - 2 * INTERVAL_MS[timeframe]
    else:
        start = now_ms - history * INTERVAL_MS[timeframe]
    try:
        payload = source.info(  # type: ignore[attr-defined]
            {
                "type": "candleSnapshot",
                "req": {
                    "coin": coin,
                    "interval": timeframe,
                    "startTime": start,
                    "endTime": now_ms,
                },
            }
        )
        fresh = parse_candles(payload)
    except DataError:
        log.warning("levels candles failed coin=%s tf=%s", coin, timeframe)
        # Retry soon, but do not spend every cycle's budget on one bad interval.
        retry_at = now_ms - REFRESH_MS[timeframe] + 120_000
        cache.fetched_ms[(coin, timeframe)] = retry_at
        return
    note_series(cache, coin, timeframe, merge_candles(existing, fresh, max(history, 300)), now_ms)


def _coin(
    ledger: Ledger,
    cache: LevelCache,
    coin: str,
    book: tuple[tuple[Level, ...], tuple[Level, ...]] | None,
    cluster: Decimal | None,
    now_ms: int,
    ts: str,
    levels_cfg: LevelSettings,
    version: str,
    config_hash: str,
    atr_period: int,
    klass: str,
    taker_rate: Decimal,
) -> None:
    from .hold import timeframe_weight

    wing = int(levels_cfg.swing_wing)
    neighbors = int(levels_cfg.round_neighbors)
    quantile = levels_cfg.volume_quantile
    tap_atr = levels_cfg.tap_atr
    for timeframe in TIMEFRAMES:
        candles = cache.candles.get((coin, timeframe))
        if not candles:
            continue
        atr_value = atr(candles, atr_period)
        levels = current_levels(
            candles,
            timeframe,
            atr_value,
            wing,
            neighbors,
            quantile,
        )
        weight = timeframe_weight(
            timeframe,
            klass,
            levels_cfg.scalp_weights,
            levels_cfg.swing_weights,
        )
        snapshot = _snapshot(candles, timeframe, atr_value, int(levels_cfg.slope_bars))
        if snapshot is not None:
            _insert_feature(
                ledger,
                snapshot,
                candles,
                cache,
                coin,
                weight,
                klass,
                ts,
                now_ms,
                version,
                config_hash,
                levels_cfg,
                taker_rate,
            )
        touches = latest_touches(candles, timeframe, levels, atr_value, tap_atr)
        _insert_touches(ledger, touches, coin, ts, now_ms, version, config_hash, levels_cfg)
        _backfill(
            ledger,
            cache,
            candles,
            coin,
            timeframe,
            now_ms,
            ts,
            levels_cfg,
            version,
            config_hash,
            atr_period,
        )
        if weight > 0:
            cache.latest_levels[coin] = tuple(cache.latest_levels.get(coin, ())) + levels
            log.info(
                "levels coin=%s tf=%s hold=%s weight=%s stack=%s events=%s",
                coin,
                timeframe,
                klass,
                s(weight),
                snapshot.stack if snapshot is not None else "unready",
                len(touches),
            )
    _context_levels(
        ledger, cache, coin, book, cluster, now_ms, ts, version, config_hash, levels_cfg
    )


def _snapshot(candles: list[Candle], timeframe: str, atr_value: Decimal | None, slope_bars: int):
    from .math import ema_snapshot

    return ema_snapshot(candles, timeframe, atr_value, slope_bars)


def _insert_feature(
    ledger: Ledger,
    snapshot: object,
    candles: list[Candle],
    cache: LevelCache,
    coin: str,
    weight: Decimal,
    klass: str,
    ts: str,
    now_ms: int,
    version: str,
    config_hash: str,
    levels_cfg: LevelSettings,
    taker_rate: Decimal,
) -> None:
    ledger.insert_level_feature(
        (
            ts,
            now_ms,
            version,
            config_hash,
            str(levels_cfg.levels_version),
            coin,
            snapshot.timeframe,
            klass,
            s(weight),
            _num(snapshot.ema9),
            _num(snapshot.ema20),
            _num(snapshot.ema200),
            _num(snapshot.dist9_pct),
            _num(snapshot.dist20_pct),
            _num(snapshot.dist200_pct),
            _num(snapshot.dist9_atr),
            _num(snapshot.dist20_atr),
            _num(snapshot.dist200_atr),
            snapshot.stack,
            _num(snapshot.slope9),
            _num(snapshot.slope20),
            _num(snapshot.slope200),
            _num(snapshot.atr),
            *_context_fields(cache, coin, candles, snapshot, levels_cfg, taker_rate),
        )
    )


def _context_fields(
    cache: LevelCache,
    coin: str,
    candles: list[Candle],
    snapshot: object,
    levels_cfg: LevelSettings,
    taker_rate: Decimal,
) -> tuple[str, ...]:
    price = snapshot.price
    atr_value = snapshot.atr
    fifty, hundred, control = round_anchors(price)
    lookback = levels_cfg.touch_lookback_bars
    higher: list[Decimal] = []
    for timeframe in HIGHER.get(snapshot.timeframe, ()):
        series = cache.candles.get((coin, timeframe))
        if series:
            higher.extend(emas_for(series, levels_cfg.slope_bars))
    count, closest = higher_ema_confluence(hundred, tuple(higher), levels_cfg.confluence_pct)
    closest_pct = None if closest is None else closest * Decimal(100)
    return (
        ema200_side(price, snapshot.ema200),
        _num(atr_distance(price, fifty, atr_value)),
        _num(atr_distance(price, hundred, atr_value)),
        str(prior_touch_count(candles, fifty, lookback)),
        str(prior_touch_count(candles, hundred, lookback)),
        _num(control),
        _num(atr_distance(price, control, atr_value)),
        str(count),
        _num(closest_pct),
        _num(fee_over_atr(price, atr_value, taker_rate)),
    )


def _insert_touches(
    ledger: Ledger,
    touches: tuple[object, ...],
    coin: str,
    ts: str,
    now_ms: int,
    version: str,
    config_hash: str,
    levels_cfg: LevelSettings,
) -> None:
    levels_version = str(levels_cfg.levels_version)
    for touch in touches:
        key = "|".join(
            (
                coin,
                touch.timeframe,
                touch.level_type,
                format(touch.level_px, "f"),
                str(touch.bar_t),
                touch.kind,
            )
        )
        ledger.insert_level_event(
            (
                ts,
                now_ms,
                version,
                config_hash,
                levels_version,
                coin,
                touch.timeframe,
                touch.level_type,
                s(touch.level_px),
                touch.kind,
                touch.side,
                s(touch.close_px),
                key,
            )
        )


def _backfill(
    ledger: Ledger,
    cache: LevelCache,
    candles: list[Candle],
    coin: str,
    timeframe: str,
    now_ms: int,
    ts: str,
    levels_cfg: LevelSettings,
    version: str,
    config_hash: str,
    atr_period: int,
) -> None:
    key = (coin, timeframe)
    if key in cache.backfilled:
        return
    outcomes = resolved_outcomes(
        candles,
        timeframe,
        wing=int(levels_cfg.swing_wing),
        neighbors=int(levels_cfg.round_neighbors),
        lookahead=int(levels_cfg.lookahead_bars),
        tap_atr=levels_cfg.tap_atr,
        bounce_atr=levels_cfg.bounce_atr,
        break_atr=levels_cfg.break_atr,
        atr_period=atr_period,
    )
    levels_version = str(levels_cfg.levels_version)
    for outcome in outcomes:
        event_key = "|".join(
            (
                coin,
                timeframe,
                outcome.level_type,
                format(outcome.level_px, "f"),
                str(outcome.bar_t),
                outcome.side,
            )
        )
        ledger.insert_level_outcome(
            (
                ts,
                now_ms,
                version,
                config_hash,
                levels_version,
                coin,
                timeframe,
                outcome.level_type,
                s(outcome.level_px),
                outcome.side,
                outcome.outcome,
                outcome.lookahead_bars,
                event_key,
            )
        )
    cache.backfilled.add(key)
    if outcomes:
        log.info("levels_lab coin=%s tf=%s rows=%s", coin, timeframe, len(outcomes))


def _context_levels(
    ledger: Ledger,
    cache: LevelCache,
    coin: str,
    book: tuple[tuple[Level, ...], tuple[Level, ...]] | None,
    cluster: Decimal | None,
    now_ms: int,
    ts: str,
    version: str,
    config_hash: str,
    levels_cfg: LevelSettings,
) -> None:
    extra: list[KeyLevel] = []
    host = _host_bars(cache, coin)
    if book is not None:
        bids, asks = book
        multiple = levels_cfg.wall_multiple
        extra.extend(depth_walls(bids, multiple, "book"))
        extra.extend(depth_walls(asks, multiple, "book"))
    if cluster is not None and cluster > 0:
        extra.append(KeyLevel("liq_cluster", cluster, "whale"))
    if not extra or host is None:
        _store_latest(cache, coin, extra)
        return
    timeframe, candles = host
    atr_value = atr(candles, 14)
    noted = marked_levels(tuple(extra), candles[-1])
    tapped = latest_touches(candles, timeframe, tuple(extra), atr_value, levels_cfg.tap_atr)
    _insert_touches(ledger, noted + tapped, coin, ts, now_ms, version, config_hash, levels_cfg)
    _store_latest(cache, coin, extra)


def _store_latest(cache: LevelCache, coin: str, extra: list[KeyLevel]) -> None:
    current = list(cache.latest_levels.get(coin, ()))
    current.extend(extra)
    cache.latest_levels[coin] = tuple(current)


def _host_bars(cache: LevelCache, coin: str) -> tuple[str, list[Candle]] | None:
    for timeframe in ("1m", "5m", "15m", "1h"):
        candles = cache.candles.get((coin, timeframe))
        if candles and len(candles) >= 2:
            return timeframe, candles
    return None


def _num(value: Decimal | None) -> str:
    if value is None:
        return ""
    return s(value)
