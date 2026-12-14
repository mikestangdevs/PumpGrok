"""Loader for oishadow/config/default.yaml. The file is a flat subset of YAML."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from oishadow.http import CHANNEL_URL, INFO_URL
from oishadow.timing import HOLD_BARS

PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent
DEFAULT_CONFIG = PACKAGE_ROOT / "config" / "default.yaml"


@dataclass(frozen=True)
class Settings:
    config_version: str
    db_path: Path
    channel_url: str
    poll_seconds: int
    book_equity_usd: float
    open_notional_cap_usd: float
    flat_notional_usd: float
    tier_fade_green_both_usd: float
    tier_fade_green_single_usd: float
    tier_cont_red_usd: float
    taker_fee_rate: float
    holds: tuple[str, ...]
    info_url: str
    request_gap_seconds: float
    info_timeout_seconds: float
    max_pages: int
    page_pause_seconds: float


def _strip(value: str) -> str:
    return value.strip().strip('"').strip("'")


def _read_pairs(text: str) -> tuple[dict[str, str], list[str]]:
    data: dict[str, str] = {}
    holds: list[str] = []
    in_holds = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if in_holds and line.startswith("  - "):
            holds.append(_strip(line.strip()[2:]))
            continue
        in_holds = False
        if ":" not in line:
            raise ValueError(f"bad config line: {raw!r}")
        key, value = line.split(":", 1)
        key = key.strip()
        value = _strip(value)
        if key == "holds" and value == "":
            in_holds = True
            continue
        data[key] = value
    return data, holds


def _required(data: dict[str, str], key: str) -> str:
    value = data.get(key, "")
    if value == "":
        raise ValueError(f"{key} is required")
    return value


def _resolve(root: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return root / path


def load_settings(path: Path | None = None) -> Settings:
    config_path = path or DEFAULT_CONFIG
    data, holds = _read_pairs(config_path.read_text(encoding="utf-8"))
    version = data.get("config_version", "")
    if not version:
        raise ValueError("config_version is required")
    info_url = data.get("info_url", INFO_URL)
    channel = data.get("channel_url", CHANNEL_URL)
    if info_url != INFO_URL:
        raise ValueError("info_url must be the public Hyperliquid info endpoint")
    if channel != CHANNEL_URL:
        raise ValueError("channel_url must be the public oi_detector page")
    if not holds:
        raise ValueError("holds is required")
    unknown = [name for name in holds if name not in HOLD_BARS]
    if unknown:
        raise ValueError(f"unknown hold: {unknown[0]}")
    db_value = data.get("db_path", "oishadow/var/oishadow.sqlite")
    return Settings(
        config_version=version,
        db_path=_resolve(REPO_ROOT, db_value),
        channel_url=channel,
        poll_seconds=int(data.get("poll_seconds", "300")),
        book_equity_usd=float(_required(data, "book_equity_usd")),
        open_notional_cap_usd=float(_required(data, "open_notional_cap_usd")),
        flat_notional_usd=float(_required(data, "flat_notional_usd")),
        tier_fade_green_both_usd=float(_required(data, "tier_fade_green_both_usd")),
        tier_fade_green_single_usd=float(_required(data, "tier_fade_green_single_usd")),
        tier_cont_red_usd=float(_required(data, "tier_cont_red_usd")),
        taker_fee_rate=float(data.get("taker_fee_rate", "0.00045")),
        holds=tuple(holds),
        info_url=info_url,
        request_gap_seconds=float(data.get("request_gap_seconds", "0.2")),
        info_timeout_seconds=float(data.get("info_timeout_seconds", "20")),
        max_pages=int(data.get("max_pages", "15")),
        page_pause_seconds=float(data.get("page_pause_seconds", "0.5")),
    )
