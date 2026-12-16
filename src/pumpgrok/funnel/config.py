"""Load the one paper-funnel threshold file.

URLs are allowlisted public hosts with no query and no key-shaped text.
Relative ledger and kill-switch paths resolve from the process working directory.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from pumpgrok.config.sections.core import KEY_BEARING_VALUE_RE
from pumpgrok.funnel.numbers import parse_decimal
from pumpgrok.funnel.signals import CallerWeight

__all__ = [
    "FunnelConfig",
    "FunnelConfigError",
    "Sleeve",
    "TakeProfit",
    "counts_version",
    "load_funnel_config",
    "packaged_config_path",
]

ALLOWED_HOSTS = frozenset(
    {
        "api.coingecko.com",
        "api.dexscreener.com",
        "api.rugcheck.xyz",
        "lite-api.jup.ag",
        "pumpportal.fun",
        "api.mainnet-beta.solana.com",
    }
)


class FunnelConfigError(ValueError):
    """The threshold file is missing or refuses to load."""


@dataclass(frozen=True)
class TakeProfit:
    """Sell this fraction of the original size once gain_pct is reached."""

    gain_pct: Decimal
    sell_fraction_of_original: Decimal


@dataclass(frozen=True)
class Sleeve:
    """One additive paper book. It never replaces the baseline config version."""

    sleeve_id: str
    config_version: str
    enabled: bool
    entry: str
    exits: str
    pullback_min: Decimal = Decimal("0.25")
    pullback_max: Decimal = Decimal("0.40")
    pullback_window_seconds: int = 3600
    judge_take_cutoff: Decimal = Decimal("0.55")
    ct_breadth_min: int = 2


@dataclass(frozen=True)
class FunnelConfig:
    """Thresholds and endpoints. Money and ratios are Decimal."""

    ledger_path: Path
    kill_switch_file: Path
    poll_seconds: int
    max_evaluations_per_poll: int
    reevaluate_seconds: int
    request_timeout_seconds: float
    rugcheck_min_interval_seconds: float
    dexscreener_min_interval_seconds: float
    dev_sell_poll_seconds: int
    pumpportal_ws: str
    rugcheck_new_tokens: str
    rugcheck_report: str
    dexscreener_profiles: str
    dexscreener_boosts: str
    dexscreener_token: str
    min_lp_locked_pct: Decimal
    max_top10_holder_pct: Decimal
    max_insider_network_pct: Decimal
    min_volume_m5_usd: Decimal
    min_m5_vs_hour_multiple: Decimal
    min_entry_liquidity_usd: Decimal
    reject_danger_risks: bool
    ticket_usd: Decimal
    max_open_positions: int
    paper_equity_usd: Decimal
    daily_loss_halt_usd: Decimal
    daily_loss_halt_pct: Decimal
    fee_bps_per_side: int
    slippage_bps: int
    hard_stop_pct: Decimal
    trail_activate_gain_pct: Decimal
    trail_drawdown_pct: Decimal
    liquidity_drop_pct: Decimal
    max_hold_seconds: int
    dev_sell_drop_pct_points: Decimal
    take_profit: tuple[TakeProfit, ...]
    rug_recheck_seconds: int
    max_creator_holder_pct: Decimal
    max_runup_pct: Decimal
    reject_honeypot_risk: bool
    entry_stages: tuple[Decimal, ...]
    stage_gap_seconds: int
    smart_wallet_gate: bool
    min_smart_wallets: int
    smart_weight_per_wallet: Decimal
    smart_weight_cap: Decimal
    smart_wallets: tuple[str, ...]
    judge_enabled: bool
    min_age_seconds: int
    scout_interval_seconds: int
    scout_max_mints: int
    honeypot_min_buys_h1: int
    trail_remainder_fraction: Decimal
    dev_abort_holder_pct: Decimal
    whale_dump_pct_points: Decimal
    panic_sell_multiple: Decimal
    signal_min_calls: int
    signal_outcome_poll_seconds: int
    signal_max_outcome_marks: int
    callers: tuple[CallerWeight, ...]
    config_version: str
    min_quote_reserve_sol: Decimal
    lp_dust_usd: Decimal
    lp_dust_share: Decimal
    lp_cover_share: Decimal
    eval_followup_seconds: tuple[int, ...]
    slippage_scales_below_usd: Decimal
    max_scaled_slippage_bps: int
    jupiter_quote: str
    coingecko_markets: str
    sell_impact_max: Decimal
    no_price_polls: int
    holder_dump_points: Decimal
    holder_dump_window_seconds: int
    lab_horizons: tuple[int, ...]
    lab_min_n: int
    forward_marks_per_poll: int
    solana_rpc: str
    fast_rug_window_seconds: int
    fast_rug_poll_seconds: int
    fast_rug_fresh_ms: int
    fast_rug_liquidity_drop_pct: Decimal
    fast_rug_hard_stop_pct: Decimal
    liquidity_velocity_pct: Decimal
    liquidity_velocity_window_ms: int
    price_velocity_pct: Decimal
    quote_drain_pct: Decimal
    count_versions: tuple[str, ...] = ()
    sleeves: tuple[Sleeve, ...] = ()
    judge_shadow: bool = True
    judge_provider: str = "auto"
    judge_base_url: str = "http://10.20.10.19:8000/v1"


def packaged_config_path() -> Path:
    """The threshold file shipped next to the other desk config."""
    return Path(__file__).resolve().parents[1] / "config" / "paper_funnel.toml"


def load_funnel_config(path: Path | str | None = None) -> FunnelConfig:
    """Read and validate the threshold file. Raises FunnelConfigError."""
    resolved = Path(path) if path is not None else packaged_config_path()
    if not resolved.is_file():
        raise FunnelConfigError(f"paper funnel config missing: {resolved}")
    with resolved.open("rb") as handle:
        raw = tomllib.load(handle)
    return _build(raw)


def _build(raw: object) -> FunnelConfig:
    if not isinstance(raw, dict):
        raise FunnelConfigError("config root must be a table")
    root: dict[str, object] = {str(key): value for key, value in raw.items()}
    funnel = _table(root, "funnel")
    sources = _table(root, "sources")
    gates = _table(root, "gates")
    risk = _table(root, "risk")
    exits = _table(root, "exits")
    signals = _table(root, "signals")
    entries = _table(root, "entries")
    wallets = _table(root, "smart_wallets")
    judge = _table(root, "judge")
    built = FunnelConfig(
        ledger_path=_path(funnel, "ledger_path"),
        kill_switch_file=_path(funnel, "kill_switch_file"),
        poll_seconds=_int(funnel, "poll_seconds", 1, 3600),
        max_evaluations_per_poll=_int(funnel, "max_evaluations_per_poll", 1, 20),
        reevaluate_seconds=_int(funnel, "reevaluate_seconds", 0, 86_400),
        request_timeout_seconds=_float_seconds(funnel, "request_timeout_seconds"),
        rugcheck_min_interval_seconds=_float_seconds(sources, "rugcheck_min_interval_seconds"),
        dexscreener_min_interval_seconds=_float_seconds(
            sources, "dexscreener_min_interval_seconds"
        ),
        dev_sell_poll_seconds=_int(funnel, "dev_sell_poll_seconds", 5, 3600),
        pumpportal_ws=_url(sources, "pumpportal_ws", scheme="wss", mint_template=False),
        rugcheck_new_tokens=_url(
            sources, "rugcheck_new_tokens", scheme="https", mint_template=False
        ),
        rugcheck_report=_url(sources, "rugcheck_report", scheme="https", mint_template=True),
        dexscreener_profiles=_url(
            sources, "dexscreener_profiles", scheme="https", mint_template=False
        ),
        dexscreener_boosts=_url(sources, "dexscreener_boosts", scheme="https", mint_template=False),
        dexscreener_token=_url(sources, "dexscreener_token", scheme="https", mint_template=True),
        min_lp_locked_pct=_dec(gates, "min_lp_locked_pct", Decimal(0), Decimal(100)),
        max_top10_holder_pct=_dec(gates, "max_top10_holder_pct", Decimal(0), Decimal(100)),
        max_insider_network_pct=_dec(gates, "max_insider_network_pct", Decimal(0), Decimal(100)),
        min_volume_m5_usd=_dec(gates, "min_volume_m5_usd", Decimal(0), Decimal("1000000000")),
        min_m5_vs_hour_multiple=_dec(gates, "min_m5_vs_hour_multiple", Decimal(0), Decimal(100)),
        min_entry_liquidity_usd=_dec(
            gates, "min_entry_liquidity_usd", Decimal(0), Decimal("1000000000")
        ),
        reject_danger_risks=_bool(gates, "reject_danger_risks"),
        ticket_usd=_dec(risk, "ticket_usd", Decimal("0.01"), Decimal("100000")),
        max_open_positions=_int(risk, "max_open_positions", 1, 50),
        paper_equity_usd=_dec(risk, "paper_equity_usd", Decimal(1), Decimal("100000000")),
        daily_loss_halt_usd=_dec(risk, "daily_loss_halt_usd", Decimal(0), Decimal("100000000")),
        daily_loss_halt_pct=_dec(risk, "daily_loss_halt_pct", Decimal(0), Decimal(1)),
        fee_bps_per_side=_int(risk, "fee_bps_per_side", 0, 2_000),
        slippage_bps=_int(risk, "slippage_bps", 0, 5_000),
        hard_stop_pct=_dec(exits, "hard_stop_pct", Decimal("-0.99"), Decimal(0)),
        trail_activate_gain_pct=_dec(exits, "trail_activate_gain_pct", Decimal(0), Decimal(100)),
        trail_drawdown_pct=_dec(exits, "trail_drawdown_pct", Decimal(0), Decimal("0.99")),
        liquidity_drop_pct=_dec(exits, "liquidity_drop_pct", Decimal(0), Decimal("0.99")),
        max_hold_seconds=_int(exits, "max_hold_seconds", 1, 86_400 * 14),
        dev_sell_drop_pct_points=_dec(exits, "dev_sell_drop_pct_points", Decimal(0), Decimal(100)),
        take_profit=_ladder(exits),
        rug_recheck_seconds=_int(funnel, "rug_recheck_seconds", 5, 3600),
        max_creator_holder_pct=_dec(gates, "max_creator_holder_pct", Decimal(0), Decimal(100)),
        max_runup_pct=_dec(gates, "max_runup_pct", Decimal(0), Decimal(10000)),
        reject_honeypot_risk=_bool(gates, "reject_honeypot_risk"),
        entry_stages=_stages(entries),
        stage_gap_seconds=_int(entries, "stage_gap_seconds", 0, 86_400),
        smart_wallet_gate=_bool(wallets, "gate_enabled"),
        min_smart_wallets=_int(wallets, "min_inside", 1, 50),
        smart_weight_per_wallet=_dec(wallets, "weight_per_wallet", Decimal(0), Decimal(1)),
        smart_weight_cap=_dec(wallets, "max_weight", Decimal(0), Decimal(1)),
        smart_wallets=_addresses(wallets),
        judge_enabled=_bool(judge, "enabled"),
        min_age_seconds=_int(gates, "min_age_seconds", 0, 86_400),
        scout_interval_seconds=_int(funnel, "scout_interval_seconds", 15, 86_400),
        scout_max_mints=_int(funnel, "scout_max_mints", 1, 50),
        honeypot_min_buys_h1=_int(gates, "honeypot_min_buys_h1", 1, 10_000),
        trail_remainder_fraction=_dec(exits, "trail_remainder_fraction", Decimal(0), Decimal(1)),
        dev_abort_holder_pct=_dec(exits, "dev_abort_holder_pct", Decimal(0), Decimal(100)),
        whale_dump_pct_points=_dec(exits, "whale_dump_pct_points", Decimal(0), Decimal(100)),
        panic_sell_multiple=_dec(exits, "panic_sell_multiple", Decimal(1), Decimal(100)),
        signal_min_calls=_int(signals, "min_calls_before_rescore", 1, 10_000),
        signal_outcome_poll_seconds=_int(signals, "outcome_poll_seconds", 5, 86_400),
        signal_max_outcome_marks=_int(signals, "max_outcome_marks_per_poll", 0, 10),
        callers=_callers(signals),
        config_version=_version(funnel),
        min_quote_reserve_sol=_dec(gates, "min_quote_reserve_sol", Decimal(0), Decimal("1000000")),
        lp_dust_usd=_dec(gates, "lp_dust_usd", Decimal(0), Decimal("1000000")),
        lp_dust_share=_dec(gates, "lp_dust_share", Decimal(0), Decimal(1)),
        lp_cover_share=_dec(gates, "lp_cover_share", Decimal("0.5"), Decimal(1)),
        eval_followup_seconds=_int_list(funnel, "eval_followup_seconds", 60, 86_400),
        slippage_scales_below_usd=_dec(
            risk, "slippage_scales_below_usd", Decimal(0), Decimal("1000000")
        ),
        max_scaled_slippage_bps=_int(risk, "max_scaled_slippage_bps", 0, 5_000),
        jupiter_quote=_url(sources, "jupiter_quote", scheme="https", mint_template=False),
        coingecko_markets=_url(sources, "coingecko_markets", scheme="https", mint_template=False),
        sell_impact_max=_dec(gates, "sell_impact_max", Decimal(0), Decimal(1)),
        no_price_polls=_int(exits, "no_price_polls", 1, 1000),
        holder_dump_points=_dec(exits, "holder_dump_points", Decimal(0), Decimal(100)),
        holder_dump_window_seconds=_int(exits, "holder_dump_window_seconds", 30, 3600),
        lab_horizons=_int_list(funnel, "lab_horizons", 60, 86_400 * 14),
        lab_min_n=_int(funnel, "lab_min_n", 1, 10_000),
        forward_marks_per_poll=_int(funnel, "forward_marks_per_poll", 0, 10),
        solana_rpc=_url(sources, "solana_rpc", scheme="https", mint_template=False),
        fast_rug_window_seconds=_int(funnel, "fast_rug_window_seconds", 30, 3600),
        fast_rug_poll_seconds=_int(funnel, "fast_rug_poll_seconds", 1, 60),
        fast_rug_fresh_ms=_int(funnel, "fast_rug_fresh_ms", 1_000, 120_000),
        fast_rug_liquidity_drop_pct=_dec(
            exits, "fast_rug_liquidity_drop_pct", Decimal("0.01"), Decimal("0.99")
        ),
        fast_rug_hard_stop_pct=_dec(exits, "fast_rug_hard_stop_pct", Decimal("-0.99"), Decimal(0)),
        liquidity_velocity_pct=_dec(
            exits, "liquidity_velocity_pct", Decimal("0.01"), Decimal("0.99")
        ),
        liquidity_velocity_window_ms=_int(exits, "liquidity_velocity_window_ms", 1_000, 600_000),
        price_velocity_pct=_dec(exits, "price_velocity_pct", Decimal("0.01"), Decimal("0.99")),
        quote_drain_pct=_dec(exits, "quote_drain_pct", Decimal("0.01"), Decimal("0.99")),
        count_versions=_count_versions(funnel, _version(funnel)),
        sleeves=_sleeves(root, _version(funnel)),
        judge_shadow=_optional_bool(judge, "shadow", True),
        judge_provider=_provider(judge),
        judge_base_url=_judge_base(judge),
    )
    _check_fast_rug(built)
    return built


def _check_fast_rug(cfg: FunnelConfig) -> None:
    """The early window must be stricter than the later stops, and poll faster."""
    if cfg.fast_rug_poll_seconds >= cfg.poll_seconds:
        raise FunnelConfigError("fast_rug_poll_seconds must be below poll_seconds")
    if cfg.fast_rug_liquidity_drop_pct > cfg.liquidity_drop_pct:
        raise FunnelConfigError("fast_rug_liquidity_drop_pct looser than liquidity_drop_pct")
    if cfg.fast_rug_hard_stop_pct < cfg.hard_stop_pct:
        raise FunnelConfigError("fast_rug_hard_stop_pct looser than hard_stop_pct")


def _table(root: dict[str, object], name: str) -> dict[str, object]:
    value = root.get(name)
    if not isinstance(value, dict):
        raise FunnelConfigError(f"{name} table missing")
    return {str(key): item for key, item in value.items()}


def _path(table: dict[str, object], name: str) -> Path:
    value = table.get(name)
    if not isinstance(value, str) or not value.strip():
        raise FunnelConfigError(f"{name} must be a path")
    path = Path(value)
    if path.is_absolute():
        return path
    return Path.cwd() / path


def counts_version(cfg: FunnelConfig, stored: str) -> bool:
    """True when a row still counts toward the promotion clock and the close tally."""
    if cfg.count_versions:
        return stored in cfg.count_versions
    return stored == cfg.config_version


def _count_versions(table: dict[str, object], current: str) -> tuple[str, ...]:
    raw = table.get("count_versions")
    if raw is None:
        return (current,)
    if not isinstance(raw, list) or not raw:
        raise FunnelConfigError("count_versions must be a list of versions")
    found: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.isascii() or any(char.isspace() for char in item):
            raise FunnelConfigError("count_versions entries must be one ascii token")
        if item not in found:
            found.append(item)
    if current not in found:
        found.append(current)
    return tuple(found)


def _version(table: dict[str, object]) -> str:
    value = table.get("config_version")
    if not isinstance(value, str) or not value.isascii() or not value.strip():
        raise FunnelConfigError("config_version must be ascii text")
    if any(char.isspace() for char in value):
        raise FunnelConfigError("config_version must be one token")
    return value


def _int_list(table: dict[str, object], name: str, low: int, high: int) -> tuple[int, ...]:
    raw = table.get(name)
    if not isinstance(raw, list) or not raw:
        raise FunnelConfigError(f"{name} must be a list of integers")
    values: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int) or item < low or item > high:
            raise FunnelConfigError(f"{name} must be integers from {low} to {high}")
        values.append(item)
    return tuple(values)


def _int(table: dict[str, object], name: str, low: int, high: int) -> int:
    value = table.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise FunnelConfigError(f"{name} must be an integer")
    if value < low or value > high:
        raise FunnelConfigError(f"{name} out of range")
    return value


def _optional_bool(table: dict[str, object], name: str, default: bool) -> bool:
    if name not in table:
        return default
    return _bool(table, name)


def _bool(table: dict[str, object], name: str) -> bool:
    value = table.get(name)
    if not isinstance(value, bool):
        raise FunnelConfigError(f"{name} must be a boolean")
    return value


def _float_seconds(table: dict[str, object], name: str) -> float:
    number = _dec(table, name, Decimal(0), Decimal(3600))
    return float(number)


def _dec(table: dict[str, object], name: str, low: Decimal, high: Decimal) -> Decimal:
    parsed = parse_decimal(table.get(name))
    if parsed is None or parsed < low or parsed > high:
        raise FunnelConfigError(f"{name} must be a decimal in range")
    return parsed


def _url(table: dict[str, object], name: str, *, scheme: str, mint_template: bool) -> str:
    value = table.get(name)
    if not isinstance(value, str) or any(char.isspace() for char in value):
        raise FunnelConfigError(f"{name} is not an allowlisted keyless url")
    if KEY_BEARING_VALUE_RE.search(value):
        raise FunnelConfigError(f"{name} is not an allowlisted keyless url")
    parts = urlsplit(value)
    host_ok = parts.scheme == scheme and parts.hostname in ALLOWED_HOSTS
    bare = not parts.username and not parts.password and not parts.query and not parts.fragment
    template_ok = ("{mint}" in parts.path) if mint_template else "{" not in value
    if not host_ok or not bare or not template_ok:
        raise FunnelConfigError(f"{name} is not an allowlisted keyless url")
    return value


def _ladder(exits: dict[str, object]) -> tuple[TakeProfit, ...]:
    raw = exits.get("take_profit")
    if not isinstance(raw, list) or not raw:
        raise FunnelConfigError("take_profit ladder missing")
    steps: list[TakeProfit] = []
    for item in raw:
        if not isinstance(item, dict):
            raise FunnelConfigError("take_profit step invalid")
        row = {str(key): value for key, value in item.items()}
        gain = _dec(row, "gain_pct", Decimal(0), Decimal(100))
        fraction = _dec(row, "sell_fraction_of_original", Decimal("0.01"), Decimal(1))
        steps.append(TakeProfit(gain, fraction))
    ordered = tuple(steps)
    gains = [step.gain_pct for step in ordered]
    fractions = [step.sell_fraction_of_original for step in ordered]
    if gains != sorted(gains) or fractions != sorted(fractions):
        raise FunnelConfigError("take_profit ladder must increase")
    return ordered


def _callers(signals: dict[str, object]) -> tuple[CallerWeight, ...]:
    raw = signals.get("callers")
    if not isinstance(raw, list) or not raw:
        raise FunnelConfigError("signals.callers missing")
    found: list[CallerWeight] = []
    names: set[str] = set()
    for item in raw:
        caller = _one_caller(item, names)
        names.add(caller.name)
        found.append(caller)
    return tuple(found)


def _one_caller(item: object, names: set[str]) -> CallerWeight:
    if not isinstance(item, dict):
        raise FunnelConfigError("signals caller invalid")
    row = {str(key): value for key, value in item.items()}
    name = row.get("name")
    if not isinstance(name, str):
        raise FunnelConfigError("signals caller name missing")
    clean = " ".join(name.split())
    if not clean or clean in names:
        raise FunnelConfigError("signals caller name missing or duplicated")
    return CallerWeight(clean, _dec(row, "weight", Decimal("-1"), Decimal("1")))


def _stages(entries: dict[str, object]) -> tuple[Decimal, ...]:
    raw = entries.get("stages")
    if not isinstance(raw, list) or not raw:
        raise FunnelConfigError("entry stages missing")
    stages = [_dec({"stages": item}, "stages", Decimal("0.01"), Decimal(1)) for item in raw]
    if sum(stages, start=Decimal(0)) != Decimal(1):
        raise FunnelConfigError("entry stages must sum to 1")
    return tuple(stages)


_ENTRIES = frozenset({"immediate", "pullback", "shadow", "ct_gated", "smart_tiebreak"})
_EXITS = frozenset({"s1", "none", "baseline"})


def _sleeves(root: dict[str, object], baseline: str) -> tuple[Sleeve, ...]:
    raw = root.get("sleeves")
    if not isinstance(raw, dict):
        return _default_sleeves()
    found: list[Sleeve] = []
    for key in ("s1", "s2", "s3", "s4", "s5"):
        item = raw.get(key)
        if not isinstance(item, dict):
            raise FunnelConfigError(f"sleeves.{key} missing")
        row = {str(name): value for name, value in item.items()}
        found.append(_one_sleeve(key, row, baseline))
    return tuple(found)


def _default_sleeves() -> tuple[Sleeve, ...]:
    return (
        Sleeve("s1", "2026-12-12-s1-exits-v2", True, "immediate", "s1"),
        Sleeve("s2", "2026-12-12-s2-pullback-entry", False, "pullback", "s1"),
        Sleeve("s3", "2026-12-12-s3-ct-shadow", False, "shadow", "none"),
        Sleeve("s4", "2026-12-12-s4-ct-gated", False, "ct_gated", "s1"),
        Sleeve("s5", "2026-12-12-s5-smart-wallet", False, "smart_tiebreak", "s1"),
    )


def _one_sleeve(sleeve_id: str, row: dict[str, object], baseline: str) -> Sleeve:
    version = _version({"config_version": row.get("config_version")})
    if version == baseline:
        raise FunnelConfigError("sleeve config_version must not replace the baseline")
    entry = row.get("entry")
    exits = row.get("exits")
    if entry not in _ENTRIES or exits not in _EXITS:
        raise FunnelConfigError(f"sleeves.{sleeve_id} entry or exits invalid")
    return Sleeve(
        sleeve_id,
        version,
        _bool(row, "enabled"),
        str(entry),
        str(exits),
        _optional_dec(row, "pullback_min", Decimal("0.25")),
        _optional_dec(row, "pullback_max", Decimal("0.40")),
        _optional_int(row, "pullback_window_seconds", 3600),
        _optional_dec(row, "judge_take_cutoff", Decimal("0.55")),
        _optional_int(row, "ct_breadth_min", 2),
    )


def _optional_dec(table: dict[str, object], name: str, default: Decimal) -> Decimal:
    if name not in table:
        return default
    return _dec(table, name, Decimal(0), Decimal(100))


def _optional_int(table: dict[str, object], name: str, default: int) -> int:
    if name not in table:
        return default
    return _int(table, name, 1, 86_400)


def _provider(table: dict[str, object]) -> str:
    value = table.get("provider", "auto")
    if value not in {"auto", "deepseek", "grok"}:
        raise FunnelConfigError("judge provider invalid")
    return str(value)


def _judge_base(table: dict[str, object]) -> str:
    value = table.get("deepseek_base_url", "http://10.20.10.19:8000/v1")
    if not isinstance(value, str) or any(char.isspace() for char in value):
        raise FunnelConfigError("judge deepseek_base_url invalid")
    if KEY_BEARING_VALUE_RE.search(value):
        raise FunnelConfigError("judge deepseek_base_url invalid")
    parts = urlsplit(value)
    bare = not parts.username and not parts.password and not parts.query and not parts.fragment
    if parts.scheme not in {"http", "https"} or not parts.hostname or not bare:
        raise FunnelConfigError("judge deepseek_base_url invalid")
    return value


def _addresses(wallets: dict[str, object]) -> tuple[str, ...]:
    raw = wallets.get("addresses")
    if not isinstance(raw, list):
        raise FunnelConfigError("smart wallet addresses invalid")
    found: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise FunnelConfigError("smart wallet address invalid")
        found.append(" ".join(item.split()))
    return tuple(found)
