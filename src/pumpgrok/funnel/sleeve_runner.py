"""Additive sleeves on the shared tape. S0 allocation is not called from here."""

from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal
from typing import Protocol

from pumpgrok.funnel.config import FunnelConfig, Sleeve
from pumpgrok.funnel.cycle import open_position, unrealized_pnl
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Judgement, Mark, Position, TokenFacts
from pumpgrok.funnel.phase2 import ct_gate_allows, smart_tiebreak, x_search_status
from pumpgrok.funnel.pullback import classify_pullback
from pumpgrok.funnel.shadow_judge import ShadowAnswer, current_shadow
from pumpgrok.funnel.signals import SignalSource
from pumpgrok.funnel.sleeves import loss_limit_hit
from pumpgrok.funnel.snapshots import dump_facts, load_facts

__all__ = ["advance_sleeves", "note_sleeve_book"]

log = logging.getLogger("pumpgrok.funnel.sleeves")


class _MarkFeed(Protocol):
    """The mark call the sleeve pass needs. The session feed satisfies it."""

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None: ...


async def advance_sleeves(
    feed: _MarkFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    judgements: list[Judgement],
    positions: list[Position],
    *,
    ts: str,
    now_ms: int,
    kill: bool,
    signal: SignalSource,
    pool_halted: bool = False,
) -> None:
    """Open S1/S2 books and log S3. Disabled S4/S5 do not trade.

    A sleeve's own realized day, or a halted baseline day, blocks new entries.
    Watches already armed stay armed. Exits are not decided here.
    """
    day = ts[:10]
    try:
        for sleeve in cfg.sleeves:
            _one_sleeve(
                ledger,
                cfg,
                sleeve,
                judgements,
                positions,
                ts=ts,
                now_ms=now_ms,
                kill=kill,
                signal=signal,
                day=day,
                pool_halted=pool_halted,
            )
        if not kill:
            await _mark_watches(
                feed,
                ledger,
                cfg,
                positions,
                ts=ts,
                now_ms=now_ms,
                day=day,
                pool_halted=pool_halted,
            )
    except Exception as exc:
        log.info("sleeve pass skipped error=%s", type(exc).__name__)


def _one_sleeve(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    judgements: list[Judgement],
    positions: list[Position],
    *,
    ts: str,
    now_ms: int,
    kill: bool,
    signal: SignalSource,
    day: str,
    pool_halted: bool,
) -> None:
    if sleeve.entry == "shadow" and sleeve.enabled:
        _log_features(ledger, cfg, sleeve, judgements, signal, ts=ts, now_ms=now_ms)
    if kill or not sleeve.enabled:
        return
    own_halt = note_sleeve_book(ledger, cfg, sleeve, positions, day)
    if own_halt or pool_halted:
        return
    if sleeve.entry == "immediate":
        _open_passed(ledger, cfg, sleeve, judgements, positions, ts=ts, now_ms=now_ms)
    elif sleeve.entry == "pullback":
        _arm_watches(ledger, sleeve, judgements, positions, now_ms)
    elif sleeve.entry == "ct_gated":
        _arm_gated(
            ledger,
            cfg,
            sleeve,
            judgements,
            positions,
            signal=signal,
            now_ms=now_ms,
        )
    elif sleeve.entry == "smart_tiebreak":
        _open_tiebreak(ledger, cfg, sleeve, judgements, positions, ts=ts, now_ms=now_ms)


def _open_passed(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    judgements: list[Judgement],
    positions: list[Position],
    *,
    ts: str,
    now_ms: int,
) -> None:
    ranked = sorted(
        (item for item in judgements if item.passed),
        key=lambda item: (-(item.weight or Decimal(0)), item.facts.mint),
    )
    for item in ranked:
        if not _room(cfg, positions, sleeve.config_version, item.facts.mint):
            continue
        _open(ledger, cfg, sleeve, item.facts, positions, ts=ts, now_ms=now_ms)


def _arm_watches(
    ledger: Ledger,
    sleeve: Sleeve,
    judgements: list[Judgement],
    positions: list[Position],
    now_ms: int,
) -> None:
    for item in judgements:
        if not item.passed or _held(positions, sleeve.config_version, item.facts.mint):
            continue
        if ledger.watch_exists(item.facts.mint, sleeve.config_version):
            continue
        price = item.facts.price_usd
        liquidity = item.facts.liquidity_usd
        if price is None or liquidity is None or price <= 0:
            continue
        ledger.add_watch(
            mint=item.facts.mint,
            config_version=sleeve.config_version,
            started_ms=now_ms,
            high=price,
            liquidity=liquidity,
            snapshot=dump_facts(item.facts),
        )


def _arm_gated(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    judgements: list[Judgement],
    positions: list[Position],
    *,
    signal: SignalSource,
    now_ms: int,
) -> None:
    if x_search_status(enabled=True) != "ready_not_sent":
        return
    allowed = [
        item
        for item in judgements
        if item.passed
        and ct_gate_allows(
            enabled=True,
            caller_count=_caller_count(signal, item.facts.mint),
            judge_take=_take(item.facts.mint),
            cutoff=sleeve.judge_take_cutoff,
            breadth_min=sleeve.ct_breadth_min,
        )
    ]
    _arm_watches(ledger, sleeve, allowed, positions, now_ms)
    del cfg


def _open_tiebreak(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    judgements: list[Judgement],
    positions: list[Position],
    *,
    ts: str,
    now_ms: int,
) -> None:
    means = tuple(item[4] for item in ledger.signal_caller_stats())
    delta = smart_tiebreak(means, enabled=True, cap=cfg.smart_weight_cap)
    if delta <= 0:
        return
    ledger.add_note(ts, f"s5_tiebreak {delta}")
    _open_passed(ledger, cfg, sleeve, judgements, positions, ts=ts, now_ms=now_ms)


async def _mark_watches(
    feed: _MarkFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    positions: list[Position],
    *,
    ts: str,
    now_ms: int,
    day: str,
    pool_halted: bool,
) -> None:
    for sleeve in cfg.sleeves:
        if not sleeve.enabled or sleeve.entry not in {"pullback", "ct_gated"}:
            continue
        if pool_halted or _halted(ledger, cfg, sleeve.config_version, positions, day):
            continue
        for row in ledger.watching(sleeve.config_version):
            await _one_watch(
                feed,
                ledger,
                cfg,
                sleeve,
                row,
                positions=positions,
                ts=ts,
                now_ms=now_ms,
            )


async def _one_watch(
    feed: _MarkFeed,
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    row: object,
    *,
    positions: list[Position],
    ts: str,
    now_ms: int,
) -> None:
    record = _row_map(row)
    mark = await feed.mark(str(record["mint"]), want_creator=False)
    price = mark.price_usd if mark is not None else None
    liquidity = mark.liquidity_usd if mark is not None else None
    view = classify_pullback(
        high=_decimal(record["high_price"]),
        price=price,
        liquidity_at_high=_decimal(record["liquidity_at_high"]),
        liquidity=liquidity,
        started_ms=_as_int(record["started_ms"]),
        now_ms=now_ms,
        window_s=sleeve.pullback_window_seconds,
        low=sleeve.pullback_min,
        high_band=sleeve.pullback_max,
    )
    if view.action == "enter" and price is not None and liquidity is not None:
        _enter_watch(
            ledger,
            cfg,
            sleeve,
            record,
            positions,
            price=price,
            liquidity=liquidity,
            ts=ts,
            now_ms=now_ms,
        )
        return
    status = "watching" if view.action == "watch" else "expired"
    ledger.update_watch(
        _as_int(record["id"]),
        status=status,
        high=view.high,
        liquidity_at_high=view.liquidity_at_high,
        last_price=price or _decimal(record["last_price"]),
        last_liquidity=liquidity or Decimal(0),
        reason=view.reason,
        now_ms=now_ms,
    )


def _enter_watch(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    record: dict[str, object],
    positions: list[Position],
    *,
    price: Decimal,
    liquidity: Decimal,
    ts: str,
    now_ms: int,
) -> None:
    facts = load_facts(str(record["snapshot_json"]), price=price, liquidity=liquidity)
    opened = facts is not None and _room(cfg, positions, sleeve.config_version, facts.mint)
    if opened and facts is not None:
        _open(ledger, cfg, sleeve, facts, positions, ts=ts, now_ms=now_ms)
    ledger.update_watch(
        _as_int(record["id"]),
        status="entered" if opened else "expired",
        high=price,
        liquidity_at_high=liquidity,
        last_price=price,
        last_liquidity=liquidity,
        reason="pullback" if opened else "no_room",
        now_ms=now_ms,
    )


def _open(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    facts: TokenFacts,
    positions: list[Position],
    *,
    ts: str,
    now_ms: int,
) -> None:
    sleeve_cfg = replace(cfg, config_version=sleeve.config_version)
    pos, trade = open_position(
        facts,
        sleeve_cfg,
        position_id=ledger.next_position_id(),
        ts=ts,
        epoch_ms=now_ms,
    )
    ledger.save_position(pos)
    ledger.add_trade(trade, config_version=sleeve.config_version)
    positions.append(pos)


def _log_features(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    judgements: list[Judgement],
    signal: SignalSource,
    *,
    ts: str,
    now_ms: int,
) -> None:
    del cfg
    for item in judgements:
        answer = _shadow(item) if item.passed else None
        view = answer.view if answer is not None else None
        if view is not None:
            ledger.add_judge(
                mint=item.facts.mint,
                ts=ts,
                epoch_ms=now_ms,
                organic=view.organic,
                late=view.late,
                exit_risk=view.exit_risk,
                take=view.take,
                config_version=sleeve.config_version,
            )
        ledger.add_ct_feature(
            mint=item.facts.mint,
            ts=ts,
            epoch_ms=now_ms,
            config_version=sleeve.config_version,
            caller_hits=_caller_hits(signal, item.facts.mint),
            social_text=item.facts.social_text,
            judge_take="" if view is None else str(view.take),
            judge_organic="" if view is None else str(view.organic),
            judge_late="" if view is None else str(view.late),
            judge_exit_risk="" if view is None else str(view.exit_risk),
            narrative="" if answer is None else answer.narrative,
        )


def _shadow(item: Judgement) -> ShadowAnswer | None:
    router = current_shadow()
    assess = getattr(router, "assess", None)
    if not callable(assess):
        return None
    text = f"symbol={item.facts.symbol} social={item.facts.social_text}"
    found = assess(item.facts.mint, text)
    if isinstance(found, ShadowAnswer):
        return found
    return None


def _take(mint: str) -> Decimal | None:
    del mint
    return None


def _caller_count(signal: SignalSource, mint: str) -> int:
    method = getattr(signal, "caller_count", None)
    if not callable(method):
        return 0
    found = method(mint)
    return found if isinstance(found, int) else 0


def _caller_hits(signal: SignalSource, mint: str) -> str:
    method = getattr(signal, "caller_names", None)
    if not callable(method):
        return ""
    found = method(mint)
    if not isinstance(found, tuple):
        return ""
    return " ".join(str(name) for name in found)[:200]


def note_sleeve_book(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    positions: list[Position],
    day: str,
) -> bool:
    """Store this sleeve's day pnl and whether its own book is halted.

    Does not open a position. A halted baseline day is not written here.
    """
    halted = _halted(ledger, cfg, sleeve.config_version, positions, day)
    _save_book(ledger, cfg, sleeve, positions, day, halted=halted)
    return halted


def _halted(
    ledger: Ledger,
    cfg: FunnelConfig,
    version: str,
    positions: list[Position],
    day: str,
) -> bool:
    """Sleeve day halt. A trip latches until the next UTC day.

    Realized loss past the cap stays tripped on its own. Unrealized loss can
    trip it too, and a later recovery the same day does not clear the row.
    """
    if ledger.day_halt_latched(version, day):
        return True
    realized = ledger.realized_for(day, version)
    if loss_limit_hit(realized, cfg):
        return True
    unrealized = sum(
        (unrealized_pnl(pos, cfg) for pos in positions if pos.config_version == version),
        start=Decimal(0),
    )
    return loss_limit_hit(realized + unrealized, cfg)


def _save_book(
    ledger: Ledger,
    cfg: FunnelConfig,
    sleeve: Sleeve,
    positions: list[Position],
    day: str,
    *,
    halted: bool,
) -> None:
    ledger.save_sleeve_book(
        config_version=sleeve.config_version,
        sleeve_id=sleeve.sleeve_id,
        equity=cfg.paper_equity_usd,
        realized=ledger.realized_version(sleeve.config_version),
        day=day,
        day_pnl=ledger.realized_for(day, sleeve.config_version),
        halted=halted,
    )
    del positions


def _room(cfg: FunnelConfig, positions: list[Position], version: str, mint: str) -> bool:
    if _held(positions, version, mint):
        return False
    held = [pos for pos in positions if pos.config_version == version]
    if len(held) >= cfg.max_open_positions:
        return False
    deployed = sum((pos.cost_usd_remaining for pos in held), start=Decimal(0))
    return deployed + cfg.ticket_usd <= cfg.paper_equity_usd


def _held(positions: list[Position], version: str, mint: str) -> bool:
    return any(pos.config_version == version and pos.mint == mint for pos in positions)


def _as_int(value: object) -> int:
    return int(str(value))


def _decimal(value: object) -> Decimal:
    text = str(value)
    if not text:
        return Decimal(0)
    return Decimal(text)


def _row_map(row: object) -> dict[str, object]:
    keys = (
        "id",
        "mint",
        "started_ms",
        "high_price",
        "liquidity_at_high",
        "last_price",
        "snapshot_json",
    )
    return {key: row[key] for key in keys}  # type: ignore[index]
