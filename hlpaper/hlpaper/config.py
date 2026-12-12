"""YAML settings. Decimals are quoted strings so YAML does not emit floats."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml

from .decimals import d
from .levels.hold import ORDERS_BASELINE_VERSION, hold_class, parse_duration
from .macro import MacroEvent, digest_rows, load_calendar


@dataclass(frozen=True)
class LevelSettings:
    """Feature layer. Stop and into-level checks stay off on the baseline version."""

    levels_version: str
    place_stop_beyond: bool
    block_into_level: bool
    into_level_atr: Decimal
    touch_lookback_bars: int
    confluence_pct: Decimal
    estimated_hold: str
    estimated_hold_seconds: int
    scalp_max_seconds: int
    hold_class_name: str
    lookahead_bars: int
    tap_atr: Decimal
    bounce_atr: Decimal
    break_atr: Decimal
    swing_wing: int
    slope_bars: int
    round_neighbors: int
    volume_quantile: Decimal
    wall_multiple: Decimal
    stop_buffer_atr: Decimal
    history_bars: int
    candle_budget: int
    thin_n: int
    scalp_weights: dict[str, Decimal]
    swing_weights: dict[str, Decimal]


@dataclass(frozen=True)
class Settings:
    config_version: str
    config_hash: str
    starting_equity: Decimal
    loop_seconds: int
    request_gap_seconds: Decimal
    info_timeout_seconds: Decimal
    universe: tuple[str, ...]
    leverages: tuple[int, ...]
    taker_rate: Decimal
    fee_source: str
    risk_per_trade: Decimal
    max_open_positions: int
    max_per_side: int
    max_hold_hours: int
    replace_flat: bool
    trail_atr_multiple: Decimal
    trail_arm_atr: Decimal
    daily_loss_halt_pct: Decimal
    atr_period: int
    stop_atr_multiple: Decimal
    liq_distance_multiple: Decimal
    max_slippage_bps: Decimal
    min_fill_ratio: Decimal
    ema_fast: int
    ema_slow: int
    candle_interval: str
    range_days: int
    range_block_fraction: Decimal
    quiet_volume_ratio: Decimal
    funding_extreme_hourly: Decimal
    oi_rise_fraction: Decimal
    freeze_enabled: bool
    freeze_window_minutes: int
    freeze_minutes: int
    freeze_notional_usd: Decimal
    freeze_families: tuple[str, ...]
    whales_enabled: bool
    whale_count: int
    whale_poll_per_cycle: int
    whale_scan_cap: int
    whale_min_account_usd: Decimal
    whale_max_account_usd: Decimal
    whale_min_position_usd: Decimal
    whale_forward_hours: int
    whale_thin_n: int
    whale_flat_notional_usd: Decimal
    whale_seed_file: str
    leaderboard_ttl_seconds: int
    promotion_min_days: int
    promotion_min_trades: int
    promotion_max_drawdown: Decimal
    levels: LevelSettings
    macro_events: tuple[MacroEvent, ...]
    wide_stop_atr: Decimal
    wide_leverage: int
    wide_trail_atr: Decimal
    wide_trail_arm: Decimal
    confirm_leverage: int
    confirm_trail_atr: Decimal
    confirm_trail_arm: Decimal
    maker_rate: Decimal
    xsmom_leverage: int
    xsmom_lookback_days: int
    xsmom_min_bars: int
    xsmom_rebalance_hours: int
    xsmom_top_k: int
    xsmom_bottom_k: int
    xsmom_side_fraction: Decimal
    maker_leverage: int
    maker_timeout_cycles: int
    maker_timeout_taker: bool
    maker_allow_same_side_replace: bool


def load_settings(path: Path) -> Settings:
    text = path.read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ValueError("config must be a mapping")
    if "mode" in raw or "enable_live" in raw:
        raise ValueError("config cannot set a trading mode; this process is paper-only")
    events = _load_macro(raw, path)
    digest = _trading_digest(raw, events)
    cfg = _build(raw, digest, path, events)
    _validate(cfg)
    return cfg


def _seq(raw: dict[str, object], key: str) -> list[object]:
    value = raw[key]
    if not isinstance(value, list) or not value:
        raise ValueError(f"{key} must be a non-empty list")
    return value


def _map(raw: dict[str, object], key: str) -> dict[str, object]:
    value = raw[key]
    if not isinstance(value, dict):
        raise ValueError(f"{key} must be a mapping")
    return value


def _load_macro(raw: dict[str, object], path: Path) -> tuple[MacroEvent, ...]:
    block = raw.get("macro_freeze")
    if not isinstance(block, dict):
        raise ValueError("macro_freeze must be a mapping")
    name = block.get("calendar")
    if not isinstance(name, str) or not name:
        raise ValueError("macro_freeze.calendar must be a file name")
    calendar = path.parent / name
    if not calendar.is_file():
        raise ValueError(f"macro calendar missing: {name}")
    return load_calendar(calendar)


def _build(
    raw: dict[str, object],
    digest: str,
    path: Path,
    events: tuple[MacroEvent, ...],
) -> Settings:
    fees = _map(raw, "fees")
    risk = _map(raw, "risk")
    regime = _map(raw, "regime")
    crowd = _map(raw, "crowding")
    freeze = _map(raw, "liquidation_freeze")
    whales = _map(raw, "whales")
    promo = _map(raw, "promotion")
    research = _map(raw, "research_books")
    cross, maker = _books(raw)
    interval = str(regime["candle_interval"])
    if interval != "1h":
        raise ValueError("candle_interval must be 1h")
    seed = str(whales["seed_file"])
    seed_path = str((path.parent / seed).resolve())
    return Settings(
        config_version=str(raw["config_version"]),
        config_hash=digest,
        starting_equity=d(raw["starting_equity_usd"]),
        loop_seconds=int(str(raw["loop_seconds"])),
        request_gap_seconds=d(raw["request_gap_seconds"]),
        info_timeout_seconds=d(raw["info_timeout_seconds"]),
        universe=tuple(str(item) for item in _seq(raw, "universe")),
        leverages=tuple(int(str(item)) for item in _seq(raw, "leverage_variants")),
        taker_rate=d(fees["taker_rate"]),
        fee_source=str(fees["source"]),
        maker_rate=d(fees["maker_rate"]),
        risk_per_trade=d(risk["risk_per_trade"]),
        max_open_positions=int(str(risk["max_open_positions"])),
        max_per_side=int(str(risk["max_per_side"])),
        max_hold_hours=int(str(risk["max_hold_hours"])),
        replace_flat=bool(risk["replace_flat"]),
        trail_atr_multiple=d(risk["trail_atr_multiple"]),
        trail_arm_atr=d(risk["trail_arm_atr"]),
        daily_loss_halt_pct=d(risk["daily_loss_halt_pct"]),
        atr_period=int(str(risk["atr_period"])),
        stop_atr_multiple=d(risk["stop_atr_multiple"]),
        liq_distance_multiple=d(risk["liq_distance_multiple"]),
        max_slippage_bps=d(risk["max_slippage_bps"]),
        min_fill_ratio=d(risk["min_fill_ratio"]),
        ema_fast=int(str(regime["ema_fast"])),
        ema_slow=int(str(regime["ema_slow"])),
        candle_interval=interval,
        range_days=int(str(regime["range_days"])),
        range_block_fraction=d(regime["range_block_fraction"]),
        quiet_volume_ratio=d(regime["quiet_volume_ratio"]),
        funding_extreme_hourly=d(crowd["funding_extreme_hourly"]),
        oi_rise_fraction=d(crowd["oi_rise_fraction"]),
        freeze_enabled=bool(freeze["enabled"]),
        freeze_window_minutes=int(str(freeze["window_minutes"])),
        freeze_minutes=int(str(freeze["freeze_minutes"])),
        freeze_notional_usd=d(freeze["notional_usd"]),
        freeze_families=tuple(str(item) for item in _seq(freeze, "families")),
        whales_enabled=bool(whales["enabled"]),
        whale_count=int(str(whales["count"])),
        whale_poll_per_cycle=int(str(whales["poll_per_cycle"])),
        whale_scan_cap=int(str(whales["scan_cap"])),
        whale_min_account_usd=d(whales["min_account_usd"]),
        whale_max_account_usd=d(whales["max_account_usd"]),
        whale_min_position_usd=d(whales["min_position_usd"]),
        whale_forward_hours=int(str(whales["forward_hours"])),
        whale_thin_n=int(str(whales["thin_n"])),
        whale_flat_notional_usd=d(whales["flat_notional_usd"]),
        whale_seed_file=seed_path,
        leaderboard_ttl_seconds=int(str(whales["leaderboard_ttl_seconds"])),
        promotion_min_days=int(str(promo["min_days"])),
        promotion_min_trades=int(str(promo["min_closed_trades"])),
        promotion_max_drawdown=d(promo["max_drawdown_fraction_of_start"]),
        levels=_level_settings(raw),
        macro_events=events,
        wide_stop_atr=d(research["wide_stop_atr_multiple"]),
        wide_leverage=int(str(research["wide_leverage"])),
        wide_trail_atr=d(research["wide_trail_atr_multiple"]),
        wide_trail_arm=d(research["wide_trail_arm_atr"]),
        confirm_leverage=int(str(research["confirm_leverage"])),
        confirm_trail_atr=d(research["confirm_trail_atr_multiple"]),
        confirm_trail_arm=d(research["confirm_trail_arm_atr"]),
        xsmom_leverage=cross[0],
        xsmom_lookback_days=cross[1],
        xsmom_min_bars=cross[2],
        xsmom_rebalance_hours=cross[3],
        xsmom_top_k=cross[4],
        xsmom_bottom_k=cross[5],
        xsmom_side_fraction=cross[6],
        maker_leverage=maker[0],
        maker_timeout_cycles=maker[1],
        maker_timeout_taker=maker[2],
        maker_allow_same_side_replace=maker[3],
    )


def _trading_digest(raw: dict[str, object], events: tuple[MacroEvent, ...]) -> str:
    """Hash order-affecting config. Include levels only when they move stops."""
    levels = raw.get("levels")
    use_orders = isinstance(levels, dict) and (
        bool(levels.get("place_stop_beyond")) or bool(levels.get("block_into_level"))
    )
    body = dict(raw)
    if not use_orders:
        body.pop("levels", None)
    body["macro_events_utc"] = digest_rows(events)
    payload = json.dumps(body, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _weight_map(block: dict[str, object], name: str) -> dict[str, Decimal]:
    raw = block.get(name)
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"levels.{name} must be a mapping")
    return {str(key): d(value) for key, value in raw.items()}


def _level_settings(raw: dict[str, object]) -> LevelSettings:
    block = raw.get("levels")
    if not isinstance(block, dict):
        raise ValueError("levels must be a mapping")
    place_stop = bool(block.get("place_stop_beyond"))
    block_into = bool(block.get("block_into_level"))
    if (place_stop or block_into) and str(raw.get("config_version")) == ORDERS_BASELINE_VERSION:
        raise ValueError("level risk flags change orders; bump config_version")
    hold_seconds = parse_duration(str(block["estimated_hold"]))
    scalp_seconds = parse_duration(str(block["scalp_max_hold"]))
    return LevelSettings(
        levels_version=str(block["levels_version"]),
        place_stop_beyond=place_stop,
        block_into_level=block_into,
        into_level_atr=d(block.get("into_level_atr", "0.25")),
        touch_lookback_bars=int(str(block.get("touch_lookback_bars", 20))),
        confluence_pct=d(block.get("confluence_pct", "0.003")),
        estimated_hold=str(block["estimated_hold"]),
        estimated_hold_seconds=hold_seconds,
        scalp_max_seconds=scalp_seconds,
        hold_class_name=hold_class(hold_seconds, scalp_seconds),
        lookahead_bars=int(str(block["lookahead_bars"])),
        tap_atr=d(block["tap_atr"]),
        bounce_atr=d(block["bounce_atr"]),
        break_atr=d(block["break_atr"]),
        swing_wing=int(str(block["swing_wing"])),
        slope_bars=int(str(block["slope_bars"])),
        round_neighbors=int(str(block["round_neighbors"])),
        volume_quantile=d(block["volume_quantile"]),
        wall_multiple=d(block["wall_multiple"]),
        stop_buffer_atr=d(block["stop_buffer_atr"]),
        history_bars=int(str(block["history_bars"])),
        candle_budget=int(str(block["candle_budget"])),
        thin_n=int(str(block["thin_n"])),
        scalp_weights=_weight_map(block, "scalp_weights"),
        swing_weights=_weight_map(block, "swing_weights"),
    )


def _books(
    raw: dict[str, object],
) -> tuple[tuple[int, int, int, int, int, int, Decimal], tuple[int, int, bool, bool]]:
    cross = _map(raw, "xsmom")
    maker = _map(raw, "maker_3x")
    action = str(maker["timeout_action"])
    if action not in ("taker", "cancel"):
        raise ValueError("maker_3x.timeout_action must be taker or cancel")
    return (
        (
            int(str(cross["leverage"])),
            int(str(cross["lookback_days"])),
            int(str(cross["min_bars"])),
            int(str(cross["rebalance_hours"])),
            int(str(cross["top_k"])),
            int(str(cross["bottom_k"])),
            d(cross["side_notional_fraction"]),
        ),
        (
            int(str(maker["leverage"])),
            int(str(maker["timeout_cycles"])),
            action == "taker",
            bool(maker["allow_same_side_replace"]),
        ),
    )


def _validate(cfg: Settings) -> None:
    if not cfg.config_version.strip():
        raise ValueError("config_version is empty")
    if cfg.starting_equity <= 0:
        raise ValueError("starting equity must be positive")
    if cfg.loop_seconds < 5:
        raise ValueError("loop_seconds must be at least 5")
    if any(lev < 1 for lev in cfg.leverages) or len(set(cfg.leverages)) != len(cfg.leverages):
        raise ValueError("leverage_variants must be unique integers >= 1")
    if not (Decimal(0) <= cfg.taker_rate < Decimal(1)):
        raise ValueError("taker fee must be in [0, 1)")
    if not (Decimal(0) < cfg.risk_per_trade < Decimal(1)):
        raise ValueError("risk_per_trade must be in (0, 1)")
    if cfg.max_open_positions < 1:
        raise ValueError("max_open_positions must be at least 1")
    if cfg.max_per_side < 0:
        raise ValueError("max_per_side must be >= 0")
    if cfg.max_hold_hours < 0:
        raise ValueError("max_hold_hours must be >= 0")
    if min(cfg.trail_atr_multiple, cfg.wide_trail_atr, cfg.confirm_trail_atr) <= 0:
        raise ValueError("trail ATR multiples must be positive")
    if min(cfg.trail_arm_atr, cfg.wide_trail_arm, cfg.confirm_trail_arm) < 0:
        raise ValueError("trail arm must be >= 0")
    if cfg.liq_distance_multiple < 1:
        raise ValueError("liq_distance_multiple must be at least 1")
    if cfg.ema_fast < 2 or cfg.ema_slow <= cfg.ema_fast:
        raise ValueError("ema_slow must be greater than ema_fast")
    if cfg.whale_poll_per_cycle < 1:
        raise ValueError("whale poll_per_cycle must be at least 1")
    if cfg.wide_stop_atr <= 0 or cfg.wide_leverage < 1 or cfg.confirm_leverage < 1:
        raise ValueError("research book leverage and stop must be positive")
    _validate_books(cfg)


def _validate_books(cfg: Settings) -> None:
    if not (Decimal(0) <= cfg.maker_rate < Decimal(1)):
        raise ValueError("maker fee must be in [0, 1)")
    if cfg.xsmom_leverage < 1 or cfg.maker_leverage < 1:
        raise ValueError("xsmom and maker leverage must be at least 1")
    if cfg.xsmom_lookback_days < 1 or cfg.xsmom_min_bars < 2:
        raise ValueError("xsmom lookback must cover at least two bars")
    if cfg.xsmom_rebalance_hours < 1:
        raise ValueError("xsmom rebalance_hours must be at least 1")
    if cfg.xsmom_top_k < 1 or cfg.xsmom_bottom_k < 1:
        raise ValueError("xsmom top_k and bottom_k must be at least 1")
    if not (Decimal(0) < cfg.xsmom_side_fraction <= Decimal(1)):
        raise ValueError("xsmom side notional fraction must be in (0, 1]")
    if cfg.maker_timeout_cycles < 1:
        raise ValueError("maker timeout_cycles must be at least 1")
