"""YAML settings. Decimals are quoted strings so YAML does not emit floats."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml

from .decimals import d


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


def load_settings(path: Path) -> Settings:
    text = path.read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ValueError("config must be a mapping")
    if "mode" in raw or "enable_live" in raw:
        raise ValueError("config cannot set a trading mode; this process is paper-only")
    digest = hashlib.sha256(text.encode()).hexdigest()
    cfg = _build(raw, digest, path)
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


def _build(raw: dict[str, object], digest: str, path: Path) -> Settings:
    fees = _map(raw, "fees")
    risk = _map(raw, "risk")
    regime = _map(raw, "regime")
    crowd = _map(raw, "crowding")
    freeze = _map(raw, "liquidation_freeze")
    whales = _map(raw, "whales")
    promo = _map(raw, "promotion")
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
        risk_per_trade=d(risk["risk_per_trade"]),
        max_open_positions=int(str(risk["max_open_positions"])),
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
    if cfg.liq_distance_multiple < 1:
        raise ValueError("liq_distance_multiple must be at least 1")
    if cfg.ema_fast < 2 or cfg.ema_slow <= cfg.ema_fast:
        raise ValueError("ema_slow must be greater than ema_fast")
    if cfg.whale_poll_per_cycle < 1:
        raise ValueError("whale poll_per_cycle must be at least 1")
