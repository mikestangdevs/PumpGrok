"""One paper cycle: public reads, filters, book fills, and the leverage books."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from .book import walk_book
from .config import Settings
from .decimals import ZERO, d, s
from .endpoints import LEADERBOARD_URL
from .errors import DataError
from .filters import assess
from .funding import funding_payment, hours_due, rates_by_hour
from .indicators import closed_candles, trend_bias, trends_agree
from .ledger import Ledger
from .levels.context import into_level
from .levels.feed import LevelCache
from .levels.orders import adjusted_plan
from .levels.run import record_levels
from .liquidations import (
    ContractSpec,
    inst_ids,
    instruments_url,
    liquidation_notional,
    okx_url,
    parse_contract,
)
from .macro import apply_macro, skip_reason
from .maker import (
    CANCELLED,
    MAKER,
    RESTING,
    TAKER,
    RestingOrder,
    load_resting,
    order_plan,
    touch_limit,
    traded_through,
)
from .margin import liquidation_price
from .models import (
    CONFIRM_VARIANT,
    MAKER_VARIANT,
    WIDE_VARIANT,
    XSMOM_VARIANT,
    Assessment,
    Asset,
    Book,
    Candle,
    Level,
    Plan,
    Position,
)
from .parse import (
    parse_assets,
    parse_book,
    parse_candles,
    parse_clearinghouse,
    parse_funding_rows,
    parse_leaderboard,
    parse_meta,
)
from .portfolio import (
    apply_funding,
    book_equity,
    book_unrealized,
    choose_release,
    exit_kind,
    fresh_book,
    is_stale,
    margin_breached,
    open_position,
    settle_close,
    slot_block_reason,
    tighten_stop,
    trail_armed,
    update_halt,
)
from .sizing import plan_entry
from .whales import (
    WhaleBook,
    candidate_addresses,
    features_for,
    load_seed,
    next_poll,
    positions_from_rows,
    replace_address,
)
from .xsmom import (
    bucket_due,
    bucket_id,
    flat_cash,
    leg_notional,
    plan_leg,
    same_membership,
    select_sides,
    trailing_return,
)

log = logging.getLogger("hlpaper")


class Source(Protocol):
    def info(self, payload: dict[str, object]) -> object: ...

    def get_json(self, url: str) -> object: ...


@dataclass
class CoinState:
    asset: Asset
    candles: list[Candle]
    view: Assessment
    bids: tuple[Level, ...]
    asks: tuple[Level, ...]
    book_ok: bool
    trend_4h: str = "unready"


@dataclass
class App:
    cfg: Settings
    source: Source
    ledger: Ledger
    books: dict[int, Book]
    kill_path: Path
    research: dict[str, Book] = field(default_factory=dict)
    contract_specs: dict[str, ContractSpec] = field(default_factory=dict)
    candles_4h: dict[str, list[Candle]] = field(default_factory=dict)
    candles: dict[str, list[Candle]] = field(default_factory=dict)
    prev_oi: dict[str, Decimal] = field(default_factory=dict)
    freeze_until_ms: int = 0
    whales: WhaleBook = field(default_factory=WhaleBook)
    level_cache: LevelCache = field(default_factory=LevelCache)
    clusters: dict[str, Decimal | None] = field(default_factory=dict)
    liq_families: dict[str, tuple[Decimal, int]] = field(default_factory=dict)
    paths: dict[tuple[str, str, int], tuple[Decimal, Decimal]] = field(default_factory=dict)
    resting: dict[tuple[int, str], RestingOrder] = field(default_factory=dict)
    xsmom_due: bool = False


def boot(cfg: Settings, source: Source, ledger: Ledger, kill_path: Path) -> App:
    app = App(cfg=cfg, source=source, ledger=ledger, books={}, kill_path=kill_path)
    app.books = load_books(ledger, cfg)
    app.research = load_research(ledger, cfg)
    app.resting = load_resting(ledger)
    _sync_reserved(app)
    _restore(app)
    note_config_hash(ledger, cfg.config_version, cfg.config_hash)
    return app


def load_books(ledger: Ledger, cfg: Settings) -> dict[int, Book]:
    books: dict[int, Book] = {}
    for leverage in cfg.leverages:
        row = ledger.variant_row(leverage)
        if row is None:
            books[leverage] = _baseline_book(fresh_book(leverage, cfg.starting_equity), cfg, True)
            continue
        book = _book_from_row(row, ledger.open_position_rows(leverage))
        books[leverage] = _baseline_book(book, cfg, True)
    for leverage in _retired_open_variants(ledger, set(books)):
        row = ledger.variant_row(leverage)
        positions = ledger.open_position_rows(leverage)
        if row is None:
            book = fresh_book(leverage, cfg.starting_equity)
            for pos_row in positions:
                pos = _position_from_row(pos_row)
                book.positions[pos.coin] = pos
        else:
            book = _book_from_row(row, positions)
        # Dropped variants stay in the ledger. Keep managing opens; take no new risk.
        books[leverage] = _baseline_book(book, cfg, False)
    return books


def _baseline_book(book: Book, cfg: Settings, entries: bool) -> Book:
    book.trail = True
    book.trail_multiple = cfg.trail_atr_multiple
    book.trail_arm = cfg.trail_arm_atr
    book.entries_enabled = entries
    if not book.strategy:
        book.strategy = "baseline"
    return book


def _retired_open_variants(ledger: Ledger, active: set[int]) -> list[int]:
    rows = ledger.query("SELECT DISTINCT variant FROM positions WHERE status = 'open'")
    found: list[int] = []
    for row in rows:
        variant = int(row["variant"])
        if variant in active or variant >= 100:
            continue
        found.append(variant)
    return sorted(found)


def load_research(ledger: Ledger, cfg: Settings) -> dict[str, Book]:
    """Wide-stop and 4h-agreement books. They sit beside the baseline books."""
    specs = (
        (
            "wide",
            WIDE_VARIANT,
            cfg.wide_leverage,
            cfg.wide_stop_atr,
            cfg.wide_trail_atr,
            cfg.wide_trail_arm,
            False,
        ),
        (
            "4h",
            CONFIRM_VARIANT,
            cfg.confirm_leverage,
            None,
            cfg.confirm_trail_atr,
            cfg.confirm_trail_arm,
            True,
        ),
    )
    books: dict[str, Book] = {}
    for tag, book_id, leverage, stop, trail_multiple, trail_arm, confirm in specs:
        row = ledger.variant_row(book_id)
        positions = ledger.open_position_rows(book_id)
        if row is None:
            books[tag] = _research_fresh(
                tag,
                book_id,
                leverage,
                stop,
                trail_multiple,
                trail_arm,
                confirm,
                cfg.starting_equity,
            )
            continue
        books[tag] = _hydrate(
            leverage,
            tag,
            tag,
            book_id,
            stop,
            True,
            confirm,
            row,
            positions,
            trail_multiple,
            trail_arm,
        )
    books["xsmom"] = _xsmom_book(ledger, cfg)
    books["maker"] = _maker_book(ledger, cfg)
    return books


def _xsmom_book(ledger: Ledger, cfg: Settings) -> Book:
    book = _special_book(ledger, cfg, "xsmom", XSMOM_VARIANT, cfg.xsmom_leverage, False)
    book.signal_entries = False
    book.signal_exits = False
    book.trail = False
    return book


def _maker_book(ledger: Ledger, cfg: Settings) -> Book:
    book = _special_book(ledger, cfg, "maker", MAKER_VARIANT, cfg.maker_leverage, True)
    book.maker_first = True
    book.allow_same_side_replace = cfg.maker_allow_same_side_replace
    book.trail_multiple = cfg.trail_atr_multiple
    book.trail_arm = cfg.trail_arm_atr
    return book


def _special_book(
    ledger: Ledger,
    cfg: Settings,
    tag: str,
    book_id: int,
    leverage: int,
    trail: bool,
) -> Book:
    row = ledger.variant_row(book_id)
    positions = ledger.open_position_rows(book_id)
    if row is None:
        book = _research_fresh(tag, book_id, leverage, None, ZERO, ZERO, False, cfg.starting_equity)
    else:
        book = _hydrate(leverage, tag, tag, book_id, None, trail, False, row, positions)
    book.trail = trail
    book.strategy = tag
    book.tag = tag
    book.book_id = book_id
    return book


def each_book(app: App) -> list[Book]:
    return list(app.books.values()) + list(app.research.values())


def _research_fresh(
    tag: str,
    book_id: int,
    leverage: int,
    stop: Decimal | None,
    trail_multiple: Decimal,
    trail_arm: Decimal,
    confirm: bool,
    equity: Decimal,
) -> Book:
    book = fresh_book(leverage, equity)
    book.tag = tag
    book.strategy = tag
    book.book_id = book_id
    book.stop_multiple = stop
    book.trail = True
    book.trail_multiple = trail_multiple
    book.trail_arm = trail_arm
    book.confirm_4h = confirm
    return book


def note_config_hash(ledger: Ledger, version: str, config_hash: str) -> None:
    key = "first_hash:" + version
    prev = ledger.meta_get(key)
    if prev is None:
        ledger.meta_set(key, config_hash)
        ledger.commit()
        return
    if prev != config_hash:
        log.warning(
            "config_version %s trading hash changed; bump config_version",
            version,
        )


def run_loop(app: App, duration_s: int, stop: Callable[[], bool]) -> None:
    deadline = None if duration_s <= 0 else time.monotonic() + duration_s
    while not stop():
        if deadline is not None and time.monotonic() >= deadline:
            return
        started = time.monotonic()
        try:
            run_cycle(app, datetime.now(UTC))
        except Exception:
            log.exception("cycle failed")
        if deadline is not None and time.monotonic() >= deadline:
            return
        remaining = app.cfg.loop_seconds - (time.monotonic() - started)
        _sleep(remaining, stop)


def run_cycle(app: App, now: datetime) -> None:
    now_ms = int(now.timestamp() * 1000)
    ts = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    app.xsmom_due = _xsmom_due(app, now_ms)
    log.info("cycle ts=%s", ts)
    try:
        assets, missing = _load_universe(app)
    except DataError:
        log.warning("meta fetch failed; cycle skipped")
        return
    for name in missing:
        log.warning("universe skip %s not in metaAndAssetCtxs", name)
    freeze = _freeze_state(app, now_ms)
    states = _coin_states(app, assets, now_ms, ts, freeze)
    marks = _marks(states, each_book(app))
    _funding_and_exits(app, states, now_ms, ts)
    _release_stale(app, states, now_ms, ts)
    _halts(app, marks, now, app.kill_path.is_file())
    if app.kill_path.is_file():
        _flatten(app, states, now_ms, ts)
    else:
        _entries(app, states, now_ms, ts, marks)
    _save_books(app)
    _track_paths(app, states, now_ms)
    _poll_whales(app, states, now_ms, ts)
    _update_levels(app, states, now_ms, ts)
    _snapshots(app, states, now_ms, ts, marks)
    _remember(app, states)
    app.ledger.commit()


def _sleep(seconds: float, stop: Callable[[], bool]) -> None:
    if seconds <= 0:
        return
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if stop():
            return
        try:
            time.sleep(min(1.0, end - time.monotonic()))
        except InterruptedError:
            return


def _restore(app: App) -> None:
    raw = app.ledger.meta_get("freeze_until_ms")
    app.freeze_until_ms = int(raw) if raw else 0
    for coin in app.cfg.universe:
        prev = app.ledger.meta_get("oi:" + coin)
        if prev is not None:
            app.prev_oi[coin] = d(prev)


def _book_from_row(row: object, pos_rows: list[object]) -> Book:
    leverage = int(row["variant"])
    return _hydrate(leverage, str(leverage), "baseline", 0, None, False, False, row, pos_rows)


def _hydrate(
    leverage: int,
    tag: str,
    strategy: str,
    book_id: int,
    stop: Decimal | None,
    trail: bool,
    confirm: bool,
    row: object,
    pos_rows: list[object],
    trail_multiple: Decimal | None = None,
    trail_arm: Decimal = ZERO,
) -> Book:
    book = Book(
        leverage=leverage,
        cash=d(row["cash"]),
        realized=d(row["realized"]),
        positions={},
        day_key=str(row["day_key"]),
        day_start_equity=d(row["day_start_equity"]),
        halt_reason=str(row["halt_reason"]),
        tag=tag,
        strategy=strategy,
        book_id=book_id,
        stop_multiple=stop,
        trail=trail,
        confirm_4h=confirm,
        trail_multiple=trail_multiple,
        trail_arm=trail_arm,
    )
    for pos_row in pos_rows:
        pos = _position_from_row(pos_row)
        book.positions[pos.coin] = pos
    return book


def _position_from_row(row: object) -> Position:
    side = 1 if row["side"] == "long" else -1
    return Position(
        coin=str(row["coin"]),
        side=side,
        qty=d(row["qty"]),
        entry=d(row["entry_px"]),
        stop=d(row["stop_px"]),
        liq=d(row["liq_px"]),
        leverage=int(row["leverage"]),
        isolated_margin=d(row["isolated_margin"]),
        initial_margin=d(row["initial_margin"]),
        fees=d(row["fees"]),
        funding=d(row["funding"]),
        opened_ts=str(row["opened_ts"]),
        opened_ms=int(row["opened_ms"]),
        last_funding_hour=int(row["last_funding_hour"]),
        config_version=str(row["config_version"]),
        config_hash=str(row["config_hash"]),
        row_id=int(row["id"]),
    )


def _load_universe(app: App) -> tuple[list[Asset], list[str]]:
    payload = app.source.info({"type": "metaAndAssetCtxs"})
    meta, ctxs = parse_meta(payload)
    return parse_assets(meta, ctxs, app.cfg.universe)


def _coin_states(
    app: App,
    assets: list[Asset],
    now_ms: int,
    ts: str,
    freeze: bool,
) -> list[CoinState]:
    states: list[CoinState] = []
    for asset in assets:
        candles = _refresh_candles(app, asset.name, now_ms)
        if not candles:
            log.warning("stale coin=%s candles unavailable", asset.name)
            continue
        view = apply_macro(
            assess(
                candles,
                asset.funding,
                asset.open_interest,
                app.prev_oi.get(asset.name),
                freeze,
                app.cfg,
                now_ms=now_ms,
                bar_ms=3_600_000,
            ),
            app.cfg.macro_events,
            datetime.fromtimestamp(now_ms / 1000, UTC),
        )
        bids: tuple[Level, ...] = ()
        asks: tuple[Level, ...] = ()
        book_ok = False
        if _needs_book(app, asset.name, view.entry):
            parsed = _fetch_book(app, asset.name)
            if parsed is None:
                log.warning("book unavailable coin=%s", asset.name)
            else:
                bids, asks = parsed
                book_ok = True
        trend_4h = _trend_4h(app, asset.name, now_ms)
        _record_filter(app, asset, view, freeze, ts, now_ms, trend_4h)
        states.append(CoinState(asset, candles, view, bids, asks, book_ok, trend_4h))
    return states


def _trend_4h(app: App, coin: str, now_ms: int) -> str:
    candles = _refresh_4h(app, coin, now_ms)
    if not candles:
        return "unready"
    closed = closed_candles(candles, now_ms, 4 * 3_600_000)
    if not closed:
        return "unready"
    return trend_bias([candle.close for candle in closed], app.cfg.ema_fast, app.cfg.ema_slow)


def _refresh_4h(app: App, coin: str, now_ms: int) -> list[Candle] | None:
    existing = app.candles_4h.get(coin)
    if existing and now_ms - existing[-1].t < 4 * 3_600_000:
        return existing
    start = now_ms - 120 * 4 * 3_600_000
    try:
        payload = app.source.info(
            {
                "type": "candleSnapshot",
                "req": {"coin": coin, "interval": "4h", "startTime": start, "endTime": now_ms},
            }
        )
        fresh = parse_candles(payload)
    except DataError:
        return existing
    merged = {candle.t: candle for candle in (existing or [])}
    for candle in fresh:
        merged[candle.t] = candle
    ordered = [merged[key] for key in sorted(merged)]
    app.candles_4h[coin] = ordered[-120:]
    return app.candles_4h[coin]


def _refresh_candles(app: App, coin: str, now_ms: int) -> list[Candle] | None:
    existing = app.candles.get(coin)
    if existing:
        start = existing[-1].t - 5 * 3_600_000
    else:
        span_days = max(app.cfg.range_days + 3, app.cfg.xsmom_lookback_days + 2)
        start = now_ms - span_days * 86_400_000
    try:
        payload = app.source.info(
            {
                "type": "candleSnapshot",
                "req": {"coin": coin, "interval": "1h", "startTime": start, "endTime": now_ms},
            }
        )
        fresh = parse_candles(payload)
    except DataError:
        return existing
    merged = {candle.t: candle for candle in (existing or [])}
    for candle in fresh:
        merged[candle.t] = candle
    ordered = [merged[key] for key in sorted(merged)]
    keep = max(500, app.cfg.xsmom_lookback_days * 24 + 48)
    app.candles[coin] = ordered[-keep:]
    return app.candles[coin]


def _fetch_book(app: App, coin: str) -> tuple[tuple[Level, ...], tuple[Level, ...]] | None:
    try:
        return parse_book(app.source.info({"type": "l2Book", "coin": coin}))
    except DataError:
        return None


def _held(app: App, coin: str) -> bool:
    return any(coin in book.positions for book in each_book(app))


def _needs_book(app: App, coin: str, entry: str) -> bool:
    if entry in ("long", "short") or _held(app, coin) or app.xsmom_due:
        return True
    return any(order.coin == coin for order in app.resting.values())


def _xsmom_due(app: App, now_ms: int) -> bool:
    raw = app.ledger.meta_get("xsmom_bucket")
    last = int(raw) if raw is not None else None
    pending = app.ledger.meta_get("xsmom_pending") == "1"
    return bucket_due(last, pending, now_ms, app.cfg.xsmom_rebalance_hours)


def _record_filter(
    app: App,
    asset: Asset,
    view: Assessment,
    freeze: bool,
    ts: str,
    now_ms: int,
    trend_4h: str,
) -> None:
    atr_text = s(view.atr) if view.atr is not None else "na"
    range_text = s(view.range_pos) if view.range_pos is not None else "na"
    reason_text = ",".join(view.reasons) if view.reasons else "none"
    log.info(
        "filter coin=%s trend=%s entry=%s quiet=%s crowded=%s extended=%s freeze=%s "
        "funding=%s oi=%s mark=%s atr=%s range=%s reasons=%s event_tag=%s "
        "trend_1h=%s trend_4h=%s agree_4h=%s",
        asset.name,
        view.trend,
        view.entry,
        int(view.quiet),
        view.crowded or "none",
        view.extended or "none",
        int(freeze),
        s(asset.funding),
        s(asset.open_interest),
        s(asset.mark),
        atr_text,
        range_text,
        reason_text,
        view.event_tag or "none",
        view.trend,
        trend_4h,
        trends_agree(view.trend, trend_4h),
    )
    version, config_hash = app.cfg.config_version, app.cfg.config_hash
    app.ledger.insert_decision(
        (
            ts,
            now_ms,
            version,
            config_hash,
            asset.name,
            view.trend,
            view.entry,
            int(view.quiet),
            view.crowded,
            view.extended,
            int(freeze),
            s(asset.funding),
            s(asset.open_interest),
            s(asset.mark),
            atr_text,
            range_text,
            reason_text,
            view.event_tag,
            view.trend,
            trend_4h,
            trends_agree(view.trend, trend_4h),
        )
    )


def _marks(states: list[CoinState], books: list[Book]) -> dict[str, Decimal]:
    marks = {state.asset.name: state.asset.mark for state in states}
    for book in books:
        for coin, pos in book.positions.items():
            marks.setdefault(coin, pos.entry)
    return marks


def _funding_and_exits(app: App, states: list[CoinState], now_ms: int, ts: str) -> None:
    for state in states:
        for book in each_book(app):
            pos = book.positions.get(state.asset.name)
            if pos is None:
                continue
            _charge_funding(app, book, pos, state, now_ms, ts)
            if not book.signal_exits:
                _liquidation_only(app, book, pos, state, now_ms, ts)
                continue
            if _refresh_liq(pos, state.asset):
                # Status reads liq_px from the ledger. Funding writes that column
                # before this refresh, so persist the entry price on the same cycle.
                _touch_position(app, pos)
            distance = book.trail_multiple
            if distance is None:
                distance = book.stop_multiple
            if (
                book.trail
                and distance is not None
                and trail_armed(pos, state.asset.mark, state.view.atr, book.trail_arm)
                and tighten_stop(pos, state.asset.mark, state.view.atr, distance)
            ):
                _touch_position(app, pos)
            kind = exit_kind(
                pos,
                state.asset.mark,
                state.view.trend,
                margin_breached(pos, state.asset.mark, state.asset.tiers),
            )
            if kind is not None:
                _close(app, book, state, pos, kind, now_ms, ts, force=True)


def _charge_funding(
    app: App,
    book: Book,
    pos: Position,
    state: CoinState,
    now_ms: int,
    ts: str,
) -> None:
    due = hours_due(pos.last_funding_hour, now_ms // 3_600_000)
    if not due:
        return
    rates = _funding_rates(app, state.asset, pos.last_funding_hour * 3_600_000)
    for hour in due:
        rate, source = _rate_for(rates, hour, state.asset.funding)
        payment = funding_payment(pos.side, pos.qty, state.asset.oracle, rate)
        apply_funding(pos, payment, hour)
        log.info(
            "funding variant=%s coin=%s hour=%s rate=%s payment=%s source=%s",
            book.variant_key(),
            pos.coin,
            hour,
            s(rate),
            s(payment),
            source,
        )
        app.ledger.insert_funding(
            (
                ts,
                now_ms,
                app.cfg.config_version,
                app.cfg.config_hash,
                book.variant_key(),
                pos.coin,
                s(rate),
                s(payment),
                pos.row_id or 0,
            )
        )
    _touch_position(app, pos)


def _funding_rates(app: App, asset: Asset, start_ms: int) -> dict[int, Decimal]:
    try:
        payload = app.source.info(
            {"type": "fundingHistory", "coin": asset.name, "startTime": start_ms}
        )
        return rates_by_hour(parse_funding_rows(payload))
    except DataError:
        log.warning("funding history unavailable coin=%s", asset.name)
        return {}


def _rate_for(rates: dict[int, Decimal], hour: int, fallback: Decimal) -> tuple[Decimal, str]:
    if hour in rates:
        return rates[hour], "history"
    return fallback, "predicted"


def _refresh_liq(pos: Position, asset: Asset) -> bool:
    """Set the liquidation price from the fill and the initial margin.

    Returns whether the stored price changed. Status prints the ledger column,
    so the caller must write the row when this returns true.
    """
    if pos.initial_margin <= 0 or pos.qty <= 0 or pos.entry <= 0:
        return False
    liq = liquidation_price(pos.side, pos.entry, pos.qty, pos.initial_margin, asset.tiers)
    if liq == pos.liq:
        return False
    pos.liq = liq
    return True


def _touch_position(app: App, pos: Position) -> None:
    if pos.row_id is None:
        return
    app.ledger.update_position_risk(
        pos.row_id,
        s(pos.isolated_margin),
        s(pos.funding),
        s(pos.liq),
        pos.last_funding_hour,
        s(pos.stop),
    )


def _liquidation_only(
    app: App,
    book: Book,
    pos: Position,
    state: CoinState,
    now_ms: int,
    ts: str,
) -> None:
    """Momentum legs leave on liquidation, margin, rebalance, or the kill file."""
    breached = margin_breached(pos, state.asset.mark, state.asset.tiers)
    mark = state.asset.mark
    hit = (pos.side == 1 and mark <= pos.liq) or (pos.side == -1 and mark >= pos.liq)
    if breached or hit:
        _close(app, book, state, pos, "liquidation", now_ms, ts, force=True)


def _close(
    app: App,
    book: Book,
    state: CoinState,
    pos: Position,
    reason: str,
    now_ms: int,
    ts: str,
    *,
    force: bool,
) -> None:
    _one_path(app, book.variant_key(), pos, state.asset.mark, state.view.atr, now_ms, closed=True)
    levels = state.bids if pos.side == 1 else state.asks
    if not levels:
        log.warning(
            "exit unfilled variant=%s coin=%s reason=%s", book.variant_key(), pos.coin, reason
        )
        return
    walked = walk_book(
        levels,
        pos.qty,
        levels[0].px,
        app.cfg.max_slippage_bps,
        app.cfg.min_fill_ratio,
        force=force,
    )
    if walked is None:
        log.warning(
            "exit unfilled variant=%s coin=%s reason=%s", book.variant_key(), pos.coin, reason
        )
        return
    exit_fee = walked.notional * app.cfg.taker_rate
    row_id = pos.row_id
    isolated = pos.isolated_margin
    funding = pos.funding
    liq = pos.liq
    side_name = "long" if pos.side == 1 else "short"
    realized, clamped = settle_close(book, pos.coin, walked.vwap, exit_fee)
    close_reason = reason + ("_backstop" if clamped else "")
    if row_id is not None:
        app.ledger.close_position_row(
            row_id,
            ts,
            close_reason,
            s(realized),
            s(isolated),
            s(funding),
            s(liq),
        )
    _trade(
        app,
        book.variant_key(),
        pos.coin,
        side_name,
        "close",
        walked,
        exit_fee,
        close_reason,
        realized,
        ts,
        now_ms,
    )
    _action(app, book.variant_key(), pos.coin, "close", close_reason, ts, now_ms)
    log.info(
        "fill variant=%s coin=%s action=close reason=%s qty=%s vwap=%s fee=%s pnl=%s",
        book.variant_key(),
        pos.coin,
        close_reason,
        s(walked.qty),
        s(walked.vwap),
        s(exit_fee),
        s(realized),
    )


def _halts(app: App, marks: dict[str, Decimal], now: datetime, kill: bool) -> None:
    day = now.astimezone(UTC).strftime("%Y-%m-%d")
    for book in each_book(app):
        equity = book_equity(book, marks)
        before = book.halt_reason
        update_halt(book, equity, day, app.cfg.daily_loss_halt_pct, kill)
        if book.halt_reason != before:
            log.warning(
                "halt variant=%s reason=%s", book.variant_key(), book.halt_reason or "clear"
            )


def _flatten(app: App, states: list[CoinState], now_ms: int, ts: str) -> None:
    _cancel_resting(app, "kill", now_ms, ts)
    by_name = {state.asset.name: state for state in states}
    for book in each_book(app):
        for coin in list(book.positions):
            state = by_name.get(coin)
            pos = book.positions.get(coin)
            if state is None or pos is None or not state.book_ok:
                log.warning(
                    "kill flatten waiting for book variant=%s coin=%s", book.variant_key(), coin
                )
                continue
            _close(app, book, state, pos, "kill", now_ms, ts, force=True)


def _entries(
    app: App,
    states: list[CoinState],
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
) -> None:
    _resolve_resting(app, states, now_ms, ts, marks)
    by_name = {state.asset.name: state for state in states}
    for state in states:
        for book in each_book(app):
            _route_entry(app, book, state, now_ms, ts, marks, by_name)
    _rebalance_xsmom(app, states, now_ms, ts, marks)


def _release_stale(app: App, states: list[CoinState], now_ms: int, ts: str) -> None:
    """Close flat or underwater positions held past max_hold. With-trend winners stay."""
    if app.cfg.max_hold_hours <= 0:
        return
    hold_ms = app.cfg.max_hold_hours * 3_600_000
    by_name = {state.asset.name: state for state in states}
    for book in each_book(app):
        if not book.signal_exits:
            continue
        for coin in list(book.positions):
            state = by_name.get(coin)
            pos = book.positions.get(coin)
            if state is None or pos is None or not state.book_ok:
                continue
            if is_stale(pos, state.view.trend, state.asset.mark, now_ms, hold_ms):
                _close(app, book, state, pos, "stale", now_ms, ts, force=True)


def _route_entry(
    app: App,
    book: Book,
    state: CoinState,
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
    by_name: dict[str, CoinState],
) -> None:
    if not book.signal_entries:
        return
    if book.maker_first:
        _enter_maker(app, book, state, now_ms, ts, marks, by_name)
        return
    _one_entry(app, book, state, now_ms, ts, marks, by_name)


def _enter_maker(
    app: App,
    book: Book,
    state: CoinState,
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
    by_name: dict[str, CoinState],
) -> None:
    side = _gated_side(app, book, state, now_ms, ts, marks, by_name)
    if side is None:
        return
    _place_maker(app, book, state, side, now_ms, ts, marks)


def _one_entry(
    app: App,
    book: Book,
    state: CoinState,
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
    by_name: dict[str, CoinState],
) -> None:
    side = _gated_side(app, book, state, now_ms, ts, marks, by_name)
    if side is None:
        return
    _open_taker(app, book, state, side, now_ms, ts, marks, "entry", "")


def _gated_side(
    app: App,
    book: Book,
    state: CoinState,
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
    by_name: dict[str, CoinState],
) -> int | None:
    variant = book.variant_key()
    coin = state.asset.name
    if state.view.entry not in ("long", "short"):
        _action(app, variant, coin, "skip", skip_reason(state.view), ts, now_ms)
        return None
    confirm = _confirm_skip(book, state)
    if confirm:
        _action(app, variant, coin, "skip", confirm, ts, now_ms)
        return None
    side = 1 if state.view.entry == "long" else -1
    blocked = _entry_blocked(app, book, coin, side)
    if blocked in ("max_positions", "side_cap"):
        freed = _free_slot(app, book, state, side, now_ms, ts, marks, by_name)
        if freed:
            blocked = _entry_blocked(app, book, coin, side)
    if blocked:
        _action(app, variant, coin, "skip", blocked, ts, now_ms)
        return None
    if not state.book_ok:
        _action(app, variant, coin, "skip", "empty_book", ts, now_ms)
        return None
    pending = _pending_block(app, book, coin, side)
    if pending:
        _action(app, variant, coin, "skip", pending, ts, now_ms)
        return None
    return side


def _open_taker(
    app: App,
    book: Book,
    state: CoinState,
    side: int,
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
    reason: str,
    liquidity: str,
) -> bool:
    variant = book.variant_key()
    levels = state.asks if side == 1 else state.bids
    atr_value = state.view.atr if state.view.atr is not None else ZERO
    plan, why = plan_entry(
        side=side,
        equity=book_equity(book, marks),
        cash=book.cash,
        atr_value=atr_value,
        tiers=state.asset.tiers,
        leverage=book.leverage,
        sz_decimals=state.asset.sz_decimals,
        levels=levels,
        cfg=app.cfg,
        stop_atr_multiple=book.stop_multiple,
    )
    if plan is None:
        _action(app, variant, state.asset.name, "skip", why, ts, now_ms)
        return False
    plan, why = _apply_level_stop(app, book, state, side, plan)
    if plan is None:
        _action(app, variant, state.asset.name, "skip", why, ts, now_ms)
        return False
    if _blocked_into_level(app, state, side, plan.vwap):
        _action(app, variant, state.asset.name, "skip", "into_level", ts, now_ms)
        return False
    _commit_open(app, book, state.asset.name, side, plan, reason, liquidity, ts, now_ms)
    return True


def _commit_open(
    app: App,
    book: Book,
    coin: str,
    side: int,
    plan: Plan,
    reason: str,
    liquidity: str,
    ts: str,
    now_ms: int,
    *,
    cash_reserved: bool = False,
) -> None:
    variant = book.variant_key()
    pos = open_position(
        book,
        plan,
        coin,
        side,
        ts,
        now_ms,
        now_ms // 3_600_000,
        app.cfg.config_version,
        app.cfg.config_hash,
        cash_reserved=cash_reserved,
    )
    pos.row_id = app.ledger.insert_position(_position_values(variant, pos))
    _trade(
        app,
        variant,
        coin,
        "long" if side == 1 else "short",
        "open",
        plan,
        plan.fee,
        reason,
        ZERO,
        ts,
        now_ms,
        liquidity,
    )
    _action(app, variant, coin, "open", reason, ts, now_ms)
    log.info(
        "fill variant=%s coin=%s action=open side=%s qty=%s vwap=%s stop=%s liq=%s fee=%s",
        variant,
        coin,
        "long" if side == 1 else "short",
        s(plan.qty),
        s(plan.vwap),
        s(plan.stop),
        s(plan.liq),
        s(plan.fee),
    )


def _pending_block(app: App, book: Book, coin: str, side: int) -> str:
    if not book.maker_first:
        return ""
    orders = [order for order in app.resting.values() if order.variant == book.variant_key()]
    if any(order.coin == coin for order in orders):
        return "resting"
    if len(book.positions) + len(orders) >= app.cfg.max_open_positions:
        return "max_positions"
    if app.cfg.max_per_side > 0:
        same = sum(1 for pos in book.positions.values() if pos.side == side)
        same += sum(1 for order in orders if order.side == side)
        if same >= app.cfg.max_per_side:
            return "side_cap"
    return ""


def _place_maker(
    app: App,
    book: Book,
    state: CoinState,
    side: int,
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
) -> None:
    limit = touch_limit(side, state.bids, state.asks)
    variant = book.variant_key()
    if limit is None:
        _action(app, variant, state.asset.name, "skip", "empty_book", ts, now_ms)
        return
    plan = _maker_plan(app, book, state, side, limit, marks, ts, now_ms)
    if plan is None:
        return
    book.cash -= plan.margin + plan.fee
    side_name = "long" if side == 1 else "short"
    row_id = app.ledger.insert_resting(
        (
            variant,
            state.asset.name,
            side_name,
            s(plan.vwap),
            s(plan.qty),
            s(plan.stop),
            s(plan.liq),
            s(plan.margin),
            s(plan.fee),
            s(plan.notional),
            ts,
            now_ms,
            0,
            RESTING,
            app.cfg.config_version,
            app.cfg.config_hash,
        )
    )
    app.resting[(variant, state.asset.name)] = RestingOrder(
        row_id=row_id,
        variant=variant,
        coin=state.asset.name,
        side=side,
        limit_px=plan.vwap,
        qty=plan.qty,
        stop=plan.stop,
        liq=plan.liq,
        margin=plan.margin,
        fee=plan.fee,
        notional=plan.notional,
        placed_ms=now_ms,
        cycles_waited=0,
    )
    _sync_reserved(app)
    _action(app, variant, state.asset.name, "resting", MAKER, ts, now_ms)


def _maker_plan(
    app: App,
    book: Book,
    state: CoinState,
    side: int,
    limit: Decimal,
    marks: dict[str, Decimal],
    ts: str,
    now_ms: int,
) -> Plan | None:
    levels = (Level(limit, Decimal("1000000000")),)
    atr_value = state.view.atr if state.view.atr is not None else ZERO
    planned, why = plan_entry(
        side=side,
        equity=book_equity(book, marks),
        cash=book.cash,
        atr_value=atr_value,
        tiers=state.asset.tiers,
        leverage=book.leverage,
        sz_decimals=state.asset.sz_decimals,
        levels=levels,
        cfg=app.cfg,
        stop_atr_multiple=book.stop_multiple,
        fee_rate=app.cfg.maker_rate,
    )
    variant = book.variant_key()
    if planned is None:
        _action(app, variant, state.asset.name, "skip", why, ts, now_ms)
        return None
    adjusted, why = _apply_level_stop(app, book, state, side, planned)
    if not isinstance(adjusted, Plan):
        _action(app, variant, state.asset.name, "skip", why, ts, now_ms)
        return None
    if _blocked_into_level(app, state, side, adjusted.vwap):
        _action(app, variant, state.asset.name, "skip", "into_level", ts, now_ms)
        return None
    return adjusted


def _resolve_resting(
    app: App,
    states: list[CoinState],
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
) -> None:
    by_name = {state.asset.name: state for state in states}
    for order in list(app.resting.values()):
        _resolve_one(app, order, by_name, now_ms, ts, marks)


def _resolve_one(
    app: App,
    order: RestingOrder,
    by_name: dict[str, CoinState],
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
) -> None:
    book = _book_for(app, order.variant)
    state = by_name.get(order.coin)
    if book is None or state is None or not state.book_ok:
        return
    if book.halt_reason or not _maker_signal_live(state, order.side):
        reason = "maker_halt" if book.halt_reason else "maker_signal"
        _drop_order(app, book, order, reason, ts, now_ms)
        return
    order.cycles_waited += 1
    app.ledger.update_resting(order.row_id, order.cycles_waited, RESTING)
    if _order_through(order, state):
        _fill_resting(app, book, state, order, ts, now_ms)
        return
    if order.cycles_waited >= app.cfg.maker_timeout_cycles:
        _timeout_order(app, book, state, order, now_ms, ts, marks)


def _order_through(order: RestingOrder, state: CoinState) -> bool:
    bid = state.bids[0].px if state.bids else state.asset.mark
    ask = state.asks[0].px if state.asks else state.asset.mark
    return traded_through(order.side, order.limit_px, state.asset.mark, bid, ask)


def _maker_signal_live(state: CoinState, side: int) -> bool:
    if "liq_freeze" in state.view.reasons or "macro_freeze" in state.view.reasons:
        return False
    wanted = "long" if side == 1 else "short"
    return state.view.entry == wanted


def _fill_resting(
    app: App,
    book: Book,
    state: CoinState,
    order: RestingOrder,
    ts: str,
    now_ms: int,
) -> None:
    _forget_order(app, order, "filled")
    _sync_reserved(app)
    _commit_open(
        app,
        book,
        order.coin,
        order.side,
        order_plan(order),
        MAKER,
        MAKER,
        ts,
        now_ms,
        cash_reserved=True,
    )


def _timeout_order(
    app: App,
    book: Book,
    state: CoinState,
    order: RestingOrder,
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
) -> None:
    _release_order_cash(book, order)
    if not app.cfg.maker_timeout_taker:
        _forget_order(app, order, CANCELLED)
        _sync_reserved(app)
        _action(app, order.variant, order.coin, "cancel", "maker_timeout", ts, now_ms)
        return
    _forget_order(app, order, TAKER)
    _sync_reserved(app)
    _open_taker(app, book, state, order.side, now_ms, ts, marks, "maker_taker", TAKER)


def _drop_order(
    app: App,
    book: Book,
    order: RestingOrder,
    reason: str,
    ts: str,
    now_ms: int,
) -> None:
    _release_order_cash(book, order)
    _forget_order(app, order, CANCELLED)
    _sync_reserved(app)
    _action(app, order.variant, order.coin, "cancel", reason, ts, now_ms)


def _cancel_resting(app: App, reason: str, now_ms: int, ts: str) -> None:
    for order in list(app.resting.values()):
        book = _book_for(app, order.variant)
        if book is None:
            continue
        _drop_order(app, book, order, reason, ts, now_ms)


def _release_order_cash(book: Book, order: RestingOrder) -> None:
    book.cash += order.margin + order.fee


def _sync_reserved(app: App) -> None:
    """Locked maker margin is still equity. Cash alone would look like a loss."""
    for book in each_book(app):
        locked = ZERO
        for order in app.resting.values():
            if order.variant == book.variant_key():
                locked += order.margin + order.fee
        book.reserved = locked


def _forget_order(app: App, order: RestingOrder, status: str) -> None:
    app.resting.pop((order.variant, order.coin), None)
    app.ledger.update_resting(order.row_id, order.cycles_waited, status)


def _book_for(app: App, variant: int) -> Book | None:
    for book in each_book(app):
        if book.variant_key() == variant:
            return book
    return None


def _rebalance_xsmom(
    app: App,
    states: list[CoinState],
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
) -> None:
    book = app.research.get("xsmom")
    if book is None or not book.entries_enabled or not app.xsmom_due or book.halt_reason:
        return
    frozen = _freeze_token(states)
    if frozen:
        app.ledger.meta_set("xsmom_pending", "1")
        reason = skip_reason(states[0].view) if states else frozen
        _action(app, book.variant_key(), "*", "skip", reason, ts, now_ms)
        return
    chosen = _xsmom_choice(app, states, now_ms)
    if chosen is None:
        _stamp_xsmom(app, now_ms)
        _action(app, book.variant_key(), "*", "skip", "xsmom_thin", ts, now_ms)
        return
    longs, shorts = chosen
    if same_membership(book.positions, longs, shorts):
        _stamp_xsmom(app, now_ms)
        return
    plans = _xsmom_plans(app, book, states, longs, shorts, marks)
    if plans is None:
        app.ledger.meta_set("xsmom_pending", "1")
        _action(app, book.variant_key(), "*", "skip", "xsmom_unfilled", ts, now_ms)
        return
    if not _flatten_book(app, book, states, now_ms, ts):
        app.ledger.meta_set("xsmom_pending", "1")
        return
    for coin, side, plan in plans:
        _commit_open(app, book, coin, side, plan, "xsmom", TAKER, ts, now_ms)
    _stamp_xsmom(app, now_ms)


def _xsmom_choice(
    app: App,
    states: list[CoinState],
    now_ms: int,
) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    returns: dict[str, Decimal] = {}
    lookback = app.cfg.xsmom_lookback_days * 24
    for state in states:
        ret = trailing_return(state.candles, now_ms, lookback, app.cfg.xsmom_min_bars)
        if ret is not None:
            returns[state.asset.name] = ret
    return select_sides(returns, app.cfg.xsmom_top_k, app.cfg.xsmom_bottom_k)


def _xsmom_plans(
    app: App,
    book: Book,
    states: list[CoinState],
    longs: tuple[str, ...],
    shorts: tuple[str, ...],
    marks: dict[str, Decimal],
) -> list[tuple[str, int, Plan]] | None:
    equity = book_equity(book, marks)
    available = flat_cash(book, marks, app.cfg.taker_rate)
    by_name = {state.asset.name: state for state in states}
    spent = ZERO
    planned: list[tuple[str, int, Plan]] = []
    for coin, side, width in _xsmom_names(longs, shorts):
        state = by_name.get(coin)
        if state is None or not state.book_ok:
            return None
        levels = state.asks if side == 1 else state.bids
        notional = leg_notional(equity, app.cfg.xsmom_side_fraction, width)
        plan, _why = plan_leg(
            side=side,
            notional=notional,
            levels=levels,
            sz_decimals=state.asset.sz_decimals,
            leverage=book.leverage,
            tiers=state.asset.tiers,
            cash=available - spent,
            taker_rate=app.cfg.taker_rate,
            max_slippage_bps=app.cfg.max_slippage_bps,
            min_fill_ratio=app.cfg.min_fill_ratio,
        )
        if plan is None:
            return None
        spent += plan.margin + plan.fee
        planned.append((coin, side, plan))
    return planned


def _xsmom_names(
    longs: tuple[str, ...],
    shorts: tuple[str, ...],
) -> list[tuple[str, int, int]]:
    rows = [(coin, 1, len(longs)) for coin in longs]
    rows.extend((coin, -1, len(shorts)) for coin in shorts)
    return rows


def _flatten_book(
    app: App,
    book: Book,
    states: list[CoinState],
    now_ms: int,
    ts: str,
) -> bool:
    by_name = {state.asset.name: state for state in states}
    for coin in list(book.positions):
        state = by_name.get(coin)
        pos = book.positions.get(coin)
        if state is None or pos is None or not state.book_ok:
            return False
        _close(app, book, state, pos, "rebalance", now_ms, ts, force=True)
        if coin in book.positions:
            return False
    return True


def _freeze_token(states: list[CoinState]) -> str:
    if not states:
        return "no_market"
    reasons = states[0].view.reasons
    if "liq_freeze" in reasons:
        return "liq_freeze"
    if "macro_freeze" in reasons:
        return "macro_freeze"
    return ""


def _stamp_xsmom(app: App, now_ms: int) -> None:
    app.ledger.meta_set("xsmom_bucket", str(bucket_id(now_ms, app.cfg.xsmom_rebalance_hours)))
    app.ledger.meta_set("xsmom_pending", "0")


def _confirm_skip(book: Book, state: CoinState) -> str:
    if not book.confirm_4h:
        return ""
    if state.trend_4h == "unready":
        return "4h_unready"
    if state.trend_4h != state.view.entry:
        return "4h_disagree"
    return ""


def _apply_level_stop(
    app: App,
    book: Book,
    state: CoinState,
    side: int,
    plan: object,
) -> tuple[object | None, str]:
    if not app.cfg.levels.place_stop_beyond:
        return plan, "open"
    atr_value = state.view.atr if state.view.atr is not None else ZERO
    buffer = atr_value * app.cfg.levels.stop_buffer_atr
    levels = app.level_cache.latest_levels.get(state.asset.name, ())
    return adjusted_plan(
        plan,  # type: ignore[arg-type]
        side=side,
        levels=levels,  # type: ignore[arg-type]
        buffer=buffer,
        sz_decimals=state.asset.sz_decimals,
        leverage=book.leverage,
        tiers=state.asset.tiers,
        cash=book.cash,
        cfg=app.cfg,
    )


def _blocked_into_level(app: App, state: CoinState, side: int, entry: Decimal) -> bool:
    levels = app.level_cache.latest_levels.get(state.asset.name, ())
    prices = tuple(level.price for level in levels)  # type: ignore[attr-defined]
    return into_level(
        enabled=app.cfg.levels.block_into_level,
        side=side,
        entry=entry,
        atr_value=state.view.atr,
        levels=prices,
        max_atr=app.cfg.levels.into_level_atr,
    )


def _track_paths(app: App, states: list[CoinState], now_ms: int) -> None:
    atrs = {state.asset.name: state.view.atr for state in states}
    marks = {state.asset.name: state.asset.mark for state in states}
    for book in each_book(app):
        for coin, pos in book.positions.items():
            _one_path(
                app,
                book.variant_key(),
                pos,
                marks.get(coin, pos.entry),
                atrs.get(coin),
                now_ms,
                False,
            )


def _one_path(
    app: App,
    leverage: int | str,
    pos: Position,
    mark: Decimal,
    atr_value: Decimal | None,
    now_ms: int,
    closed: bool,
) -> None:
    key = (str(leverage), pos.coin, pos.opened_ms)
    mae, mfe = app.paths.get(key, (ZERO, ZERO))
    if atr_value is not None and atr_value > 0:
        move = (mark - pos.entry) / atr_value * Decimal(pos.side)
        if move > 0:
            mfe = max(mfe, move)
        elif move < 0:
            mae = max(mae, -move)
    app.paths[key] = (mae, mfe)
    actual = max(0, (now_ms - pos.opened_ms) // 1000)
    app.ledger.upsert_trade_path(
        (
            leverage,
            pos.coin,
            "long" if pos.side == 1 else "short",
            pos.opened_ms,
            now_ms if closed else 0,
            app.cfg.levels.estimated_hold_seconds,
            actual,
            s(mae),
            s(mfe),
            "closed" if closed else "open",
            app.cfg.config_version,
            app.cfg.config_hash,
            app.cfg.levels.levels_version,
        )
    )
    if closed:
        app.paths.pop(key, None)


def _update_levels(app: App, states: list[CoinState], now_ms: int, ts: str) -> None:
    books = {state.asset.name: (state.bids, state.asks) for state in states if state.book_ok}
    hours = {state.asset.name: state.candles for state in states}
    record_levels(
        app.source,
        app.ledger,
        app.level_cache,
        coins=tuple(state.asset.name for state in states),
        hour_candles=hours,
        books=books,
        clusters=app.clusters,
        now_ms=now_ms,
        ts=ts,
        levels_cfg=app.cfg.levels,
        version=app.cfg.config_version,
        config_hash=app.cfg.config_hash,
        atr_period=app.cfg.atr_period,
        taker_rate=app.cfg.taker_rate,
        markets={
            state.asset.name: (state.asset.funding, state.asset.open_interest) for state in states
        },
        liquidations=app.liq_families,
    )


def _free_slot(
    app: App,
    book: Book,
    state: CoinState,
    side: int,
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
    by_name: dict[str, CoinState],
) -> bool:
    """Close one stale or flat position when a new signal needs the slot."""
    hold_ms = app.cfg.max_hold_hours * 3_600_000
    trends = {name: coin_state.view.trend for name, coin_state in by_name.items()}
    chosen = choose_release(
        book.positions,
        trends,
        now_ms,
        side,
        max_open=app.cfg.max_open_positions,
        max_per_side=app.cfg.max_per_side,
        max_hold_ms=hold_ms,
        replace_flat=app.cfg.replace_flat,
        allow_same_side_replace=book.allow_same_side_replace,
    )
    if chosen is None:
        return False
    coin, reason = chosen
    held = by_name.get(coin)
    pos = book.positions.get(coin)
    if held is None or pos is None or not held.book_ok:
        return False
    if not _replacement_fits(app, book, state, side, pos, held.asset.mark, marks):
        return False
    _close(app, book, held, pos, reason, now_ms, ts, force=True)
    return coin not in book.positions


def _replacement_fits(
    app: App,
    book: Book,
    state: CoinState,
    side: int,
    leaving: Position,
    exit_mark: Decimal,
    marks: dict[str, Decimal],
) -> bool:
    """True when the new order still sizes after the freed margin comes back.

    Closing a winner and then failing the new order would donate the slot.
    The estimate ignores favorable exit slippage so a thin book does not look richer.
    """
    if not state.book_ok or state.view.atr is None:
        return False
    price_pnl = Decimal(leaving.side) * (exit_mark - leaving.entry) * leaving.qty
    fee = abs(exit_mark * leaving.qty) * app.cfg.taker_rate
    credit = leaving.isolated_margin + price_pnl - fee
    if credit < 0:
        credit = ZERO
    plan, _why = plan_entry(
        side=side,
        equity=book_equity(book, marks),
        cash=book.cash + credit,
        atr_value=state.view.atr,
        tiers=state.asset.tiers,
        leverage=book.leverage,
        sz_decimals=state.asset.sz_decimals,
        levels=state.asks if side == 1 else state.bids,
        cfg=app.cfg,
        stop_atr_multiple=book.stop_multiple,
    )
    return plan is not None


def _entry_blocked(app: App, book: Book, coin: str, side: int) -> str:
    if not book.entries_enabled:
        return "retired"
    if book.halt_reason:
        return "halt:" + book.halt_reason
    if coin in book.positions:
        return "already_open"
    return slot_block_reason(
        book.positions,
        side,
        app.cfg.max_open_positions,
        app.cfg.max_per_side,
    )


def _position_values(leverage: int | str, pos: Position) -> tuple[object, ...]:
    return (
        leverage,
        pos.coin,
        "long" if pos.side == 1 else "short",
        s(pos.qty),
        s(pos.entry),
        s(pos.stop),
        s(pos.liq),
        pos.leverage,
        s(pos.isolated_margin),
        s(pos.initial_margin),
        s(pos.fees),
        s(pos.funding),
        pos.opened_ts,
        pos.opened_ms,
        "",
        "open",
        "",
        "0",
        pos.last_funding_hour,
        pos.config_version,
        pos.config_hash,
    )


def _trade(
    app: App,
    leverage: int | str,
    coin: str,
    side_name: str,
    action: str,
    walked: object,
    fee: Decimal,
    reason: str,
    realized: Decimal,
    ts: str,
    now_ms: int,
    liquidity: str = "",
) -> None:
    app.ledger.insert_trade(
        (
            ts,
            now_ms,
            app.cfg.config_version,
            app.cfg.config_hash,
            leverage,
            coin,
            side_name,
            action,
            s(walked.qty),
            s(walked.vwap),
            s(fee),
            s(walked.notional),
            reason,
            s(realized),
        ),
        liquidity=liquidity,
    )


def _action(
    app: App,
    leverage: int | str,
    coin: str,
    action: str,
    reason: str,
    ts: str,
    now_ms: int,
) -> None:
    app.ledger.insert_action(
        (
            ts,
            now_ms,
            app.cfg.config_version,
            app.cfg.config_hash,
            leverage,
            coin,
            action,
            reason,
        )
    )
    if action == "skip":
        log.info("variant=%s coin=%s action=skip reason=%s", leverage, coin, reason)


def _save_books(app: App) -> None:
    for book in each_book(app):
        app.ledger.save_variant(
            (
                book.variant_key(),
                s(book.cash),
                s(book.realized),
                book.day_key,
                s(book.day_start_equity),
                book.halt_reason,
                app.cfg.config_version,
                app.cfg.config_hash,
            )
        )


def _snapshots(
    app: App,
    states: list[CoinState],
    now_ms: int,
    ts: str,
    marks: dict[str, Decimal],
) -> None:
    for state in states:
        app.ledger.insert_tick(
            (
                ts,
                now_ms,
                app.cfg.config_version,
                app.cfg.config_hash,
                state.asset.name,
                s(state.asset.mark),
            )
        )
        app.ledger.upsert_mark(state.asset.name, s(state.asset.mark), ts, now_ms)
    for book in each_book(app):
        equity = book_equity(book, marks)
        unreal = book_unrealized(book, marks)
        app.ledger.insert_equity(
            (
                ts,
                now_ms,
                app.cfg.config_version,
                app.cfg.config_hash,
                book.variant_key(),
                s(equity),
                s(book.cash),
                s(book.realized),
                s(unreal),
                book.halt_reason,
            )
        )


def _remember(app: App, states: list[CoinState]) -> None:
    for state in states:
        app.prev_oi[state.asset.name] = state.asset.open_interest
        app.ledger.meta_set("oi:" + state.asset.name, s(state.asset.open_interest))
    app.ledger.meta_set("freeze_until_ms", str(app.freeze_until_ms))


def _freeze_state(app: App, now_ms: int) -> bool:
    if not app.cfg.freeze_enabled:
        return False
    # Poll even while a freeze is already active so the tape keeps liquidation rows.
    total, failed = _liquidation_total(app, now_ms)
    families = len(app.cfg.freeze_families)
    log.info("liquidation_notional_usd=%s families_down=%s", s(total), failed)
    if now_ms < app.freeze_until_ms:
        log.info("liq_freeze active until_ms=%s", app.freeze_until_ms)
        return True
    if families and failed == families:
        log.warning("liquidation feed down; missing prints are not treated as a wave")
        return False
    if total < app.cfg.freeze_notional_usd:
        return False
    app.freeze_until_ms = now_ms + app.cfg.freeze_minutes * 60_000
    log.warning("liq_freeze engaged notional=%s until_ms=%s", s(total), app.freeze_until_ms)
    return True


def _liquidation_total(app: App, now_ms: int) -> tuple[Decimal, int]:
    total = ZERO
    failed = 0
    app.liq_families = {}
    window_ms = app.cfg.freeze_window_minutes * 60_000
    for family in app.cfg.freeze_families:
        try:
            payload = app.source.get_json(okx_url(family))
        except DataError:
            failed += 1
            continue
        _cache_contracts(app, inst_ids(payload))
        notional, prints = liquidation_notional(payload, now_ms, window_ms, app.contract_specs)
        app.liq_families[family] = (notional, prints)
        total += notional
    return total, failed


def _cache_contracts(app: App, ids: tuple[str, ...]) -> None:
    for inst_id in ids:
        if inst_id in app.contract_specs:
            continue
        try:
            payload = app.source.get_json(instruments_url(inst_id))
        except DataError:
            log.warning("liquidation spec unavailable inst=%s", inst_id)
            continue
        spec = parse_contract(payload)
        if spec is None:
            log.warning("liquidation spec unreadable inst=%s", inst_id)
            continue
        app.contract_specs[inst_id] = spec


def _poll_whales(app: App, states: list[CoinState], now_ms: int, ts: str) -> None:
    app.clusters = {}
    if not app.cfg.whales_enabled:
        return
    _ensure_whale_queue(app, now_ms)
    for address in next_poll(app.whales, app.cfg.whale_poll_per_cycle):
        _poll_one(app, address)
    marks = {state.asset.name: state.asset.mark for state in states}
    if not app.whales.watched:
        log.info(
            "whale_watch source=%s queued=%s watched=0",
            app.whales.source,
            len(app.whales.queue),
        )
        return
    for feature in features_for(app.whales, app.cfg.universe, marks):
        cluster = s(feature.cluster_px) if feature.cluster_px is not None else ""
        app.clusters[feature.coin] = feature.cluster_px
        mark = marks.get(feature.coin, ZERO)
        log.info(
            "whale_feature coin=%s net=%s change=%s cluster=%s cluster_notional=%s n_accounts=%s",
            feature.coin,
            s(feature.net_notional),
            s(feature.net_change),
            cluster or "none",
            s(feature.cluster_notional),
            feature.n_accounts,
        )
        app.ledger.insert_whale(
            (
                ts,
                now_ms,
                app.cfg.config_version,
                app.cfg.config_hash,
                feature.coin,
                s(feature.net_notional),
                s(feature.net_change),
                cluster,
                s(feature.cluster_notional),
                feature.n_accounts,
                s(mark),
            )
        )
    log.info(
        "whale_watch source=%s queued=%s watched=%s",
        app.whales.source,
        len(app.whales.queue),
        len(app.whales.watched),
    )


def _ensure_whale_queue(app: App, now_ms: int) -> None:
    if _queue_fresh(app, now_ms):
        return
    rows, source = _leaderboard_rows(app, now_ms)
    app.whales.queue = candidate_addresses(
        rows,
        load_seed(app.cfg.whale_seed_file),
        min_account=app.cfg.whale_min_account_usd,
        max_account=app.cfg.whale_max_account_usd,
        scan_cap=app.cfg.whale_scan_cap,
    )
    app.whales.loaded_ms = now_ms
    app.whales.source = source
    log.info("whale candidates=%s source=%s", len(app.whales.queue), source)


def _queue_fresh(app: App, now_ms: int) -> bool:
    if not app.whales.queue:
        return False
    age = now_ms - app.whales.loaded_ms
    if app.whales.source == "leaderboard":
        return age < app.cfg.leaderboard_ttl_seconds * 1000
    if app.whales.source == "cache":
        return age < 600_000
    return age < 60_000


def _leaderboard_rows(app: App, now_ms: int) -> tuple[list[dict[str, object]], str]:
    cache = app.ledger.path.parent / "leaderboard.json"
    try:
        payload = app.source.get_json(LEADERBOARD_URL)
        rows = parse_leaderboard(payload)
    except DataError:
        return _cached_leaderboard(cache)
    cache.write_text(json.dumps({"fetched_ms": now_ms, "rows": rows}), encoding="utf-8")
    app.ledger.meta_set("leaderboard_fetched_ms", str(now_ms))
    return rows, "leaderboard"


def _cached_leaderboard(cache: Path) -> tuple[list[dict[str, object]], str]:
    if not cache.is_file():
        log.warning("leaderboard unavailable; seed list only")
        return [], "seed"
    try:
        blob = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("leaderboard cache unreadable; seed list only")
        return [], "seed"
    rows = blob.get("rows") if isinstance(blob, dict) else None
    if not isinstance(rows, list):
        return [], "seed"
    log.warning("leaderboard unavailable; using cached snapshot")
    return [row for row in rows if isinstance(row, dict)], "cache"


def _poll_one(app: App, address: str) -> None:
    try:
        payload = app.source.info({"type": "clearinghouseState", "user": address})
        rows = parse_clearinghouse(payload)
    except DataError:
        log.warning("whale poll failed")
        return
    replace_address(app.whales, address, positions_from_rows(rows, app.cfg.whale_min_position_usd))
