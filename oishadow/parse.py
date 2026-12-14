"""Vendored parser for the public t.me/s/oi_detector HTML page.

The message grammar matches the idempotent poller that filled the
2026-12-14 alerts table. Rows are inserted with INSERT OR IGNORE on msg_id.
"""

from __future__ import annotations

import csv
import html
import re
from pathlib import Path

_HEADER = re.compile(
    r"(🟢|🔴|⚪️|⚪|🪙)\s*#(\S+)\s*\$([\d.,]+)\s*•\s*⭐️?\s*(\d+)/10\s*•\s*OI \[(\w+)\]\s*•\s*🔈(\d+)"
)
_OI = re.compile(r"([+-][\d.]+)%\s+\S*?([+-][\d.]+)%\s*\((5m|15m|1h|24h)\)")
_POST = re.compile(r'data-post="oi_detector/(\d+)"')
_WHEN = re.compile(r'datetime="([^"]+)"')
_TEXT = re.compile(
    r'tgme_widget_message_text[^>]*>(.*?)</div>\s*<div class="tgme_widget_message_footer',
    re.S,
)
_VIEWS = re.compile(r'message_views">([^<]+)')
_FUNDING = re.compile(r"Funding\s+([+-]?[\d.]+)%")
_VOLUME = re.compile(r"Volume\s+([+-]?[\d.]+)%\s*\(24h\)")
_RSI = re.compile(
    r"RSI\s+([\d.]+)\s*\(15m\)\s*•\s*([\d.]+)\s*\(1h\)\s*•\s*([\d.]+)\s*\(4h\)\s*•\s*([\d.]+)\s*\(24h\)"
)
_LS = re.compile(
    r"Long/Short\s+([\d.]+)\s*\(5m\)\s*•\s*([\d.]+)\s*\(15m\)\s*•\s*([\d.]+)\s*\(1h\)\s*•\s*([\d.]+)\s*\(24h\)"
)
_TICKER = re.compile(r"(\w+)\.P\b")
_DIRECTIONS = {"🟢": "green", "🔴": "red", "⚪️": "grey", "⚪": "grey", "🪙": "grey"}

ALERT_FIELDS = (
    "msg_id",
    "ts_utc",
    "fetched_utc",
    "kind",
    "direction",
    "symbol",
    "ticker",
    "price_usd",
    "stars",
    "timeframe",
    "alert_count",
    "fires",
    "oi_5m",
    "oi_15m",
    "oi_1h",
    "oi_24h",
    "px_5m",
    "px_15m",
    "px_1h",
    "px_24h",
    "funding_pct",
    "rsi_15m",
    "rsi_1h",
    "rsi_4h",
    "rsi_24h",
    "ls_5m",
    "ls_15m",
    "ls_1h",
    "ls_24h",
    "vol_24h_pct",
    "views",
    "raw_text",
)

_FLOAT_FIELDS = {
    "price_usd",
    "oi_5m",
    "oi_15m",
    "oi_1h",
    "oi_24h",
    "px_5m",
    "px_15m",
    "px_1h",
    "px_24h",
    "funding_pct",
    "rsi_15m",
    "rsi_1h",
    "rsi_4h",
    "rsi_24h",
    "ls_5m",
    "ls_15m",
    "ls_1h",
    "ls_24h",
    "vol_24h_pct",
}
_INT_FIELDS = {"stars", "alert_count", "fires"}


def parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def _blank_row(msg_id: int, ts_utc: str | None, fetched_utc: str) -> dict[str, object]:
    row: dict[str, object] = dict.fromkeys(ALERT_FIELDS)
    row["msg_id"] = msg_id
    row["ts_utc"] = ts_utc
    row["fetched_utc"] = fetched_utc
    row["kind"] = "other"
    row["raw_text"] = ""
    return row


def _apply_header(row: dict[str, object], text: str) -> None:
    found = _HEADER.search(text)
    if not found:
        return
    row["kind"] = "alert"
    row["direction"] = _DIRECTIONS.get(found.group(1), "other")
    row["symbol"] = found.group(2)
    row["price_usd"] = parse_float(found.group(3))
    row["stars"] = int(found.group(4))
    row["timeframe"] = found.group(5)
    row["alert_count"] = int(found.group(6))
    row["fires"] = text.split(found.group(1))[0].count("🔥")
    _apply_metrics(row, text)


def _apply_metrics(row: dict[str, object], text: str) -> None:
    for oi, px, tf in _OI.findall(text):
        row[f"oi_{tf}"] = parse_float(oi)
        row[f"px_{tf}"] = parse_float(px)
    funding = _FUNDING.search(text)
    if funding:
        row["funding_pct"] = parse_float(funding.group(1))
    volume = _VOLUME.search(text)
    if volume:
        row["vol_24h_pct"] = parse_float(volume.group(1))
    rsi = _RSI.search(text)
    if rsi:
        row["rsi_15m"] = parse_float(rsi.group(1))
        row["rsi_1h"] = parse_float(rsi.group(2))
        row["rsi_4h"] = parse_float(rsi.group(3))
        row["rsi_24h"] = parse_float(rsi.group(4))
    longs = _LS.search(text)
    if longs:
        row["ls_5m"] = parse_float(longs.group(1))
        row["ls_15m"] = parse_float(longs.group(2))
        row["ls_1h"] = parse_float(longs.group(3))
        row["ls_24h"] = parse_float(longs.group(4))
    ticker = _TICKER.search(text)
    if ticker:
        row["ticker"] = ticker.group(0)


def _message_text(block: str) -> str:
    found = _TEXT.search(block)
    raw = found.group(1) if found else ""
    text = re.sub(r"<br\s*/?>", "\n", raw)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def parse_html(page_html: str, fetched_utc: str) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for block in page_html.split('class="tgme_widget_message_wrap')[1:]:
        post = _POST.search(block)
        if not post:
            continue
        when = _WHEN.search(block)
        row = _blank_row(int(post.group(1)), when.group(1) if when else None, fetched_utc)
        views = _VIEWS.search(block)
        row["views"] = views.group(1).strip() if views else None
        text = _message_text(block)
        row["raw_text"] = text
        _apply_header(row, text)
        rows.append(row)
    return rows


def _optional_int(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _coerce_csv(raw: dict[str, str | None]) -> dict[str, object]:
    msg = raw.get("msg_id")
    if msg is None or msg == "":
        raise ValueError("csv row missing msg_id")
    row: dict[str, object] = dict.fromkeys(ALERT_FIELDS)
    row["msg_id"] = int(msg)
    for name in ALERT_FIELDS:
        if name == "msg_id":
            continue
        value = raw.get(name)
        if value is None or value == "":
            continue
        if name in _FLOAT_FIELDS:
            row[name] = parse_float(value)
        elif name in _INT_FIELDS:
            row[name] = _optional_int(value)
        else:
            row[name] = value
    return row


def alerts_from_csv(path: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for raw in csv.DictReader(handle):
            rows.append(_coerce_csv(raw))
    return rows
